# Vendored: `stays` (Google Hotels keyless client)

This directory is a **trimmed vendor copy** of [`him229/stays`](https://github.com/him229/stays), not a dependency.

| | |
|---|---|
| **Upstream** | https://github.com/him229/stays |
| **Version** | 0.1.1 |
| **Commit** | `92637011028f8d5eb9f1ab5298f59b0e9c01929c` (`9263701`) |
| **License** | MIT — © 2026 Himank Yadav (full text in `LICENSE`) |
| **Vendored** | 2026-07-13 |

## Why vendored, not depended-on

Upstream ships its whole FastMCP / uvicorn / typer / fastapi server tree in
*core* dependencies (~72 transitive). Depending on the package would drag all
of that into this project. Hand-rolling the request shape is
also off the table — `HotelSearchFilters.format()` is deep reverse-engineering
of Google's `batchexecute` `AtySUc` array slots. So we vendor the core and cut
the server tree. Runtime deps shrink to **`pydantic`, `curl-cffi`, `ratelimit`,
`tenacity`** (declared in the repo `pyproject.toml`).

## What was kept vs dropped

**Kept** (the search + detail parsing core):
- `models/` — `base`, `hotels` (the `AtySUc` request serializer), `result`, `detail`, `policy`
- `search/` — `client` (the `curl_cffi` batchexecute client), `hotels` (`SearchHotels` API)
- `search/parse/` — `search_parser`, `detail_parser`, `policy_parser`, `provider_parser`, `slots`

**Dropped**: `cli/` (typer), `mcp/` (FastMCP server + setup adapters),
`serialize.py`, `conftest.py`, and the upstream test suite.

## Transforms applied

1. Layout collapsed: upstream `stays/models/google_hotels/*` → `google_hotels/models/*`.
2. Import roots rewritten: `stays.models.google_hotels` → `google_hotels.models`,
   `stays.search` → `google_hotels.search`.
3. MIT attribution header prepended to every file.
4. Top-level `__init__.py` re-authored to re-export the public surface **minus**
   the optional MCP entry points (`search_hotels`, `run_mcp`, …).

## Re-sync procedure

When Google rotates the `AtySUc` RPC shape (the maintenance cost of a keyless,
reverse-engineered client), re-vendor from a fresh upstream checkout:

1. `git clone https://github.com/him229/stays` (or pull a newer pinned commit).
2. Re-run the transform: copy the file set above, apply the two import-root
   replacements (`stays.models.google_hotels` -> `google_hotels.models`,
   `stays.search` -> `google_hotels.search`), prepend the header.
3. Diff `models/hotels.py` and `search/parse/*` closely — those carry the
   slot-map that breaks when the wire shape changes.
4. Update the commit hash in this NOTICE and in every file header.
5. Re-run a live hotel search to confirm the shape still parses.
