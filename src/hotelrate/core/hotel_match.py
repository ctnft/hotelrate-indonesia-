"""Check that a crawled page is really the requested hotel.

URL discovery (search engines, cached mappings) sometimes lands on another
property, e.g. "Ayodhya Villa Patran, Yogyakarta" for "Padma Resort Legian".
Prices from such a page must not be reported for the requested hotel.
"""

from __future__ import annotations

import re
import unicodedata

# Words that say what kind of property it is, not which one.
_GENERIC = frozenset(
    {
        "hotel", "hotels", "resort", "resorts", "the", "and", "by", "at", "of", "di", "dan",
        "spa", "villa", "villas", "suite", "suites", "inn", "residence", "residences",
        "apartment", "apartments", "boutique", "collection", "a", "an", "de", "la", "le",
    }
)
MATCH_THRESHOLD = 0.75


def _tokens(value: str) -> list[str]:
    text = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode("ascii").lower()
    return re.findall(r"[a-z0-9]+", text)


def distinctive_tokens(hotel_name: str) -> set[str]:
    """Name words that identify the property (generic words removed)."""
    words = set(_tokens(hotel_name))
    specific = {w for w in words if w not in _GENERIC and len(w) > 1}
    return specific or words


def hotel_name_score(hotel_name: str, page_text: str) -> float | None:
    """Share of the hotel's distinctive name words found in ``page_text`` (0..1).

    None when there is nothing to compare (empty name or empty page text).
    """
    wanted = distinctive_tokens(hotel_name)
    found = set(_tokens(page_text))
    if not wanted or not found:
        return None
    return len(wanted & found) / len(wanted)


def is_same_hotel(hotel_name: str, page_text: str) -> bool | None:
    score = hotel_name_score(hotel_name, page_text)
    if score is None:
        return None
    return score >= MATCH_THRESHOLD
