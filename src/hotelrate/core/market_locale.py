"""Locale / market helpers for multi-language sites and Google region (gl)."""

from __future__ import annotations

import base64
import re
from datetime import date

# ISO 3166-1 alpha-2 region subtag (BCP 47) -> Google travel `gl` parameter
_REGION_SUBTAG_TO_GL: dict[str, str] = {
    "us": "us",
    "gb": "gb",
    "uk": "gb",
    "cn": "cn",
    "tw": "tw",
    "hk": "hk",
    "mo": "mo",
    "jp": "jp",
    "kr": "kr",
    "sg": "sg",
    "au": "au",
    "nz": "nz",
    "de": "de",
    "fr": "fr",
    "es": "es",
    "it": "it",
    "nl": "nl",
    "in": "in",
    "th": "th",
    "vn": "vn",
    "id": "id",
    "my": "my",
    "ph": "ph",
    "ca": "ca",
    "mx": "mx",
    "br": "br",
}

_AGODA_LOCALE_PREFIX_RE = re.compile(r"^[a-z]{2}-[a-z]{2}/", re.IGNORECASE)


def normalize_bcp47_locale(locale: str) -> str:
    """Normalize user input to a BCP 47 style tag (e.g. zh_CN -> zh-CN)."""
    s = (locale or "").strip().replace("_", "-")
    if not s:
        return "en-US"
    parts = [p for p in s.split("-") if p]
    if not parts:
        return "en-US"
    primary = parts[0].lower()
    if len(parts) == 1:
        return primary
    # Region/script/extensions: keep region upper, rest lower (common case: lang-REGION)
    rest = [parts[1].upper() if len(parts[1]) == 2 else parts[1].lower()]
    for p in parts[2:]:
        rest.append(p.lower())
    return "-".join([primary, *rest])


def accept_language_header(locale: str) -> str:
    norm = normalize_bcp47_locale(locale)
    primary = norm.split("-", 1)[0]
    return f"{norm},{primary};q=0.9,en;q=0.8"


def google_hl_gl(locale: str, market: str | None) -> tuple[str, str]:
    """Google Travel `hl` (UI language) and `gl` (country bias)."""
    norm = normalize_bcp47_locale(locale)
    hl = norm
    gl = (market or "").strip().lower()
    if gl == "uk":
        gl = "gb"
    if not gl and "-" in norm:
        region = norm.rsplit("-", 1)[-1].lower()
        if len(region) == 2:
            gl = _REGION_SUBTAG_TO_GL.get(region, "us")
    if not gl:
        gl = "us"
    return hl, gl


def trip_locale_query_value(locale: str) -> str:
    return normalize_bcp47_locale(locale)


# Booking.com keeps the region only for these languages (en-gb, zh-tw, pt-br, es-ar ...);
# everything else is the bare language code (id, ja, th, ms ...).
_BOOKING_REGIONAL_LANGS = frozenset({"en", "zh", "pt", "es"})


def booking_lang_param(locale: str) -> str:
    norm = normalize_bcp47_locale(locale).lower()
    primary = norm.split("-", 1)[0]
    if primary in _BOOKING_REGIONAL_LANGS:
        return norm
    return primary


def agoda_should_prepend_locale_prefix(path: str) -> bool:
    p = (path or "").strip().lstrip("/")
    return not _AGODA_LOCALE_PREFIX_RE.match(p)


def agoda_locale_path_prefix(locale: str) -> str:
    return normalize_bcp47_locale(locale).lower()


def _pb_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pb_field(tag: int, payload: bytes) -> bytes:
    return bytes([tag]) + _pb_varint(len(payload)) + payload


def _pb_date(day: date) -> bytes:
    return bytes([0x08]) + _pb_varint(day.year) + bytes([0x10]) + _pb_varint(day.month) + bytes([0x18]) + _pb_varint(day.day)


def google_travel_ts(checkin: date, checkout: date, currency: str = "") -> str:
    """Build Google Travel's ``ts`` URL parameter (stay dates + currency).

    Google Travel ignores ``checkin=``/``checkout=`` query keys and picks its own
    dates unless the page URL carries ``ts``: a URL-safe base64 protobuf that the
    site itself writes into the address bar after you choose dates.
    """
    stay = _pb_field(0x12, _pb_field(0x0A, _pb_date(checkin)) + _pb_field(0x12, _pb_date(checkout)))
    dates = _pb_field(0x12, stay + _pb_field(0x32, bytes([0x08, 0x00])))
    message = bytes([0x08, 0x00]) + _pb_field(0x1A, dates)
    code = (currency or "").strip().upper()
    if re.fullmatch(r"[A-Z]{3}", code):
        message += _pb_field(0x2A, _pb_field(0x0A, _pb_field(0x3A, code.encode("ascii"))))
    return base64.urlsafe_b64encode(message).decode("ascii").rstrip("=")
