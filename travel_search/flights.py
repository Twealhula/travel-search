"""Keyless multi-source flight search over official MCP endpoints.

Sources (each independently degradable — a dead endpoint marks itself
unavailable, never silently empties the merge):

- Kiwi     (https://mcp.kiwi.com)              PRIMARY. Virtual-interlining
           engine — returns self-transfer combos already stitched, priced,
           and bookable (the fare class Google's tfs endpoint never carries).
- Fliggy   (https://flyai.open.fliggy.com/mcp) China-carrier directs with
           all-in CNY pricing (verified tax-inclusive to the pound against
           booking sites, 2026-07-11). HMAC-signed requests using the public
           default credential from @fly-ai/flyai-cli v1.0.6; signing scheme
           adapted from FlyClaw's sources/fliggy_mcp.py.
- Skiplagged (https://mcp.skiplagged.com/mcp)  optional cross-check; returns
           markdown tables, prices USD. NOT the REST scrape (base-fare trap).

Merge/rank layer (clean-room, spec informed by MikkoParkkola/trvl —
no code copied): never rank across mismatched currencies (Frankfurter FX,
rate+date stamped on output), fare_type tag (single_ticket vs self_transfer)
on every record with a loud risk note on self-transfers, cap-per-source
before merging, dedupe-then-Pareto on (price, duration, stops),
cheapest-first output.

CLI:
    travel-flights LHR PEK 2026-07-24 --pretty
    travel-flights LHR PEK 2026-07-24 \
        --return-date 2026-08-10 --currency GBP --sources kiwi,fliggy

Without installing, from the repo root:
    python -m travel_search.flights LHR PEK 2026-07-24 --pretty
"""

from __future__ import annotations

import argparse
import base64
import getpass
import gzip
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import sys
import time
from datetime import datetime, timezone

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Optional: load a local .env so a custom Fliggy credential override
# (FLIGGY_API_KEY / FLIGGY_SIGN_SECRET, read at module load below) can live in a
# gitignored file rather than the shell environment. No-op if python-dotenv
# isn't installed or there's no .env — flights are keyless and never require it.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ---------------------------------------------------------------------------
# Shared plumbing
# ---------------------------------------------------------------------------

USER_AGENT = "travel-search/1.0"
FRANKFURTER_URL = "https://api.frankfurter.dev/v1/latest"

SELF_TRANSFER_RISK = (
    "Self-transfer: separate ticket contracts — no through-checked bags and "
    "no misconnect protection unless booked as one Kiwi order under their "
    "guarantee."
)

HIDDEN_CITY_RISK = (
    "Hidden-city: a leg is ticketed beyond the shown destination and you exit "
    "at the layover — no checked bags at all (they would fly on), one-way "
    "only, airline ToS risk."
)


class SourceError(Exception):
    """A flight source failed (endpoint down, shape rotated, validation error)."""


_last_request_ts = 0.0


def _throttle(min_interval: float = 0.5) -> None:
    """Self-throttle outbound MCP calls to ~2 req/s (trvl's discipline)."""
    global _last_request_ts
    wait = _last_request_ts + min_interval - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_request_ts = time.monotonic()


def unwrap_jsonrpc(body: str) -> dict:
    """Parse a JSON-RPC response that may be bare JSON or SSE-framed.

    SSE frames arrive as `data:` lines; one event's multiple data lines are
    joined with newline per the SSE spec. Returns the last frame that carries
    a result or error. Raises SourceError when nothing usable is found.
    """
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
    """Pull the text content out of a tools/call result envelope.

    Raises SourceError on JSON-RPC errors, isError results, or empty content.
    Validation errors arrive as *content text* on some servers (Kiwi), so the
    caller decides whether the text is data or an error message.
    """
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
        # Kiwi returns validation errors as plain content text, not RPC errors.
        raise SourceError(f"{source}: non-JSON tool payload (likely a validation error): {text[:300]}")


# ---------------------------------------------------------------------------
# Kiwi MCP — virtual interlining / self-transfers (PRIMARY)
# ---------------------------------------------------------------------------

KIWI_URL = "https://mcp.kiwi.com"
KIWI_PROTOCOL_VERSION = "2025-06-18"

# economy/premium/business/first -> Kiwi booking-class codes
KIWI_CABIN = {"economy": "M", "premium": "W", "business": "C", "first": "F"}

# Explicit self-transfer markers to look for first. Verified live 2026-07-11:
# NO such flag exists anywhere in the response (identical key sets for
# self-transfer vs nonstop itineraries) — this probe list is future-proofing
# in case Kiwi's schema grows one. The real signal hides in the itinerary id
# (see _kiwi_ticket_analysis). Also verified: bookingUrl values are
# per-session tokens, not stable identifiers — re-searching mints fresh URLs
# for the same fare.
_KIWI_FLAG_KEYS = ("selfTransfer", "self_transfer", "virtualInterlining",
                   "virtual_interlining", "isVirtualInterlining", "guarantee")

_KIWI_ID_TOKEN_RE = re.compile(r"[0-9a-f]{8,}_\d+$")


def _kiwi_ticket_analysis(itin: dict, n_segments: int) -> tuple[int, bool] | None:
    """Decode the undocumented itinerary id into (ticket count, hidden sector).

    The id is '|'-separated `<ticket-root>_<sector-index>` tokens. Verified
    against a live checkout 2026-07-11: distinct roots = separate ticket
    contracts (the true self-transfer signal — catches same-carrier splits
    that carrier inference misses); more sector tokens than displayed
    segments = a hidden onward sector the passenger is expected to skip
    (hidden-city — e.g. the GBP 425 DUB->PEK leg ticketed DUB->PEK->SHA, and
    a GBP 678 CA "nonstop" ticketed beyond PEK). Opaque, undocumented format:
    returns None whenever the shape doesn't match, so callers fall back to
    carrier inference rather than trust a rotated encoding.
    """
    tokens = [t for t in (itin.get("id") or "").split("|") if t]
    if not tokens or not all(_KIWI_ID_TOKEN_RE.fullmatch(t) for t in tokens):
        return None
    if len(tokens) < n_segments:  # fewer sectors than flights shown — shape rotated
        return None
    roots = {t.rsplit("_", 1)[0] for t in tokens}
    return len(roots), len(tokens) > n_segments


def _kiwi_date(date: str) -> str:
    """YYYY-MM-DD -> DD/MM/YYYY (Kiwi wants day/month/year)."""
    d = datetime.strptime(date, "%Y-%m-%d")
    return d.strftime("%d/%m/%Y")


def _kiwi_rpc(payload: dict, session_id: str | None, timeout: int) -> tuple[dict, str | None]:
    """POST one JSON-RPC message to Kiwi; returns (response, session_id)."""
    _throttle()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": USER_AGENT,
    }
    if session_id:
        headers["mcp-session-id"] = session_id
    resp = requests.post(KIWI_URL, json=payload, headers=headers, timeout=timeout)
    if resp.status_code >= 400:
        raise SourceError(f"kiwi: HTTP {resp.status_code}: {resp.text[:200]}")
    sid = resp.headers.get("mcp-session-id") or session_id
    if "id" not in payload:  # notification: no response body expected
        return {}, sid
    return unwrap_jsonrpc(resp.text), sid


def _kiwi_initialize(timeout: int) -> str | None:
    rpc, sid = _kiwi_rpc({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": KIWI_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "travel-search", "version": "1.0"},
        },
    }, None, timeout)
    if rpc.get("error"):
        err = rpc["error"]
        raise SourceError(f"kiwi: initialize error {err.get('code')}: {err.get('message')}")
    try:
        _kiwi_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid, timeout)
    except (SourceError, requests.RequestException):
        pass  # stateless servers may reject the notification; the call still works
    return sid


def _kiwi_fare_type(itin: dict) -> tuple[str, bool, bool]:
    """Classify an itinerary as single_ticket / self_transfer (+ hidden-city).

    Returns (fare_type, inferred, hidden_city). Order of trust: an explicit
    boolean flag if the server ever grows one; the itinerary-id ticket
    analysis (distinct ticket roots = separate contracts — catches
    same-carrier splits and clears legitimate interline single-tickets);
    unaffiliated-carrier inference as the last resort.
    """
    out_segs = (itin.get("outbound") or {}).get("segments") or []
    in_segs = (itin.get("inbound") or {}).get("segments") or []
    analysis = _kiwi_ticket_analysis(itin, len(out_segs) + len(in_segs))
    hidden = analysis[1] if analysis else False
    for obj in [itin, itin.get("outbound") or {}, *out_segs]:
        for key in _KIWI_FLAG_KEYS:
            val = obj.get(key)
            if isinstance(val, bool):
                return ("self_transfer" if val else "single_ticket"), False, hidden
    if analysis:
        return ("self_transfer" if analysis[0] > 1 else "single_ticket"), True, hidden
    carriers = {s.get("carrier") for s in out_segs if s.get("carrier")}
    if len(out_segs) > 1 and len(carriers) > 1:
        return "self_transfer", True, hidden
    return "single_ticket", True, hidden


def _kiwi_segments(leg: dict | None) -> list[dict]:
    out = []
    for s in (leg or {}).get("segments") or []:
        out.append({
            "from": s.get("from", ""),
            "to": s.get("to", ""),
            "departure": s.get("departureTime", ""),
            "arrival": s.get("arrivalTime", ""),
            "carrier": s.get("carrier", ""),
            "flight_number": s.get("flightNumber", ""),
        })
    return out


def search_kiwi(origin: str, destination: str, date: str, *,
                return_date: str | None = None, adults: int = 1,
                currency: str = "GBP", cabin: str = "economy",
                timeout: int = 30) -> list[dict]:
    """Search Kiwi's keyless MCP. Returns normalized records, native currency."""
    sid = _kiwi_initialize(timeout)
    args: dict = {
        "flyFrom": origin.upper(),
        "flyTo": destination.upper(),
        "departureDate": _kiwi_date(date),
        "adults": adults,
        "currency": currency.upper(),
        "locale": "en",
        "cabinClass": KIWI_CABIN.get(cabin, "M"),
        "sort": "price",
    }
    if return_date:
        args["returnDate"] = _kiwi_date(return_date)
    rpc, _ = _kiwi_rpc({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "search-flight", "arguments": args},
    }, sid, timeout)
    payload = _parse_json_payload(extract_tool_text(rpc, "kiwi"), "kiwi")

    if isinstance(payload, list):  # pre-v1.15 servers returned a bare array
        itineraries, resp_currency = payload, currency.upper()
    elif isinstance(payload, dict):
        itineraries = payload.get("itineraries") or []
        resp_currency = payload.get("currency") or currency.upper()
        promised = payload.get("resultsCount")
        if promised and not itineraries:
            raise SourceError(f"kiwi: {promised} results promised but none returned")
    else:
        raise SourceError(f"kiwi: unexpected payload type {type(payload).__name__}")
    if not isinstance(itineraries, list):
        raise SourceError(f"kiwi: unexpected itineraries type {type(itineraries).__name__}")

    records = []
    for itin in itineraries:
        if not isinstance(itin, dict):
            continue
        outbound = itin.get("outbound") or {}
        segs = _kiwi_segments(outbound)
        endpoints = (outbound.get("from") or (segs[0]["from"] if segs else ""),
                     outbound.get("to") or (segs[-1]["to"] if segs else ""))
        if not endpoints[0] or not endpoints[1]:
            continue  # routeless entry — never emit a no-leg fare
        price = itin.get("price")
        if price is None:
            continue
        fare_type, inferred, hidden_city = _kiwi_fare_type(itin)
        duration = itin.get("totalDurationSeconds")
        stops = outbound.get("stops")
        if stops is None:
            stops = max(len(segs) - 1, 0)
        risks = []
        if fare_type == "self_transfer":
            risks.append(SELF_TRANSFER_RISK)
        if hidden_city:
            risks.append(HIDDEN_CITY_RISK)
        ret_segs = _kiwi_segments(itin.get("inbound"))
        ret_stops = None
        if ret_segs:
            ret_stops = (itin.get("inbound") or {}).get("stops")
            if ret_stops is None:
                ret_stops = max(len(ret_segs) - 1, 0)
        rec = {
            "source": "kiwi",
            "price": float(price),
            "currency": resp_currency,
            "fare_type": fare_type,
            "fare_type_inferred": inferred,
            "hidden_city": hidden_city,
            "risk": " ".join(risks) or None,
            "duration_minutes": duration // 60 if duration else None,
            "stops": int(stops),
            "carriers": sorted({s["carrier"] for s in segs if s["carrier"]}),
            "route": "->".join([endpoints[0]] + ([s["to"] for s in segs] if segs else [endpoints[1]])),
            "segments": segs,
            "return_segments": ret_segs or None,
            "return_stops": ret_stops,
            "booking_url": itin.get("bookingUrl"),
        }
        records.append(rec)
    if itineraries and not records:
        raise SourceError(f"kiwi: decoded 0 of {len(itineraries)} itineraries (shape rotated?)")
    return records


# ---------------------------------------------------------------------------
# Fliggy MCP — China-carrier directs, all-in CNY
# (signing scheme adapted from FlyClaw sources/fliggy_mcp.py, which
#  reverse-engineered @fly-ai/flyai-cli v1.0.6; bundled public credential)
# ---------------------------------------------------------------------------

FLIGGY_URL = "https://flyai.open.fliggy.com/mcp"
# The public default credential shipped in the @fly-ai/flyai-cli npm package
# (v1.0.6) — NOT a private secret. Override with your own via the env vars.
FLIGGY_API_KEY = os.environ.get(
    "FLIGGY_API_KEY", "sk-faRn8Kp2QzXvLm9YtA4EjHcWbS7oUdG5iF3xNqV6rZ")
FLIGGY_SIGN_SECRET = os.environ.get(
    "FLIGGY_SIGN_SECRET", "XSbdYnucPARDc9knhD8+X6hxdD1Nh6ZGI6Hadg25kBw=")
FLIGGY_TTID = "ai2c(sk.clawhub)"


def _sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _fliggy_signature(method: str, pathname: str, timestamp_ms: str,
                      nonce: str, body: str, auth: str) -> str:
    """HMAC-SHA256 over METHOD\\nPATH\\nTS\\nNONCE\\nSHA256(body)\\nSHA256(auth), base64url no padding."""
    auth = auth if auth.startswith("Bearer ") else f"Bearer {auth}"
    sign_string = "\n".join([method, pathname, timestamp_ms, nonce,
                             _sha256_hex(body), _sha256_hex(auth)])
    sig = hmac.new(FLIGGY_SIGN_SECRET.encode(), sign_string.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).rstrip(b"=").decode()


def _fliggy_device_id() -> str:
    """Stable 64-hex device id, derived deterministically (no cache file)."""
    return _sha256_hex(f"{platform.node()}|{getpass.getuser()}")


def _fliggy_context() -> dict:
    cpus = os.cpu_count() or 1
    os_type = platform.system().lower()
    node_version = "v22.22.0"
    return {
        "machine": {
            "platform": os_type, "arch": platform.machine(), "cpus": cpus,
            "memoryTierGB": 8, "osType": os_type, "nodeVersion": node_version,
            "osReleaseMajor": platform.release().split(".")[0],
        },
        "fingerprint": {
            "language": "en", "platform": os_type,
            "userAgent": f"flyai-cli/1.0.6 (Node.js {node_version}; {os_type} {platform.machine()})",
            "hardwareConcurrency": cpus, "deviceMemory": 8, "clientSurface": "cli",
            "timezoneOffset": int(datetime.now(timezone.utc).astimezone()
                                  .utcoffset().total_seconds() // 60),
            "deviceId": _fliggy_device_id(),
        },
    }


def _fliggy_ff_ctx() -> str:
    """gzip(context) encrypted AES-256-GCM with SHA256(sign secret), 0x01 || iv || ct."""
    compressed = gzip.compress(json.dumps(_fliggy_context()).encode("utf-8"))
    key = hashlib.sha256(FLIGGY_SIGN_SECRET.encode()).digest()
    iv = os.urandom(12)
    encrypted = AESGCM(key).encrypt(iv, compressed, None)
    return base64.b64encode(bytes([0x01]) + iv + encrypted).decode()


def _fliggy_call(tool: str, arguments: dict, timeout: int) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": tool, "arguments": arguments}})
    timestamp_ms = str(int(time.time() * 1000))
    nonce = secrets.token_hex(16)
    auth = f"Bearer {FLIGGY_API_KEY}"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": auth,
        "x-ff-ctx": _fliggy_ff_ctx(),
        "x-ttid": FLIGGY_TTID,
        "User-Agent": "flyai-cli/1.0.6",
        "x-flyai-ts": timestamp_ms,
        "x-flyai-sign-ver": "7",
        "x-flyai-sign-alg": "hmac-sha256",
        "x-flyai-nonce": nonce,
        "x-flyai-sign": _fliggy_signature("POST", "/mcp", timestamp_ms, nonce, body, auth),
    }
    _throttle()
    resp = requests.post(FLIGGY_URL, headers=headers, data=body, timeout=timeout)
    if resp.status_code >= 400:
        raise SourceError(f"fliggy: HTTP {resp.status_code}: {resp.text[:200]}")
    rpc = unwrap_jsonrpc(resp.text)
    payload = _parse_json_payload(extract_tool_text(rpc, "fliggy"), "fliggy")
    if not isinstance(payload, dict):
        raise SourceError(f"fliggy: unexpected payload type {type(payload).__name__}")
    return payload


def search_fliggy(origin: str, destination: str, date: str, *,
                  return_date: str | None = None, adults: int = 1,
                  cabin: str = "economy", limit: int | None = None,
                  timeout: int = 20, **_ignored) -> list[dict]:
    """Search Fliggy's MCP. Prices CNY, all-in. Single-ticket only by design.

    search_flight has no passenger-count param (verified via tools/list
    2026-07-11) and its server-side cabin filter is broken, so quotes are
    single-adult economy — refuse anything else rather than rank a
    wrong-scope price against the other sources.
    """
    if adults != 1:
        raise SourceError("fliggy: quotes are single-adult only (search_flight "
                          "has no passenger-count param); excluded for adults>1")
    if cabin != "economy":
        raise SourceError("fliggy: cabin filtering unsupported (server-side "
                          "param broken); economy only")
    args: dict = {"origin": origin.upper(), "destination": destination.upper(),
                  "depDate": date}
    if return_date:
        args["backDate"] = return_date
    if limit is not None:
        args["limit"] = limit
    data = _fliggy_call("search_flight", args, timeout)

    items = (data.get("data") or {}).get("itemList")
    if not items:
        msg = data.get("message") or "no itemList in response"
        # An empty result is data, not an outage — but surface the server note.
        if data.get("data") is not None:
            return []
        raise SourceError(f"fliggy: {msg}")

    def _fliggy_segments(segs_raw: list) -> list[dict]:
        return [{
            "from": s.get("depStationCode", ""),
            "to": s.get("arrStationCode", ""),
            "departure": (s.get("depDateTime") or "").replace(" ", "T")[:16],
            "arrival": (s.get("arrDateTime") or "").replace(" ", "T")[:16],
            "carrier": s.get("marketingTransportName", ""),
            "flight_number": s.get("marketingTransportNo", ""),
        } for s in segs_raw]

    records = []
    for item in items:
        journeys = item.get("journeys") or []
        if not journeys or not journeys[0].get("segments"):
            continue
        segs_raw = journeys[0]["segments"]
        try:
            price = float(item.get("ticketPrice", 0))
        except (TypeError, ValueError):
            price = 0.0
        if not price:
            continue
        segs = _fliggy_segments(segs_raw)
        ret_segs = []
        if return_date and len(journeys) >= 2:
            ret_segs = _fliggy_segments(journeys[1].get("segments") or [])
        try:
            duration = int(journeys[0].get("totalDuration") or segs_raw[0].get("duration") or 0) or None
        except (TypeError, ValueError):
            duration = None
        rec = {
            "source": "fliggy",
            "price": price,
            "currency": "CNY",
            "fare_type": "single_ticket",  # Fliggy sells its own constructed products
            "fare_type_inferred": False,
            "hidden_city": False,
            "risk": None,
            "duration_minutes": duration,
            "stops": len(segs) - 1,
            "carriers": sorted({s["carrier"] for s in segs if s["carrier"]}),
            "route": "->".join([segs[0]["from"]] + [s["to"] for s in segs]),
            "segments": segs,
            "return_segments": ret_segs or None,
            "return_stops": max(len(ret_segs) - 1, 0) if ret_segs else None,
            "booking_url": None,
        }
        records.append(rec)
    return records


# ---------------------------------------------------------------------------
# Skiplagged MCP — optional cross-check (markdown-table responses, USD)
# ---------------------------------------------------------------------------

SKIPLAGGED_URL = "https://mcp.skiplagged.com/mcp"


def _skiplagged_rpc(payload: dict, session_id: str | None, timeout: int) -> tuple[dict, str | None]:
    _throttle()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": USER_AGENT,
    }
    if session_id:
        headers["mcp-session-id"] = session_id
    resp = requests.post(SKIPLAGGED_URL, json=payload, headers=headers, timeout=timeout)
    if resp.status_code >= 400:
        raise SourceError(f"skiplagged: HTTP {resp.status_code}: {resp.text[:200]}")
    sid = resp.headers.get("mcp-session-id") or session_id
    if "id" not in payload:
        return {}, sid
    return unwrap_jsonrpc(resp.text), sid


_SKIP_SEGMENT_RE = re.compile(
    r"([A-Z]{3})\s*(?:->|→)\s*([A-Z]{3})\s*\("
    r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})[^)]*?(?:->|→)\s*"
    r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2})")


def _skip_duration_minutes(text: str) -> int | None:
    m = re.search(r"(\d+)h\s*(\d+)m", text)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.search(r"(\d+)h", text)
    if m:
        return int(m.group(1)) * 60
    m = re.search(r"(\d+)m", text)
    if m:
        return int(m.group(1))
    return None


def parse_skiplagged_markdown(text: str) -> list[dict]:
    """Parse Skiplagged MCP's markdown table into normalized records.

    Columns: | Price | Duration | Stops | Type | Airlines | Segments | Booking |
    """
    records = []
    in_table = False
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            in_table = False
            continue
        if "Price" in line and "Duration" in line:
            in_table = True
            continue
        if re.match(r"^\|[\s\-|]+\|$", line):
            continue
        if not in_table:
            continue
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if len(cells) < 6:
            continue
        price_str = cells[0].replace("$", "").replace(",", "").strip()
        try:
            price = float(price_str)
        except ValueError:
            continue
        stops_text = cells[2].lower()
        if "nonstop" in stops_text or "non-stop" in stops_text:
            stops = 0
        else:
            m = re.search(r"(\d+)\s*stop", stops_text)
            stops = int(m.group(1)) if m else 0
        type_text = cells[3].lower()
        hidden_city = "hidden" in type_text
        if hidden_city:
            fare_type = "hidden_city"
            risk = HIDDEN_CITY_RISK
        elif "self" in type_text or "virtual" in type_text or "separate" in type_text:
            fare_type = "self_transfer"
            risk = SELF_TRANSFER_RISK
        else:
            fare_type = "single_ticket"
            risk = None
        seg_matches = _SKIP_SEGMENT_RE.findall(cells[5]) if len(cells) > 5 else []
        segs = [{"from": a, "to": b, "departure": dep.replace(" ", "T"),
                 "arrival": arr.replace(" ", "T"), "carrier": "", "flight_number": ""}
                for a, b, dep, arr in seg_matches]
        route = "->".join([segs[0]["from"]] + [s["to"] for s in segs]) if segs else ""
        booking = cells[6] if len(cells) > 6 else ""
        url_m = re.search(r"\((https?://[^)]+)\)", booking) or re.search(r"(https?://\S+)", booking)
        records.append({
            "source": "skiplagged",
            "price": price,
            "currency": "USD",
            "fare_type": fare_type,
            "fare_type_inferred": False,
            "hidden_city": hidden_city,
            "risk": risk,
            "duration_minutes": _skip_duration_minutes(cells[1]),
            "stops": stops,
            "carriers": [cells[4]] if cells[4] else [],
            "route": route,
            "segments": segs,
            "return_segments": None,
            "return_stops": None,
            "booking_url": url_m.group(1) if url_m else None,
        })
    return records


def search_skiplagged(origin: str, destination: str, date: str, *,
                      return_date: str | None = None, cabin: str = "economy",
                      timeout: int = 30, **_ignored) -> list[dict]:
    """Search Skiplagged's keyless MCP (virtual interlining on by default).

    One-way only: this client sends no return date, so a round-trip search
    must refuse rather than rank a half-journey fare against round-trips.
    """
    if return_date:
        raise SourceError("skiplagged: one-way only (this client sends no "
                          "return date); excluded for round trips")
    sid = None
    rpc, sid = _skiplagged_rpc({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": KIWI_PROTOCOL_VERSION, "capabilities": {},
                   "clientInfo": {"name": "travel-search", "version": "1.0"}},
    }, sid, timeout)
    if rpc.get("error"):
        err = rpc["error"]
        raise SourceError(f"skiplagged: initialize error {err.get('code')}: {err.get('message')}")
    try:
        _skiplagged_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid, timeout)
    except (SourceError, requests.RequestException):
        pass
    args = {"origin": origin.upper(), "destination": destination.upper(),
            "departureDate": date, "includeVirtualInterlining": True}
    if cabin != "economy":
        args["fareClass"] = cabin
    rpc, _ = _skiplagged_rpc({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "sk_flights_search", "arguments": args},
    }, sid, timeout)
    return parse_skiplagged_markdown(extract_tool_text(rpc, "skiplagged"))


# ---------------------------------------------------------------------------
# FX — Frankfurter (keyless, ECB rates)
# ---------------------------------------------------------------------------

def fetch_fx_rates(bases: set[str], target: str, timeout: int = 10) -> dict:
    """Fetch base->target rates for every currency that isn't the target.

    Returns {"CNY->GBP": {"rate": 0.11, "date": "2026-07-10"}, ...}.
    Raises SourceError on any failure — callers must never rank unconverted.
    """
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
# Merge / rank
# ---------------------------------------------------------------------------

def _dedupe_key(rec: dict) -> tuple:
    flights = tuple(s["flight_number"] for s in rec["segments"])
    if not any(flights):
        # Flight-numberless records (Skiplagged) would all collapse onto the
        # route — key on the schedule instead so distinct itineraries survive.
        flights = tuple((s["from"], s["to"], s["departure"]) for s in rec["segments"]) \
            or (rec["route"],)
    return (rec["route"], flights)


def _risk_rank(rec: dict) -> int:
    """0 = single ticket, 1 = self-transfer, 2 = hidden-city."""
    if rec.get("hidden_city") or rec["fare_type"] == "hidden_city":
        return 2
    if rec["fare_type"] == "self_transfer":
        return 1
    return 0


def _pareto_filter(records: list[dict]) -> tuple[list[dict], int]:
    """Drop records strictly dominated on (price_converted, duration, stops).

    A record is dominated when another is <= on all three axes and < on at
    least one — and no riskier: a self-transfer or hidden-city fare never
    hides a safer ticket, however cheap. Records missing a duration are
    never used to dominate others and are never dropped for duration
    reasons (treated as unknown).
    """
    kept = []
    dropped = 0
    for rec in records:
        dominated = False
        for other in records:
            if other is rec:
                continue
            if _risk_rank(other) > _risk_rank(rec):
                continue
            if other["duration_minutes"] is None or rec["duration_minutes"] is None:
                continue
            le = (other["price_converted"] <= rec["price_converted"]
                  and other["duration_minutes"] <= rec["duration_minutes"]
                  and other["stops"] <= rec["stops"])
            lt = (other["price_converted"] < rec["price_converted"]
                  or other["duration_minutes"] < rec["duration_minutes"]
                  or other["stops"] < rec["stops"])
            if le and lt:
                dominated = True
                break
        if dominated:
            dropped += 1
        else:
            kept.append(rec)
    return kept, dropped


def merge_and_rank(per_source: dict[str, list[dict]], target_currency: str,
                   fx_rates: dict, *, per_source_cap: int = 20,
                   limit: int = 15, pareto: bool = True) -> tuple[list[dict], int]:
    """Cap per source, convert to target currency, dedupe, Pareto, rank.

    Records whose currency has no rate in fx_rates are excluded (never rank
    across mismatched currencies) — fetch rates for every source currency
    before calling. Returns (ranked records, dominated-drop count).
    """
    pool = []
    for records in per_source.values():
        for rec in sorted(records, key=lambda r: r["price"])[:per_source_cap]:
            if rec["currency"] == target_currency:
                converted = rec["price"]
            else:
                fx = fx_rates.get(f"{rec['currency']}->{target_currency}")
                if fx is None:
                    continue
                converted = round(rec["price"] * fx["rate"], 2)
            pool.append({**rec, "price_converted": converted,
                         "converted_currency": target_currency})

    # Dedupe identical routings (same route + flight numbers), keep cheapest.
    by_key: dict = {}
    for rec in pool:
        key = _dedupe_key(rec)
        if key not in by_key or rec["price_converted"] < by_key[key]["price_converted"]:
            by_key[key] = rec

    deduped = list(by_key.values())
    if pareto:
        ranked, dropped = _pareto_filter(deduped)
    else:
        ranked, dropped = deduped, 0
    ranked.sort(key=lambda r: r["price_converted"])
    return ranked[:limit], dropped


# ---------------------------------------------------------------------------
# Orchestration + CLI
# ---------------------------------------------------------------------------

SOURCES = {
    "kiwi": search_kiwi,
    "fliggy": search_fliggy,
    "skiplagged": search_skiplagged,
}


def search_flights(origin: str, destination: str, date: str, *,
                   return_date: str | None = None, adults: int = 1,
                   currency: str = "GBP", cabin: str = "economy",
                   sources: list[str] | None = None,
                   per_source_cap: int = 20, limit: int = 15,
                   pareto: bool = True) -> dict:
    """Run the multi-source search. Every source degrades independently."""
    sources = sources or ["kiwi", "fliggy"]
    status: dict = {}
    per_source: dict[str, list[dict]] = {}

    for name in sources:
        fn = SOURCES.get(name)
        if fn is None:
            status[name] = {"status": "error", "error": f"unknown source {name!r}"}
            continue
        try:
            records = fn(origin, destination, date, return_date=return_date,
                         adults=adults, currency=currency, cabin=cabin)
            per_source[name] = records
            status[name] = {"status": "ok", "count": len(records)}
        except (SourceError, requests.RequestException) as e:
            status[name] = {"status": "unavailable", "error": str(e)[:300]}

    target = currency.upper()
    currencies = {r["currency"] for recs in per_source.values() for r in recs}
    fx_rates: dict = {}
    fx_failed: dict = {}
    # One fetch per foreign currency so one dead pair doesn't discard the rest.
    for cur in sorted(currencies - {target}):
        try:
            fx_rates.update(fetch_fx_rates({cur}, target))
        except SourceError as e:
            fx_failed[cur] = str(e)
    fx_error = "; ".join(fx_failed.values()) or None
    if fx_failed:
        # Unconvertible sources are excluded from ranking, loudly.
        for name, recs in per_source.items():
            bad = {r["currency"] for r in recs} & set(fx_failed)
            if bad and status[name]["status"] == "ok":
                status[name]["note"] = (
                    f"excluded from ranking: FX unavailable for {sorted(bad)}")

    results, dropped = merge_and_rank(per_source, target, fx_rates,
                                      per_source_cap=per_source_cap, limit=limit,
                                      pareto=pareto)
    return {
        "query": {"origin": origin.upper(), "destination": destination.upper(),
                  "date": date, "return_date": return_date, "adults": adults,
                  "currency": target, "cabin": cabin, "sources": sources},
        "fx": fx_rates or None,
        "fx_error": fx_error,
        "sources": status,
        "results": results,
        "dropped_dominated": dropped,
    }


def _fmt_duration(minutes: int | None) -> str:
    if minutes is None:
        return "?"
    return f"{minutes // 60}h{minutes % 60:02d}m"


def _pretty(out: dict) -> str:
    q = out["query"]
    lines = [f"{q['origin']} -> {q['destination']}  {q['date']}"
             + (f"  (return {q['return_date']})" if q["return_date"] else "")
             + f"  [{q['currency']}]"]
    for name, st in out["sources"].items():
        detail = f"{st.get('count', 0)} results" if st["status"] == "ok" else st.get("error", "")
        note = f"  !! {st['note']}" if st.get("note") else ""
        lines.append(f"  {name:<11} {st['status']:<12} {detail}{note}")
    if out.get("fx"):
        for pair, info in out["fx"].items():
            lines.append(f"  fx {pair} = {info['rate']} ({info['date']})")
    lines.append("")
    if not out["results"]:
        lines.append("No ranked results.")
    for i, r in enumerate(out["results"], 1):
        tag = r["fare_type"] + ("?" if r["fare_type_inferred"] else "")
        if r.get("hidden_city") and r["fare_type"] != "hidden_city":
            tag += "+hidden-city"
        ret = (f" (+{r['return_stops']} back)"
               if r.get("return_stops") is not None else "")
        lines.append(
            f"{i:>2}. {r['price_converted']:>8.2f} {r['converted_currency']}"
            f"  {_fmt_duration(r['duration_minutes'])}"
            f"  {r['stops']} stop{'s' if r['stops'] != 1 else ''}{ret}"
            f"  [{tag}]  {r['route']}  ({r['source']})")
        carriers = ", ".join(r["carriers"])
        if carriers:
            lines.append(f"      {carriers}")
        if r["currency"] != r["converted_currency"]:
            lines.append(f"      native: {r['price']:.0f} {r['currency']}")
        if r["risk"]:
            lines.append(f"      !! {r['risk']}")
        if r["booking_url"]:
            lines.append(f"      {r['booking_url']}")
    if out["dropped_dominated"]:
        lines.append(f"\n({out['dropped_dominated']} dominated result(s) hidden)")
    return "\n".join(lines)


def _cli(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Keyless multi-source flight search (Kiwi + Fliggy + Skiplagged MCP)")
    p.add_argument("origin", help="IATA code, e.g. LHR")
    p.add_argument("destination", help="IATA code, e.g. PEK")
    p.add_argument("date", help="departure date YYYY-MM-DD")
    p.add_argument("--return-date", default=None, help="return date YYYY-MM-DD")
    p.add_argument("--adults", type=int, default=1)
    p.add_argument("--currency", default="GBP", help="target/display currency (default GBP)")
    p.add_argument("--cabin", default="economy",
                   choices=["economy", "premium", "business", "first"])
    p.add_argument("--sources", default="kiwi,fliggy",
                   help="comma list of kiwi,fliggy,skiplagged (default kiwi,fliggy)")
    p.add_argument("--limit", type=int, default=15, help="max ranked results")
    p.add_argument("--per-source-cap", type=int, default=20)
    p.add_argument("--no-pareto", action="store_true",
                   help="keep dominated results (Pareto can hide viable slower/pricier routings)")
    p.add_argument("--pretty", action="store_true", help="human output instead of JSON")
    args = p.parse_args(argv)

    try:
        datetime.strptime(args.date, "%Y-%m-%d")
        if args.return_date:
            datetime.strptime(args.return_date, "%Y-%m-%d")
    except ValueError as e:
        p.error(f"bad date: {e}")

    out = search_flights(
        args.origin, args.destination, args.date,
        return_date=args.return_date, adults=args.adults,
        currency=args.currency, cabin=args.cabin,
        sources=[s.strip() for s in args.sources.split(",") if s.strip()],
        per_source_cap=args.per_source_cap, limit=args.limit,
        pareto=not args.no_pareto)

    if args.pretty:
        print(_pretty(out))
    else:
        print(json.dumps(out, indent=2))
    # Exit nonzero only when every source failed AND nothing ranked.
    all_dead = all(st["status"] != "ok" for st in out["sources"].values())
    return 1 if (all_dead and not out["results"]) else 0


def main() -> int:
    """Console entry point (`travel-flights`; see [project.scripts])."""
    return _cli()


if __name__ == "__main__":
    sys.exit(main())
