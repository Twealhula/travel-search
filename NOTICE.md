# NOTICE — third-party attributions

`travel-search` is MIT-licensed (see `LICENSE`). It stands on the following
prior work.

## Vendored: `stays` (Google Hotels keyless client) — MIT

`travel_search/vendor/google_hotels/` is a **trimmed vendor copy** of
[him229/stays](https://github.com/him229/stays) (v0.1.1, commit `9263701`),
MIT © 2026 Himank Yadav. The full license text and a per-file account of what
was kept, dropped, and transformed live alongside the code in
`travel_search/vendor/google_hotels/LICENSE` and
`travel_search/vendor/google_hotels/NOTICE.md`. That is where the deep
reverse-engineering of Google's `batchexecute` `AtySUc` request shape comes
from.

## Fliggy request signing — adapted from FlyClaw

The Fliggy MCP client's HMAC-SHA256 / AES-256-GCM request-signing scheme
(`travel_search/flights.py`) reimplements the public wire protocol of the
[`@fly-ai/flyai-cli`](https://www.npmjs.com/package/@fly-ai/flyai-cli) npm
package (v1.0.6), following the reverse-engineering published in **FlyClaw**.
The Fliggy credential bundled in this repo is that package's **public default
credential**, not a private secret; override it with the `FLIGGY_API_KEY` /
`FLIGGY_SIGN_SECRET` environment variables.

## Ranking design — trvl

The multi-source merge/rank design — never rank across mismatched currencies,
per-source caps before merge, dedupe-then-Pareto on (price, duration, stops) —
was informed by [MikkoParkkola/trvl](https://github.com/MikkoParkkola/trvl)
(PolyForm Noncommercial). **No code was copied**; the implementation here is
clean-room.

## Live services

This tool queries publicly reachable endpoints operated by Kiwi.com, Fliggy
(Alibaba), Skiplagged, Google (Google Hotels), and RollingGo/DIDA. It is not
affiliated with, endorsed by, or supported by any of them. See the disclaimer
in `README.md`.
