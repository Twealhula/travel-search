# Vendored from stays (https://github.com/him229/stays) v0.1.1 @ 9263701,
# MIT License (c) 2026 Himank Yadav. Trimmed to the keyless Google Hotels
# batchexecute search+detail core; upstream CLI / FastMCP server tree dropped.
# Import roots rewritten stays.* -> google_hotels.*. Re-sync by re-copying from
# a pinned upstream commit when Google's AtySUc RPC shape rotates.
# Full provenance + license: scripts/vendor/google_hotels/NOTICE.md

"""Public search API for Google Hotels."""

from google_hotels.search.client import (
    BatchExecuteError,
    Client,
    TransientBatchExecuteError,
)
from google_hotels.search.hotels import (
    EnrichedResult,
    MissingHotelIdError,
    SearchHotels,
)

__all__ = [
    "BatchExecuteError",
    "Client",
    "EnrichedResult",
    "MissingHotelIdError",
    "SearchHotels",
    "TransientBatchExecuteError",
]
