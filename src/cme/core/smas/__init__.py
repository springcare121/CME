"""Sparse Multidimensional Associative Space (SMAS) - spec section 4."""

from cme.core.smas.dimensions import (
    DimensionKey,
    SmasEntry,
    dimension_key_str,
    extract_dimensions,
    is_discrete_value,
)
from cme.core.smas.posting import PostingListIndex
from cme.core.smas.query import SmasExpansion, SmasHit, SmasQuery, SmasResult
from cme.core.smas.service import SmasService

__all__ = [
    "DimensionKey",
    "SmasEntry",
    "PostingListIndex",
    "SmasQuery",
    "SmasHit",
    "SmasResult",
    "SmasExpansion",
    "SmasService",
    "extract_dimensions",
    "is_discrete_value",
    "dimension_key_str",
]
