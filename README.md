# travel-search

**Keyless, multi-source flight & hotel price search from the command line.**

Two small CLI tools — `travel-flights` and `travel-hotels` — that price a route
or a stay across several live sources at once, normalize the results so they're
actually comparable (currency-converted with a stamped FX rate, per-night vs
total-stay reconciled), and print a ranked shortlist with booking deep-links.

They are **query tools, not booking tools**. The output is a shortlist to act
on — never a purchase. Always confirm the price on the provider's own site
before you book.

The primary sources need **no API key at all**. One optional hotel source
(DIDA) takes a key if you have one.

---

## What it searches

**Flights** — `travel-flights`

| Source | Keyless | Notes |
|---|---|---|
| **Kiwi** (`mcp.kiwi.com`) | ✅ | Primary. Virtual-interlining engine — returns self-transfer combos already stitched and priced. |
| **Fliggy** (`flyai.open.fliggy.com`) | ✅ | China-carrier directs, all-in CNY. Uses the `flyai-cli` public default credential. |
| **Skiplagged** (`mcp.skiplagged.com`) | ✅ | Optional cross-check (`--sources kiwi,fliggy,skiplagged`). One-way only; prices USD. |

Every fare is tagged `single_ticket` or `self_transfer`, and self-transfers /
hidden-city fares carry a loud risk note (separate ticket contracts, no
through-checked bags, no misconnect protection) — that's *why* a combo is
cheaper, so the caveat travels with the price.

**Hotels** — `travel-hotels`

| Source | Keyless | Notes |
|---|---|---|
| **stays** (Google Hotels) | ✅ | Primary + default. Real unmasked prices, the currency you ask for, **per-night**. |
| **DIDA** (`mcp.rollinggo.ai`) | 🔑 | Optional B2B-wholesaler cross-check. Needs a RollingGo key. Prices **USD, total-stay**. |

Both sources degrade independently — if one returns nothing, the other still
ranks, and the tool tells you which source degraded rather than failing the
whole search.

---

## Install

Requires Python 3.10+.

```bash
git clone https://github.com/Twealhula/travel-search.git
cd travel-search
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1

pip install -e .
```

That gives you the `travel-flights` and `travel-hotels` commands. If you'd
rather not install, `pip install -r requirements.txt` and run the modules
directly (see below).

---

## Usage

```bash
# One-way, ranked, human-readable
travel-flights LHR PEK 2026-07-24 --pretty

# Round-trip in a chosen currency, specific sources
travel-flights LHR PEK 2026-07-24 --return-date 2026-08-10 \
    --currency GBP --sources kiwi,fliggy --pretty

# Hotels — ALWAYS pass "City, Country" (see the traps below)
travel-hotels "Manchester, UK" 2026-07-19 2026-07-22 --pretty

# Filter by star class, sort by guest rating
travel-hotels "Shanghai, China" 2026-09-01 2026-09-04 \
    --adults 2 --currency GBP --stars 3,4 --sort rating --pretty
```

Drop `--pretty` for machine-readable JSON (the importable functions
`travel_search.flights.search_flights` and `travel_search.hotels.search_hotels`
return the same structure as a dict).

Without installing, from the repo root:

```bash
python -m travel_search.flights LHR PEK 2026-07-24 --pretty
python -m travel_search.hotels "Manchester, UK" 2026-07-19 2026-07-22 --pretty
```

### Two hotel correctness traps (the ranker already handles them)

1. **Price basis.** stays quotes **per-night**; DIDA quotes **total-stay**.
   Both normalize to total-stay before ranking, so don't hand-compare a raw
   per-night against a raw total. Each result carries a `basis_note`.
2. **Place disambiguation.** DIDA ignores a country-code flag — the working
   lever is the location *string*. Always pass `"City, Country"`
   (e.g. `"Manchester, UK"`) or you may get the wrong Manchester.

---

## Enabling the optional DIDA hotel source

DIDA needs a [RollingGo](https://mcp.rollinggo.ai) API key. Supply it however
suits your setup (checked in `_read_rollinggo_key`, in this order):

1. **Environment variable** — `ROLLINGGO_KEY=...`
2. **`.env` file** — copy `.env.example` to `.env`, fill in `ROLLINGGO_KEY`.
   It's auto-loaded (gitignored — never commit it).
3. **Secret-file mount** — `ROLLINGGO_KEY_FILE=/path/to/keyfile` (Docker/K8s).

Then opt in per search:

```bash
travel-hotels "Shanghai, China" 2026-09-01 2026-09-04 --sources stays,dida --pretty
```

Without a key, `--sources stays,dida` returns a clear "no key configured"
note for DIDA and still ranks the keyless `stays` results.

---

## Use as a Claude Code / agent skill

This repo ships a skill at `.claude/skills/travel-search/SKILL.md`. Point your
agent harness at the cloned repo (or copy that directory into your project's
`.claude/skills/`) and the agent can drive both searches and report the ranked
results.

---

## How ranking works

- **Currency** — every source's native currency is converted to your target via
  [Frankfurter](https://frankfurter.dev) (ECB rates). The rate and its date are
  stamped on the output. Sources whose currency can't be converted are excluded
  from ranking, loudly — the tool never ranks across mismatched currencies.
- **Flights** — dedupe identical routings, then Pareto-filter on
  (price, duration, stops) so a fare is only hidden if another is at least as
  good on all three *and* no riskier. `--no-pareto` keeps everything.
- **Hotels** — normalize to total-stay, dedupe within and across sources
  (conservative lat/long + name match), rank by cheapest total (or `--sort
  rating`).

---

## Limitations & disclaimer

- **Keyless = fragile by design.** These clients ride reverse-engineered /
  undocumented endpoints. When a provider rotates its wire shape, a source can
  break; the others keep ranking. See the vendored
  `NOTICE.md` for the Google Hotels re-sync procedure.
- **Prices can be stale or indicative.** Google's per-night figure is a lead-in
  rate that may exclude taxes/fees. Treat every number as a lead to verify on
  the provider's site, not a locked quote.
- **This is not a booking tool** and mints no bookings or payments.
- **No affiliation.** This project is not affiliated with, endorsed by, or
  supported by Kiwi.com, Fliggy/Alibaba, Skiplagged, Google, or RollingGo/DIDA.
  Use it for personal and research purposes, and respect each provider's Terms
  of Service. You are responsible for your own use.

---

## License & attribution

MIT — see [`LICENSE`](LICENSE). This project vendors the MIT-licensed
[`stays`](https://github.com/him229/stays) Google Hotels client and builds on
reverse-engineering from FlyClaw (Fliggy) and design ideas from
[`trvl`](https://github.com/MikkoParkkola/trvl). Full attributions in
[`NOTICE.md`](NOTICE.md).
