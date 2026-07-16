# Vendored from stays (https://github.com/him229/stays) v0.1.1 @ 9263701,
# MIT License (c) 2026 Himank Yadav. Trimmed to the keyless Google Hotels
# batchexecute search+detail core; upstream CLI / FastMCP server tree dropped.
# Import roots rewritten stays.* -> google_hotels.*. Re-sync by re-copying from
# a pinned upstream commit when Google's AtySUc RPC shape rotates.
# Full provenance + license: scripts/vendor/google_hotels/NOTICE.md

"""Models for interacting with the Google Hotels (Travel) API.

The filter classes here produce the request payload Google's
``batchexecute`` endpoint expects (pydantic models rendered as nested
lists).
"""

from google_hotels.models.base import (
    Amenity,
    Brand,
    Currency,
    DateRange,
    GuestInfo,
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
from google_hotels.models.hotels import HotelSearchFilters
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

__all__ = [
    "Amenity",
    "Brand",
    "CancellationPolicy",
    "CancellationPolicyKind",
    "CategoryRating",
    "Currency",
    "DateRange",
    "GuestInfo",
    "HotelDetail",
    "HotelResult",
    "HotelSearchFilters",
    "Location",
    "MinGuestRating",
    "NearbyPlace",
    "PropertyType",
    "RatePlan",
    "RatingHistogram",
    "Review",
    "RoomType",
    "SortBy",
]
