"""Keyless-primary multi-source hotel search.

Modelled on flights.py: two independently-degradable sources, FX-stamped
ranking, a CLI + an importable batch entry. Shared MCP plumbing (unwrap_jsonrpc
/ extract_tool_text / _parse_json_payload / _throttle / fetch_fx_rates) is
*lifted* from flights, not imported, so this module + the vendored
google_hotels tree stay a self-contained unit.

Sources:

- stays  (Google Hotels, keyless)  PRIMARY, and the default. A
          reverse-engineered `batchexecute` client (vendored from him229/stays
          -> the vendor/google_hotels/ tree; see its NOTICE.md). Real unmasked
          prices, rich fields. Prices are the currency you ask for and are
          **per-night**.
- dida   (RollingGo / DIDA, https://mcp.rollinggo.ai/mcp)  OPTIONAL SECOND
          SOURCE. A B2B wholesaler exposed over a hosted MCP (POST handshake
          like Kiwi). Needs a Bearer key (ROLLINGGO_KEY / ROLLINGGO_KEY_FILE;
          see _read_rollinggo_key) — opt in with `--sources stays,dida`.
          Prices are **always USD** and **total-stay**.

Two normalizations before ranking (the correctness traps this build exists
to get right):
  1. Currency — stays returns the asked currency; DIDA always USD.
     FX->target via Frankfurter, rate+date stamped, loud exclusion when a
     rate is missing (never rank across un-converted currencies).
  2. Price basis — stays per-night, DIDA total-stay. Both normalized to
     **total-stay** in the target currency before ranking; ranking naively
     on the raw number makes DIDA (a ~3x-larger total) always lose.
Every record carries `price_basis` so the caveat travels with the number:
DIDA = quoted total (real, date-varying), stays = indicative (per-night x N).

DIDA place disambiguation: `countryCode` is ignored server-side (a bare
"Manchester" returns Manchester, New Hampshire). The working lever is the
`place` string itself — always "<City>, <Country>" (+ an NL originQuery).

Detail enrichment (per-OTA rate ladder + real deep-links + cancellation
policy -> the refundable/non-refundable risk tags) is a follow-on: the
vendored core supports SearchHotels.get_details(), but the ranking path is
list-view only, mirroring the flight spine. `risk` is wired as a list and
stays empty until that enrichment lands.

CLI:
    travel-hotels "Manchester, UK" 2026-07-19 2026-07-22 --pretty
    travel-hotels "Shanghai, China" 2026-09-01 2026-09-04 \
        --adults 2 --currency GBP --sources stays,dida --stars 3,4 --sort rating

Without installing, from the repo root:
    python -m travel_search.hotels "Manchester, UK" 2026-07-19 2026-07-22 --pretty
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime

import requests

# Optional: load a local .env so ROLLINGGO_KEY (the optional DIDA key) can live
# in a gitignored file rather than the shell environment. No-op if python-dotenv
# isn't installed or there's no .env — the keyless `stays` path never needs it.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Vendored keyless Google Hotels client (vendor/google_hotels/). Put vendor/ on
# the path so `import google_hotels` resolves whether this module is run as a
# script or imported as travel_search.hotels.
_VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
if _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)

from google_hotels import (  # noqa: E402
    Currency,
    DateRange,
    GuestInfo,
    HotelSearchFilters,
    Location,
    SearchHotels,
    SortBy,
)
from google_hotels.search.client import (  # noqa: E402
    BatchExecuteError,
    TransientBatchExecuteError,
)

# ---------------------------------------------------------------------------
# Shared plumbing (lifted verbatim from flight_search.py for self-containment)
# ---------------------------------------------------------------------------

USER_AGENT = "travel-search/1.0"
FRANKFURTER_URL = "https://api.frankfurter.dev/v1/latest"

STAYS_BASIS_NOTE = (
    "Indicative total: Google's per-night lead-in rate x N nights. The "
    "lead-in rate may exclude taxes/fees and is not a locked quote."
)
DIDA_BASIS_NOTE = (
    "Quoted total for the whole stay (wholesaler net rate, date-specific)."
)


class SourceError(Exception):
    """A hotel source failed (endpoint down, shape rotated, validation error)."""


_last_request_ts = 0.0


def _throttle(min_interval: float = 0.5) -> None:
    """Self-throttle outbound MCP calls to ~2 req/s."""
    global _last_request_ts
    wait = _last_request_ts + min_interval - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request_ts = time.monotonic()


def unwrap_jsonrpc(body: str) -> dict:
    """Parse a JSON-RPC response that may be bare JSON or SSE-framed."""
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict) and ("result" in parsed or "error" in parsed):
            return parsed
    except json.JSONDecodeError:
        pass

    found: dict | None = None
    data_lines: list[str] = []

    def flush() -> None:
        nonlocal found
        if not data_lines:
            return
        joined = "\n".join(data_lines)
        data_lines.clear()
        if not joined or joined == "[DONE]":
            return
        try:
            frame = json.loads(joined)
        except json.JSONDecodeError:
            return
        if isinstance(frame, dict) and ("result" in frame or "error" in frame):
            found = frame

    for line in body.splitlines():
        if line == "":
            flush()
            continue
        if line.startswith("data:"):
            payload = line[len("data:"):]
            data_lines.append(payload[1:] if payload.startswith(" ") else payload)
    flush()

    if found is None:
        raise SourceError(f"no usable JSON-RPC response in body: {body[:200]!r}")
    return found


def extract_tool_text(rpc: dict, source: str) -> str:
    """Pull the text content out of a tools/call result envelope."""
    if rpc.get("error"):
        err = rpc["error"]
        raise SourceError(f"{source}: RPC error {err.get('code')}: {err.get('message')}")
    result = rpc.get("result")
    if not isinstance(result, dict):
        raise SourceError(f"{source}: empty result")
    texts = [
        c.get("text", "")
        for c in result.get("content", [])
        if isinstance(c, dict) and c.get("type") == "text" and c.get("text")
    ]
    if not texts:
        raise SourceError(f"{source}: no text content in tool response")
    text = "\n".join(texts)
    if result.get("isError"):
        raise SourceError(f"{source}: tool error: {text[:300]}")
    return text


def _parse_json_payload(text: str, source: str) -> dict | list:
    """Decode a tool's text payload as JSON; error text becomes SourceError."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise SourceError(f"{source}: non-JSON tool payload (likely a validation error): {text[:300]}")


# ---------------------------------------------------------------------------
# stays — Google Hotels, keyless (PRIMARY). Prices per-night, asked currency.
# ---------------------------------------------------------------------------

STAYS_SORT = {
    "price": SortBy.LOWEST_PRICE,
    "rating": SortBy.HIGHEST_RATING,
    "reviews": SortBy.MOST_REVIEWED,
}


def _to_currency_enum(code: str, default: Currency = Currency.USD) -> Currency:
    """Map an ISO code to the vendored Currency enum, or fall back.

    stays can only *ask* in a currency it knows; anything else is fetched in
    the default and FX-converted downstream, so a currency outside the enum
    is not an error here.
    """
    try:
        return Currency(code.upper())
    except ValueError:
        return default


def _stays_query(location: str) -> str:
    """Google Hotels resolves "<place> hotels" to a scoped KGMID."""
    loc = location.strip()
    return loc if loc.lower().endswith("hotels") else f"{loc} hotels"


def _google_hotel_link(name: str) -> str:
    """A real Google Travel search deep-link that lands on the property's
    Google Hotels page (list-view has no per-OTA deeplink — that needs
    get_details). Honest 'find this hotel' link, not a fake direct-book URL."""
    return "https://www.google.com/travel/search?q=" + urllib.parse.quote(name)


def _stays_record(h, asked_currency: str) -> dict:
    nearby = [
        {"name": p.name, "mode": p.mode, "duration_minutes": p.duration_minutes,
         "distance_text": p.distance_text}
        for p in h.nearby
    ]
    return {
        "source": "stays",
        "name": h.name,
        "price": float(h.display_price),
        "currency": h.currency or asked_currency,
        "price_basis": "per_night",
        "star": h.star_class,
        "rating": h.overall_rating,
        "review_count": h.review_count,
        "distance": nearby[0]["distance_text"] if nearby else None,
        "nearby": nearby[:5],
        "lat": h.latitude,
        "long": h.longitude,
        "address": None,
        "booking_url": _google_hotel_link(h.name),
        "risk": [],
        "basis_note": STAYS_BASIS_NOTE,
        "native_id": h.fid or h.google_hotel_id or h.entity_key,
    }


def search_stays(location: str, check_in: str, check_out: str, *, nights: int,
                 adults: int = 2, currency: str = "GBP", sort: str = "price",
                 star_ratings: list[int] | None = None, limit: int = 20,
                 _client=None, **_ignored) -> list[dict]:
    """Search Google Hotels via the vendored keyless client. Prices per-night."""
    cur = _to_currency_enum(currency, Currency.USD)
    filters = HotelSearchFilters(
        location=Location(query=_stays_query(location)),
        dates=DateRange(check_in=check_in, check_out=check_out),
        guests=GuestInfo(adults=max(1, adults)),
        currency=cur,
        sort_by=STAYS_SORT.get(sort, SortBy.LOWEST_PRICE),
        hotel_class=sorted(star_ratings) if star_ratings else [],
    )
    searcher = _client or SearchHotels()
    try:
        results = searcher.search(filters)
    except (BatchExecuteError, TransientBatchExecuteError) as e:
        raise SourceError(f"stays: {type(e).__name__}: {e}")
    records = []
    for h in results[:limit]:
        if h.display_price is None:
            continue  # no priced rate for the window — not a bookable result
        records.append(_stays_record(h, cur.value))
    return records


# ---------------------------------------------------------------------------
# DIDA / RollingGo MCP — B2B wholesaler (SECOND SOURCE). Prices USD, total-stay.
# ---------------------------------------------------------------------------

DIDA_URL = "https://mcp.rollinggo.ai/mcp"
DIDA_PROTOCOL_VERSION = "2025-06-18"
DIDA_CITY_PLACETYPE = "城市"  # "city" — DIDA's placeType taxonomy is Chinese


def _read_rollinggo_key() -> str:
    """Read the DIDA/RollingGo Bearer key at call time (never logged).

    12-factor precedence:
      1. ROLLINGGO_KEY       — the key value itself (shell env, or a .env file
                               auto-loaded at import via python-dotenv).
      2. ROLLINGGO_KEY_FILE  — path to a file containing the key (the
                               Docker/Kubernetes secret-mount convention).

    DIDA is an optional second source; with no key configured the tool runs
    keyless on `stays` alone. Raises SourceError with a setup hint only when
    `dida` is actually requested.
    """
    key = os.environ.get("ROLLINGGO_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("ROLLINGGO_KEY_FILE", "").strip()
    if key_file:
        try:
            with open(os.path.expanduser(key_file), encoding="utf-8") as f:
                key = f.read().strip()
        except OSError as e:
            raise SourceError(
                f"dida: ROLLINGGO_KEY_FILE set but unreadable ({key_file}): {e}")
        if key:
            return key
    raise SourceError(
        "dida: no RollingGo key configured. Set ROLLINGGO_KEY (or "
        "ROLLINGGO_KEY_FILE) to enable the DIDA source, or drop `dida` from "
        "--sources to run keyless on stays alone.")


def _dida_rpc(payload: dict, session_id: str | None, key: str,
              timeout: int) -> tuple[dict, str | None]:
    _throttle()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {key}",
        "User-Agent": USER_AGENT,
    }
    if session_id:
        headers["mcp-session-id"] = session_id
    resp = requests.post(DIDA_URL, json=payload, headers=headers, timeout=timeout)
    if resp.status_code >= 400:
        raise SourceError(f"dida: HTTP {resp.status_code}: {resp.text[:200]}")
    sid = resp.headers.get("mcp-session-id") or session_id
    if "id" not in payload:  # notification: no response body expected
        return {}, sid
    return unwrap_jsonrpc(resp.text), sid


def _dida_initialize(key: str, timeout: int) -> str | None:
    rpc, sid = _dida_rpc({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": DIDA_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "travel-search", "version": "1.0"},
        },
    }, None, key, timeout)
    if rpc.get("error"):
        err = rpc["error"]
        raise SourceError(f"dida: initialize error {err.get('code')}: {err.get('message')}")
    try:
        _dida_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid, key, timeout)
    except (SourceError, requests.RequestException):
        pass  # stateless servers may reject the notification; the call still works
    return sid


def _dida_place(location: str) -> str:
    """DIDA needs "<City>, <Country>" — countryCode alone is ignored, so a
    bare city name resolves to the wrong country (Manchester, NH)."""
    return location.strip()


def _dida_hotels(data) -> list:
    """Locate the hotel list in DIDA's response (top-level, or nested once)."""
    if isinstance(data, dict):
        for holder in (data, data.get("data") or {}, data.get("result") or {}):
            if isinstance(holder, dict) and isinstance(holder.get("hotelInformationList"), list):
                return holder["hotelInformationList"]
    return []


def _coerce_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _dida_record(h: dict) -> dict | None:
    price = h.get("price") or {}
    if not price.get("hasPrice"):
        return None  # DIDA has no bookable rate for the window
    lowest = _coerce_float(price.get("lowestPrice"))
    if lowest is None or lowest <= 0:
        return None
    hotel_id = h.get("hotelId")
    return {
        "source": "dida",
        "name": h.get("nameEn") or h.get("name") or "(unnamed)",
        "price": lowest,
        "currency": (price.get("currency") or "USD").upper(),
        "price_basis": "total_stay",
        "star": _coerce_float(h.get("starRating")),
        "rating": None,          # list view carries no guest rating
        "review_count": None,
        "distance": None,
        "nearby": [],
        "lat": _coerce_float(h.get("latitude")),
        "long": _coerce_float(h.get("longitude")),
        "address": h.get("address"),
        "booking_url": h.get("bookingUrl"),
        "risk": [],
        "basis_note": DIDA_BASIS_NOTE,
        "native_id": str(hotel_id) if hotel_id is not None else None,
    }


def search_dida(location: str, check_in: str, check_out: str, *, nights: int,
                adults: int = 2, star_ratings: list[int] | None = None,
                max_price_per_night: int | None = None, country_code: str = "GB",
                origin_query: str | None = None, limit: int = 20,
                timeout: int = 40, **_ignored) -> list[dict]:
    """Search DIDA's hosted MCP. Prices USD, total-stay. Bearer from disk."""
    key = _read_rollinggo_key()
    place = _dida_place(location)
    sid = _dida_initialize(key, timeout)
    args: dict = {
        "place": place,
        "placeType": DIDA_CITY_PLACETYPE,
        "checkInParam": {
            "checkInDate": check_in,
            "stayNights": nights,
            "adultCount": max(1, adults),
        },
        "originQuery": origin_query or (
            f"hotels in {place} for {nights} night(s) from {check_in}, cheapest first"
        ),
        "countryCode": country_code,
        "size": min(max(1, limit), 20),
    }
    if star_ratings:
        args["filterOptions"] = {"starRatings": sorted(star_ratings)}
    if max_price_per_night is not None:
        args["hotelTags"] = {"maxPricePerNight": max_price_per_night}

    rpc, _ = _dida_rpc({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "searchHotels", "arguments": args},
    }, sid, key, timeout)
    payload = _parse_json_payload(extract_tool_text(rpc, "dida"), "dida")
    hotels = _dida_hotels(payload)
    records = []
    for h in hotels:
        if not isinstance(h, dict):
            continue
        rec = _dida_record(h)
        if rec is not None:
            records.append(rec)
    return records


# ---------------------------------------------------------------------------
# FX — Frankfurter (keyless, ECB rates) — lifted verbatim from flight_search
# ---------------------------------------------------------------------------

def fetch_fx_rates(bases: set[str], target: str, timeout: int = 10) -> dict:
    """Fetch base->target rates for every currency that isn't the target."""
    rates: dict = {}
    for base in sorted(bases):
        if base == target:
            continue
        try:
            resp = requests.get(FRANKFURTER_URL,
                                params={"base": base, "symbols": target},
                                headers={"User-Agent": USER_AGENT}, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            rates[f"{base}->{target}"] = {"rate": data["rates"][target],
                                          "date": data["date"]}
        except (requests.RequestException, KeyError, ValueError) as e:
            raise SourceError(f"frankfurter: {base}->{target} failed: {e}")
    return rates


# ---------------------------------------------------------------------------
# Merge / rank — normalize (FX->target + basis->total-stay), dedupe, rank
# ---------------------------------------------------------------------------

_NAME_STOPWORDS = {
    "hotel", "hotels", "the", "inn", "suites", "suite", "by", "and", "de",
    "spa", "resort", "house", "apartments", "apartment", "lodge", "motel",
}


def _name_tokens(name: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", name.lower())
            if len(t) >= 4 and t not in _NAME_STOPWORDS}


def _coord_key(rec: dict, dp: int = 3):
    if rec.get("lat") is None or rec.get("long") is None:
        return None
    return (round(rec["lat"], dp), round(rec["long"], dp))


def _normalize(rec: dict, target: str, fx_rates: dict, nights: int) -> dict | None:
    """FX-convert AND collapse per-night/total-stay to one total-stay number.

    Returns None (loud exclusion upstream) when the record's currency has no
    rate — we never rank across un-converted currencies.
    """
    total_native = rec["price"] * nights if rec["price_basis"] == "per_night" else rec["price"]
    if rec["currency"] == target:
        total_conv = round(total_native, 2)
    else:
        fx = fx_rates.get(f"{rec['currency']}->{target}")
        if fx is None:
            return None
        total_conv = round(total_native * fx["rate"], 2)
    return {
        **rec,
        "total_stay_converted": total_conv,
        "per_night_converted": round(total_conv / nights, 2) if nights else total_conv,
        "converted_currency": target,
        "nights": nights,
    }


def _within_source_dedupe(records: list[dict]) -> list[dict]:
    """Collapse same-source duplicates on the native id, keep cheapest total.
    Records without a native id pass through (losing one is worse than a dup)."""
    by_id: dict = {}
    passthrough: list[dict] = []
    for rec in records:
        nid = rec.get("native_id")
        if nid is None:
            passthrough.append(rec)
            continue
        key = (rec["source"], nid)
        if key not in by_id or rec["total_stay_converted"] < by_id[key]["total_stay_converted"]:
            by_id[key] = rec
    return list(by_id.values()) + passthrough


def _cross_source_merge(records: list[dict]) -> list[dict]:
    """Conservatively fold the same hotel seen across sources into one row.

    Match = rounded lat/long (~3dp) AND a shared significant name token.
    Otherwise keep both (a false-merge hides a real option; a false-split
    only shows a dup). The cheaper row wins; the pricier one is recorded in
    `alt_prices` so the relay can say "GBP X on stays, GBP Y via DIDA".
    Thresholds are deliberately tight pending real dual-source data.
    """
    used = [False] * len(records)
    out: list[dict] = []
    for i, rec in enumerate(records):
        if used[i]:
            continue
        used[i] = True
        group = [rec]
        ck = _coord_key(rec)
        toks = _name_tokens(rec["name"])
        if ck is not None and toks:
            for j in range(i + 1, len(records)):
                if used[j] or records[j]["source"] == rec["source"]:
                    continue
                other = records[j]
                if _coord_key(other) == ck and (_name_tokens(other["name"]) & toks):
                    group.append(other)
                    used[j] = True
        group.sort(key=lambda r: r["total_stay_converted"])
        primary = dict(group[0])
        if len(group) > 1:
            # Price / booking_url / source are offer-level — keep the cheapest
            # offer's. But rating / reviews / star / location are HOTEL-level:
            # backfill them from whichever grouped record carries them, so a
            # metadata-poor winning offer (DIDA's net rate has no rating,
            # reviews, or landmarks) doesn't erase the richer source's identity
            # — and doesn't sink a well-rated hotel under --sort rating by
            # inheriting a null rating.
            for field in ("rating", "review_count", "star", "distance", "address"):
                if primary.get(field) is None:
                    primary[field] = next(
                        (g[field] for g in group if g.get(field) is not None), None)
            if not primary.get("nearby"):
                primary["nearby"] = next(
                    (g["nearby"] for g in group if g.get("nearby")), [])
            primary["alt_prices"] = [
                {"source": g["source"],
                 "total_stay_converted": g["total_stay_converted"],
                 "booking_url": g["booking_url"]}
                for g in group[1:]
            ]
        out.append(primary)
    return out


def _sort_key(sort: str):
    if sort == "rating":
        return lambda r: (r.get("rating") is None, -(r.get("rating") or 0.0),
                          r["total_stay_converted"])
    # price (default): cheapest total-stay, higher rating breaks ties
    return lambda r: (r["total_stay_converted"], r.get("rating") is None,
                      -(r.get("rating") or 0.0))


def merge_and_rank(per_source: dict[str, list[dict]], target_currency: str,
                   fx_rates: dict, nights: int, *, per_source_cap: int = 20,
                   limit: int = 15, sort: str = "price") -> list[dict]:
    """Cap per source, normalize (FX + basis->total-stay), dedupe, rank."""
    pool: list[dict] = []
    for records in per_source.values():
        # Cap on the native price ascending. Basis is homogeneous within a
        # single source, so the cheapest-N pre-filter is well-defined here.
        capped = sorted(records, key=lambda r: r["price"])[:per_source_cap]
        for rec in capped:
            norm = _normalize(rec, target_currency, fx_rates, nights)
            if norm is not None:
                pool.append(norm)
    pool = _within_source_dedupe(pool)
    pool = _cross_source_merge(pool)
    pool.sort(key=_sort_key(sort))
    return pool[:limit]


# ---------------------------------------------------------------------------
# Orchestration + CLI
# ---------------------------------------------------------------------------

SOURCES = {
    "stays": search_stays,
    "dida": search_dida,
}


def _nights(check_in: str, check_out: str) -> int:
    ci = datetime.strptime(check_in, "%Y-%m-%d")
    co = datetime.strptime(check_out, "%Y-%m-%d")
    n = (co - ci).days
    if n < 1:
        raise ValueError("check_out must be at least one night after check_in")
    return n


def search_hotels(location: str, check_in: str, check_out: str, *,
                  adults: int = 2, currency: str = "GBP",
                  sources: list[str] | None = None, sort: str = "price",
                  star_ratings: list[int] | None = None,
                  max_price_per_night: int | None = None,
                  country_code: str = "GB", origin_query: str | None = None,
                  per_source_cap: int = 20, limit: int = 15) -> dict:
    """Run the multi-source search. Every source degrades independently."""
    nights = _nights(check_in, check_out)
    sources = sources or ["stays"]  # keyless default; DIDA is opt-in (needs a key)
    status: dict = {}
    per_source: dict[str, list[dict]] = {}

    for name in sources:
        fn = SOURCES.get(name)
        if fn is None:
            status[name] = {"status": "error", "error": f"unknown source {name!r}"}
            continue
        try:
            records = fn(location, check_in, check_out, nights=nights, adults=adults,
                         currency=currency, sort=sort, star_ratings=star_ratings,
                         max_price_per_night=max_price_per_night,
                         country_code=country_code, origin_query=origin_query,
                         limit=per_source_cap)
            per_source[name] = records
            status[name] = {"status": "ok", "count": len(records)}
        except (SourceError, requests.RequestException) as e:
            status[name] = {"status": "unavailable", "error": str(e)[:300]}

    target = currency.upper()
    currencies = {r["currency"] for recs in per_source.values() for r in recs}
    fx_rates: dict = {}
    fx_failed: dict = {}
    for cur in sorted(currencies - {target}):
        try:
            fx_rates.update(fetch_fx_rates({cur}, target))
        except SourceError as e:
            fx_failed[cur] = str(e)
    fx_error = "; ".join(fx_failed.values()) or None
    if fx_failed:
        for name, recs in per_source.items():
            bad = {r["currency"] for r in recs} & set(fx_failed)
            if bad and status[name]["status"] == "ok":
                status[name]["note"] = (
                    f"excluded from ranking: FX unavailable for {sorted(bad)}")

    results = merge_and_rank(per_source, target, fx_rates, nights,
                             per_source_cap=per_source_cap, limit=limit, sort=sort)
    return {
        "query": {"location": location, "check_in": check_in, "check_out": check_out,
                  "nights": nights, "adults": adults, "currency": target,
                  "sort": sort, "sources": sources},
        "fx": fx_rates or None,
        "fx_error": fx_error,
        "sources": status,
        "results": results,
    }


def _pretty(out: dict) -> str:
    q = out["query"]
    lines = [
        f"{q['location']}  {q['check_in']} -> {q['check_out']} "
        f"({q['nights']} night{'s' if q['nights'] != 1 else ''}, {q['adults']} adults)  [{q['currency']}]"
    ]
    for name, st in out["sources"].items():
        detail = f"{st.get('count', 0)} results" if st["status"] == "ok" else st.get("error", "")
        note = f"  !! {st['note']}" if st.get("note") else ""
        lines.append(f"  {name:<7} {st['status']:<12} {detail}{note}")
    if out.get("fx"):
        for pair, info in out["fx"].items():
            lines.append(f"  fx {pair} = {info['rate']} ({info['date']})")
    lines.append("")
    if not out["results"]:
        lines.append("No ranked results.")
    cur = q["currency"]
    for i, r in enumerate(out["results"], 1):
        star = f"{r['star']:g}*" if r.get("star") else "   "
        rating = ""
        if r.get("rating") is not None:
            rc = f", {r['review_count']} reviews" if r.get("review_count") else ""
            rating = f"  (rating {r['rating']}{rc})"
        lines.append(
            f"{i:>2}. {r['total_stay_converted']:>9.2f} {cur} total"
            f"  ({r['per_night_converted']:.2f}/night)  {star}{rating}"
            f"  {r['name']}  ({r['source']})")
        lines.append(f"      {r['basis_note']}")
        if r["currency"] != cur:
            basis = "total" if r["price_basis"] == "total_stay" else "per-night"
            lines.append(f"      native: {r['price']:.2f} {r['currency']} ({basis})")
        if r.get("nearby"):
            nb = r["nearby"][0]
            when = f" ({nb['distance_text']})" if nb.get("distance_text") else ""
            lines.append(f"      near {nb['name']}{when}")
        elif r.get("distance"):
            lines.append(f"      nearest landmark: {r['distance']}")
        if r.get("address"):
            lines.append(f"      {r['address']}")
        for alt in r.get("alt_prices", []):
            lines.append(f"      also {alt['total_stay_converted']:.2f} {cur} via {alt['source']}")
        if r.get("risk"):
            lines.append(f"      !! {'; '.join(r['risk'])}")
        if r.get("booking_url"):
            lines.append(f"      {r['booking_url']}")
    return "\n".join(lines)


def _parse_stars(raw: str | None) -> list[int] | None:
    if not raw:
        return None
    stars = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        n = int(part)
        if not 1 <= n <= 5:
            raise ValueError(f"star rating must be 1-5, got {n}")
        stars.append(n)
    return stars or None


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Keyless multi-source hotel search (stays/Google Hotels + DIDA/RollingGo)")
    p.add_argument("location", help='city, "<City>, <Country>" (e.g. "Manchester, UK")')
    p.add_argument("check_in", help="check-in date YYYY-MM-DD")
    p.add_argument("check_out", help="check-out date YYYY-MM-DD")
    p.add_argument("--adults", type=int, default=2)
    p.add_argument("--currency", default="GBP", help="target/display currency (default GBP)")
    p.add_argument("--sources", default="stays",
                   help="comma list of stays,dida (default stays; add dida "
                        "once ROLLINGGO_KEY is set)")
    p.add_argument("--sort", default="price", choices=["price", "rating"],
                   help="rank by cheapest total-stay (default) or guest rating")
    p.add_argument("--stars", default=None, help="comma list of star classes 1-5 (e.g. 3,4)")
    p.add_argument("--max-per-night", type=int, default=None,
                   help="DIDA per-night price cap (native USD terms)")
    p.add_argument("--country", default="GB", help="ISO country code hint (default GB)")
    p.add_argument("--limit", type=int, default=15, help="max ranked results")
    p.add_argument("--per-source-cap", type=int, default=20)
    p.add_argument("--pretty", action="store_true", help="human output instead of JSON")
    args = p.parse_args(argv)

    try:
        _nights(args.check_in, args.check_out)
    except ValueError as e:
        p.error(f"bad dates: {e}")
    try:
        stars = _parse_stars(args.stars)
    except ValueError as e:
        p.error(str(e))

    out = search_hotels(
        args.location, args.check_in, args.check_out,
        adults=args.adults, currency=args.currency,
        sources=[s.strip() for s in args.sources.split(",") if s.strip()],
        sort=args.sort, star_ratings=stars, max_price_per_night=args.max_per_night,
        country_code=args.country, per_source_cap=args.per_source_cap, limit=args.limit)

    if args.pretty:
        print(_pretty(out))
    else:
        print(json.dumps(out, indent=2))
    all_dead = all(st["status"] != "ok" for st in out["sources"].values())
    return 1 if (all_dead and not out["results"]) else 0


def main() -> int:
    """Console entry point (`travel-hotels`; see [project.scripts])."""
    return _cli()


if __name__ == "__main__":
    sys.exit(main())
