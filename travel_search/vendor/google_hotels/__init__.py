# Vendored from stays (https://github.com/him229/stays) v0.1.1 @ 9263701,
# MIT License (c) 2026 Himank Yadav. Trimmed to the keyless Google Hotels
# batchexecute search+detail core; upstream CLI / FastMCP server tree dropped.
# Import roots rewritten stays.* -> google_hotels.*. Re-sync by re-copying from
# a pinned upstream commit when Google's AtySUc RPC shape rotates.
# Full provenance + license: vendor/google_hotels/NOTICE.md
"""google_hotels — vendored keyless Google Hotels search client.

Public surface mirrors upstream ``stays`` minus the MCP/FastMCP server
re-exports (dropped in the trim). ``from google_hotels import SearchHotels,
HotelSearchFilters, Location, DateRange, Currency, SortBy`` is the entry
point travel_search.hotels builds on.
"""

from google_hotels.models import (
    Amenity,
    Brand,
    Currency,
    DateRange,
    GuestInfo,
    HotelSearchFilters,
    Location,
    MinGuestRating,
    PropertyType,
    SortBy,
)
from google_hotels.models.detail import (
    HotelDetail,
    RatePlan,
    Review,
    RoomType,
)
from google_hotels.models.policy import (
    CancellationPolicy,
    CancellationPolicyKind,
)
from google_hotels.models.result import (
    CategoryRating,
    HotelResult,
    NearbyPlace,
    RatingHistogram,
)
from google_hotels.search import (
    BatchExecuteError,
    Client,
    EnrichedResult,
    MissingHotelIdError,
    SearchHotels,
    TransientBatchExecuteError,
)

__all__ = [
    "Amenity",
    "BatchExecuteError",
    "Brand",
    "CancellationPolicy",
    "CancellationPolicyKind",
    "CategoryRating",
    "Client",
    "Currency",
    "DateRange",
    "EnrichedResult",
    "GuestInfo",
    "HotelDetail",
    "HotelResult",
    "HotelSearchFilters",
    "Location",
    "MinGuestRating",
    "MissingHotelIdError",
    "NearbyPlace",
    "PropertyType",
    "RatePlan",
    "RatingHistogram",
    "Review",
    "RoomType",
    "SearchHotels",
    "SortBy",
    "TransientBatchExecuteError",
]
