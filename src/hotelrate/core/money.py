"""Currency-aware money parsing and per-night normalization.

Handles the formats Indonesian OTAs print, e.g. ``Rp 1.250.000``, ``Rp1.250.000,00``,
``IDR 1,250,000``, while keeping the existing USD-style behaviour (``$1,234.56``).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Literal

PriceBasis = Literal["per_night", "total_stay", "unknown"]

# Currencies quoted without minor units on OTA pages: a "." or "," followed by
# exactly three digits is a thousands separator, never a decimal point.
ZERO_DECIMAL_CURRENCIES: frozenset[str] = frozenset({"IDR", "JPY", "KRW", "VND", "CLP", "ISK"})

# Plausible nightly room price range per currency (used by text fallbacks to drop
# noise such as fees, ratings or loyalty points).
_PRICE_BOUNDS: dict[str, tuple[Decimal, Decimal]] = {
    "IDR": (Decimal(50000), Decimal(500000000)),
    "VND": (Decimal(100000), Decimal(2000000000)),
    "KRW": (Decimal(10000), Decimal(50000000)),
    "JPY": (Decimal(1000), Decimal(5000000)),
}
_DEFAULT_BOUNDS = (Decimal(20), Decimal(10000))

# Words that mark an amount as a promotion rather than a room price.
# Indonesian + English: discount, savings, cashback, points, voucher, coupon.
PROMO_PATTERN = re.compile(
    r"\b(?:hemat|diskon|potongan|discount|save|saving|savings|cashback|poin|points?|"
    r"voucher|kupon|coupon|promo\s*code|kode\s*promo|off|rewards?)\b",
    flags=re.IGNORECASE,
)

_IDR_AMOUNT = re.compile(
    r"(?:\bRp\.?|\bIDR)\s*([0-9]{1,3}(?:[.,  ][0-9]{3})+|[0-9]{4,10})(?:,[0-9]{2}\b)?",
    flags=re.IGNORECASE,
)


def price_bounds(currency: str) -> tuple[Decimal, Decimal]:
    return _PRICE_BOUNDS.get((currency or "").upper(), _DEFAULT_BOUNDS)


def is_zero_decimal(currency: str) -> bool:
    return (currency or "").upper() in ZERO_DECIMAL_CURRENCIES


def parse_money(raw: object, currency: str = "") -> Decimal | None:
    """Parse a displayed amount, using *currency* to resolve ambiguous separators."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, (int, float)):
        return Decimal(str(raw))
    text = re.sub(r"[^0-9.,]", "", str(raw).replace(" ", " ").strip())
    if not text or not any(ch.isdigit() for ch in text):
        return None

    if is_zero_decimal(currency):
        # Drop a trailing minor part (",00", ".5"), then every thousands separator.
        text = re.sub(r"[.,][0-9]{1,2}$", "", text)
        digits = re.sub(r"[^0-9]", "", text)
        return Decimal(digits) if digits else None

    return _parse_generic(text)


def _parse_generic(text: str) -> Decimal | None:
    dots, commas = text.count("."), text.count(",")
    if dots and commas:
        # The right-most separator is the decimal point.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif dots > 1:
        text = text.replace(".", "")
    elif commas > 1:
        text = text.replace(",", "")
    elif commas == 1:
        text = text.replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def extract_zero_decimal_prices(
    text: str,
    *,
    min_price: Decimal,
    max_price: Decimal,
    max_results: int,
    context_keywords: tuple[str, ...] = (),
) -> list[Decimal]:
    """Find ``Rp``/``IDR`` amounts in page text, skipping promo amounts.

    An amount is skipped when a promo word (hemat, diskon, cashback, poin,
    voucher, ...) appears just before it (since the previous amount) or right
    after it. Amounts near a price-context word (malam, total, per night, ...)
    are returned first.
    """
    found: list[Decimal] = []
    fallback: list[Decimal] = []
    seen: set[Decimal] = set()
    matches = list(_IDR_AMOUNT.finditer(text))

    for idx, match in enumerate(matches):
        prev_end = matches[idx - 1].end() if idx > 0 else 0
        before = text[max(prev_end, match.start() - 40) : match.start()]
        next_start = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        after = text[match.end() : min(next_start, match.end() + 18)]
        if PROMO_PATTERN.search(before) or PROMO_PATTERN.search(after):
            continue

        amount = parse_money(match.group(1), "IDR")
        if amount is None or amount < min_price or amount > max_price or amount in seen:
            continue
        seen.add(amount)

        window = (before + " " + text[match.end() : match.end() + 40]).lower()
        target = found if any(k in window for k in context_keywords) else fallback
        target.append(amount.quantize(Decimal("0.01")))
        if len(found) >= max_results:
            break

    return (found or fallback)[:max_results]


def nightly_price(final_price: Decimal, basis: str, nights: int) -> Decimal | None:
    """Per-room per-night price, or ``None`` when the basis is unknown for a multi-night stay."""
    nights = max(nights, 1)
    if basis == "per_night":
        return final_price
    if basis == "total_stay" or nights == 1:
        return (final_price / nights).quantize(Decimal("0.01"))
    return None


# Unambiguous currency symbols some OTAs return instead of ISO codes
# ("$" and "¥" are deliberately absent: they name several currencies).
_SYMBOL_TO_ISO: dict[str, str] = {
    "RP": "IDR",
    "RP.": "IDR",
    "RM": "MYR",
    "S$": "SGD",
    "HK$": "HKD",
    "A$": "AUD",
    "US$": "USD",
    "€": "EUR",
    "£": "GBP",
    "฿": "THB",
    "₫": "VND",
    "₩": "KRW",
    "₱": "PHP",
    "₹": "INR",
}


def normalize_currency_code(value: object) -> object:
    """Map a currency symbol (``Rp``) to its ISO 4217 code (``IDR``); leave anything else."""
    if not isinstance(value, str):
        return value
    cleaned = value.strip()
    if re.fullmatch(r"[A-Za-z]{3}", cleaned):
        return cleaned.upper()
    return _SYMBOL_TO_ISO.get(cleaned.upper(), cleaned)


_TAX_EXCLUDED = re.compile(
    r"(?:tidak|belum)\s+termasuk\s+pajak|excl(?:uding|usive of|\.)?\s+(?:all\s+)?tax|"
    r"(?:taxes|tax)(?:\s+and\s+(?:fees|charges))?\s+(?:not\s+included|excluded)|"
    r"does\s+not\s+include\s+tax|\+\s*(?:rp\s*[0-9.,]+\s*)?(?:pajak|taxes)",
    flags=re.IGNORECASE,
)
_TAX_INCLUDED = re.compile(
    r"(?:sudah\s+)?termasuk\s+pajak|incl(?:uding|udes|usive of|\.)?\s+(?:all\s+)?tax|"
    r"(?:taxes|tax)(?:\s+and\s+(?:fees|charges))?\s+included",
    flags=re.IGNORECASE,
)
_PER_NIGHT = re.compile(r"per\s+malam|/\s*malam|per\s+night|/\s*night|nightly", re.IGNORECASE)
_TOTAL_STAY = re.compile(
    r"\btotal\b|harga\s+total|untuk\s+\d+\s+malam|for\s+\d+\s+nights?", re.IGNORECASE
)


def price_semantics_from_text(text: str) -> tuple[str | None, bool | None]:
    """Read (price_basis, taxes_included) from an OTA's price caption.

    E.g. "Per malam tidak termasuk pajak dan biaya lainnya" -> ("per_night", False),
    "Termasuk pajak dan biaya lainnya" -> (None, True). ``None`` = not stated.
    """
    if not text:
        return None, None
    taxes: bool | None = None
    if _TAX_EXCLUDED.search(text):
        taxes = False
    elif _TAX_INCLUDED.search(text):
        taxes = True
    basis: str | None = None
    if _PER_NIGHT.search(text):
        basis = "per_night"
    elif _TOTAL_STAY.search(text):
        basis = "total_stay"
    return basis, taxes
