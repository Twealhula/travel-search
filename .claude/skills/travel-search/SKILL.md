---
name: travel-search
description: Price flights or hotels across multiple live sources from the command line. Use when the user wants to price flights or hotels, compare fares/rooms across sources, or says "price flights", "find a flight", "search hotels", "cheapest room", "how much to fly/stay", or names a route/city + dates. Wraps the travel-flights and travel-hotels CLIs.
---

# travel-search — flights & hotels from the command line

Two keyless-primary, multi-source price searches. Run the CLI and report the
ranked results. They are **query tools, not booking tools** — the output is a
ranked shortlist with booking deep-links, never a purchase. Always tell the
user to confirm on the provider's own site before booking.

Both sources per search are **keyless-fragile by design** — if one returns
nothing the other still ranks; say which source degraded rather than failing
the whole search.

**Setup:** from the repo root, `pip install -e .` (or `pip install -r
requirements.txt` and use the `python -m` form). Requires Python 3.10+.

## Flights — `travel-flights`

Sources: **Kiwi** (primary — virtual-interlining / self-transfer combos) +
**Fliggy** (China-carrier directs, all-in CNY). Optional Skiplagged cross-check.

```bash
travel-flights LHR PEK 2026-07-24 --pretty
# not installed:  python -m travel_search.flights LHR PEK 2026-07-24 --pretty
```

Positional: `origin` `destination` `date` (IATA codes, `YYYY-MM-DD`). Key flags:
`--return-date YYYY-MM-DD` · `--adults N` · `--currency GBP` · `--cabin
economy|premium|business|first` · `--sources kiwi,fliggy[,skiplagged]` ·
`--no-pareto` (keep dominated results) · `--limit N` · `--pretty` (human output;
omit for JSON).

Result tagging: `fare_type` = `single_ticket` vs `self_transfer` (self-transfer
carries a **missed-connection risk note** — surface it, it's the reason a combo
is cheaper). Fliggy is single-adult economy only; it excludes itself for
`--adults >1` or a non-economy cabin rather than rank a wrong-scope price.

## Hotels — `travel-hotels`

Sources: **stays** (Google Hotels, keyless, **primary + default**, per-night,
asked currency) + **DIDA** (optional; hosted MCP, USD total-stay, needs a key).

```bash
travel-hotels "Manchester, UK" 2026-07-19 2026-07-22 --pretty --sort price
```

Positional: `location` `check_in` `check_out`. Key flags:
`--adults N` · `--currency GBP` · `--sources stays[,dida]` · `--sort
price|rating` · `--stars 3,4` · `--max-per-night N` · `--limit N` · `--pretty`.

**Two correctness traps — the ranker handles them; know them when reading output:**
1. **Price basis** — stays quotes **per-night**, DIDA quotes **total-stay**.
   Both normalize to **total-stay** before ranking; each record carries a
   `basis_note`. Don't hand-compare a raw per-night against a raw total.
2. **Currency** — DIDA settles **USD**; stays returns the asked currency.
   FX→display via Frankfurter (rate + date stamped).

**Place disambiguation:** always pass `"<City>, <Country>"` (e.g.
`"Manchester, UK"`) — a bare city name can resolve to the wrong country.

**Enabling DIDA:** set `ROLLINGGO_KEY` (env, a `.env` file, or `ROLLINGGO_KEY_FILE`
for a secret mount), then pass `--sources stays,dida`. Without a key, DIDA
reports "no key configured" and stays still ranks.

## Notes

- These are ad-hoc lookups. Prices can be stale/indicative — a lead to verify,
  not a locked quote.
- The Fliggy credential is the `flyai-cli` public default, baked in — no setup
  needed. Override via `FLIGGY_API_KEY` / `FLIGGY_SIGN_SECRET` if you have your
  own.
