# Vendored from stays (https://github.com/him229/stays) v0.1.1 @ 9263701,
# MIT License (c) 2026 Himank Yadav. Trimmed to the keyless Google Hotels
# batchexecute search+detail core; upstream CLI / FastMCP server tree dropped.
# Import roots rewritten stays.* -> google_hotels.*. Re-sync by re-copying from
# a pinned upstream commit when Google's AtySUc RPC shape rotates.
# Full provenance + license: scripts/vendor/google_hotels/NOTICE.md

"""Cancellation policy models.

Lives separately from `detail.py` because policies are referenced by
`RatePlan` (which is in `detail.py`) AND may later be surfaced in
`HotelResult` if we discover cancellation hints in the search response.
Keeping it standalone avoids a circular import.
"""

from __future__ import annotations

from datetime import date
from enum import Enum

from pydantic import BaseModel, Field


class CancellationPolicyKind(str, Enum):
    """Cancellation policy categories Google surfaces in the detail page."""

    FREE_CANCELLATION = "free"
    FREE_UNTIL_DATE = "free_until"
    PARTIALLY_REFUNDABLE = "partial"
    NON_REFUNDABLE = "non_refundable"
    UNKNOWN = "unknown"


class CancellationPolicy(BaseModel):
    kind: CancellationPolicyKind = CancellationPolicyKind.UNKNOWN
    free_until: date | None = Field(
        None,
        description="When kind == FREE_UNTIL_DATE, the last calendar date on which cancellation is free.",
    )
    description: str | None = Field(None, description="Raw label Google displayed, if captured.")
