# Vendored from stays (https://github.com/him229/stays) v0.1.1 @ 9263701,
# MIT License (c) 2026 Himank Yadav. Trimmed to the keyless Google Hotels
# batchexecute search+detail core; upstream CLI / FastMCP server tree dropped.
# Import roots rewritten stays.* -> google_hotels.*. Re-sync by re-copying from
# a pinned upstream commit when Google's AtySUc RPC shape rotates.
# Full provenance + license: scripts/vendor/google_hotels/NOTICE.md

"""Public parse surface."""

from google_hotels.search.parse.detail_parser import parse_detail_response
from google_hotels.search.parse.search_parser import (
    extract_kgmid_from_protobuf,
    parse_search_response,
)

__all__ = [
    "parse_search_response",
    "parse_detail_response",
    "extract_kgmid_from_protobuf",
]
