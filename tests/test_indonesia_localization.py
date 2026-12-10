"""Offline tests for Rupiah parsing, price semantics, and Indonesian locale defaults."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from hotelrate.collectors.base import BaseCollector
from hotelrate.collectors.booking.collector import BookingCollector
from hotelrate.collectors.trip.collector import TripCollector
from hotelrate.config import Settings
from hotelrate.core.market_locale import booking_lang_param
from hotelrate.core.money import nightly_price, parse_money, price_bounds
from hotelrate.schemas import LiveOffer, Platform, RawRateOffer, SearchRequest


def _settings(**overrides) -> Settings:
    base = {"demo_mode": True, "headless": True}
    base.update(overrides)
    return Settings(_env_file=None, **base)


def _request(currency: str = "IDR", nights: int = 1) -> SearchRequest:
    return SearchRequest(
        platform_hotel_id="hotel-x",
        checkin=date(2027, 1, 14),
        checkout=date(2027, 1, 14 + nights),
        currency=currency,
        locale="id-ID",
    )


# ---------- parse_money ----------


@pytest.mark.parametrize(
    ("raw", "currency", "expected"),
    [
        ("Rp 1.250.000", "IDR", Decimal(1250000)),
        ("Rp1.250.000,00", "IDR", Decimal(1250000)),
        ("IDR 1,250,000", "IDR", Decimal(1250000)),
        ("Rp 850.000", "IDR", Decimal(850000)),
        ("1250000.00", "IDR", Decimal(1250000)),
        (1250000, "IDR", Decimal(1250000)),
        ("$1,234.56", "USD", Decimal("1234.56")),
        ("1.234,56", "EUR", Decimal("1234.56")),
        ("150.00", "USD", Decimal("150.00")),
        ("", "IDR", None),
        (None, "IDR", None),
    ],
)
def test_parse_money(raw, currency, expected):
    assert parse_money(raw, currency) == expected


def test_to_decimal_handles_dot_thousands():
    collector = TripCollector(_settings())
    assert collector._to_decimal("Rp 1.500.000") == Decimal(1500000)
    assert collector._to_decimal("1.500.000,50") == Decimal("1500000.50")
    assert collector._to_decimal("1,500,000") == Decimal(1500000)
    # unchanged legacy behaviour
    assert collector._to_decimal("1,234.56") == Decimal("1234.56")
    assert collector._to_decimal("1234,56") == Decimal("1234.56")
    assert collector._to_decimal("-12.5") == Decimal("-12.5")


def test_price_bounds_scale_with_currency():
    low, high = price_bounds("IDR")
    assert low >= Decimal(10000) and high >= Decimal(100000000)
    assert price_bounds("USD") == (Decimal(20), Decimal(10000))


# ---------- Rupiah text fallback ----------

PAGE_TEXT = """
Deluxe King Room  Hemat Rp 300.000  Rp 2.100.000  Rp 1.650.000 / malam
Termasuk pajak dan biaya. Dapatkan cashback Rp 75.000 dan 1.650 poin.
Pakai voucher Rp 100.000 untuk pemesanan pertama.
Grand Deluxe  Rp 1.980.000 per malam
"""


def test_extract_rupiah_prices_skips_promo_amounts():
    collector = TripCollector(_settings())
    low, high = price_bounds("IDR")
    prices = collector._extract_prices_from_text(
        text=PAGE_TEXT, currency="IDR", min_price=low, max_price=high, max_results=8
    )
    assert Decimal("1650000.00") in prices
    assert Decimal("1980000.00") in prices
    # promo amounts must not show up as room prices
    for promo in ("300000.00", "75000.00", "100000.00"):
        assert Decimal(promo) not in prices


def test_text_fallback_from_text_uses_idr_bounds():
    collector = TripCollector(_settings())
    offers = collector.parse_text_price_fallback_from_text(
        body_text=PAGE_TEXT, request=_request(), max_offers=5
    )
    assert offers, "IDR prices above the old USD max (10000) must be accepted"
    assert min(o.final_price for o in offers) == Decimal("1650000.00")
    assert all(o.currency == "IDR" for o in offers)
    assert all(o.price_basis == "unknown" and o.taxes_included is None for o in offers)


def test_usd_text_fallback_unchanged():
    collector = TripCollector(_settings())
    low, high = price_bounds("USD")
    prices = collector._extract_prices_from_text(
        text="$150 per night", currency="USD", min_price=low, max_price=high, max_results=3
    )
    assert prices == [Decimal("150.00")]


# ---------- price semantics ----------


def test_nightly_price():
    assert nightly_price(Decimal(3000000), "total_stay", 2) == Decimal("1500000.00")
    assert nightly_price(Decimal(1500000), "per_night", 2) == Decimal(1500000)
    assert nightly_price(Decimal(1500000), "unknown", 1) == Decimal("1500000.00")
    assert nightly_price(Decimal(3000000), "unknown", 2) is None


def test_trip_room_list_marks_total_with_tax():
    collector = TripCollector(_settings())
    payloads = [
        {
            "url": "https://id.trip.com/restapi/soa2/x/getHotelRoomListOversea",
            "data": {
                "data": {
                    "physicRoomMap": {"1": {"name": "Deluxe"}},
                    "saleRoomMap": {
                        "a": {
                            "physicalRoomId": 1,
                            "totalPriceInfo": {"total": {"content": "Rp 3.300.000"}},
                            "priceInfo": {"price": 1500000, "currency": "IDR"},
                        },
                        "b": {
                            "physicalRoomId": 1,
                            "priceInfo": {"displayPrice": "Rp 1.400.000", "currency": "IDR"},
                        },
                    },
                }
            },
        }
    ]
    offers = collector._parse_room_list_oversea_payloads(request=_request(nights=2), payloads=payloads)
    by_price = {o.final_price: o for o in offers}
    total = by_price[Decimal("3300000.00")]
    assert (total.price_basis, total.taxes_included) == ("total_stay", True)
    nightly = by_price[Decimal("1400000.00")]
    assert (nightly.price_basis, nightly.taxes_included) == ("per_night", None)


def test_annotate_price_semantics_keeps_explicit_values():
    offer = RawRateOffer(
        platform=Platform.BOOKING,
        platform_hotel_id="x",
        room_name="Deluxe",
        currency="IDR",
        final_price=Decimal(1500000),
        checkin=date(2027, 1, 14),
        checkout=date(2027, 1, 15),
        adults=2,
        children=0,
        raw_payload={"mode": "booking_env"},
    )
    explicit = offer.model_copy(update={"price_basis": "per_night", "taxes_included": False})
    out = BaseCollector.annotate_price_semantics(
        [offer, explicit], {"booking_env": ("total_stay", True)}
    )
    assert (out[0].price_basis, out[0].taxes_included) == ("total_stay", True)
    assert (out[1].price_basis, out[1].taxes_included) == ("per_night", False)


def test_live_offer_has_new_fields_with_defaults():
    offer = LiveOffer(
        room_name="Deluxe", final_price=Decimal(1), base_price=Decimal(1),
        tax_fee=Decimal(0), currency="IDR",
    )
    assert offer.taxes_included is None
    assert offer.price_basis == "unknown"
    assert offer.price_per_night is None


# ---------- locale / settings ----------


@pytest.mark.parametrize(
    ("locale", "expected"),
    [("id-ID", "id"), ("en-US", "en-us"), ("en-GB", "en-gb"), ("zh-CN", "zh-cn"), ("ja-JP", "ja")],
)
def test_booking_lang_param(locale, expected):
    assert booking_lang_param(locale) == expected


def test_booking_url_uses_idr_and_indonesian():
    collector = BookingCollector(_settings())
    url = collector._build_search_url(
        _request().model_copy(update={"platform_hotel_id": "id/kempinski-jakarta"})
    )
    assert "selected_currency=IDR" in url
    assert "lang=id&" in url or url.endswith("lang=id")


def test_settings_defaults_and_overrides():
    s = _settings()
    assert s.default_currency == "USD"
    assert s.default_timezone == ""
    assert s.debug_screenshots == "on_empty"
    s2 = _settings(default_currency="IDR", default_timezone="Asia/Jakarta", default_locale="id-ID")
    assert (s2.default_currency, s2.default_timezone, s2.default_locale) == (
        "IDR",
        "Asia/Jakarta",
        "id-ID",
    )
    with pytest.raises(ValueError):
        _settings(debug_screenshots="sometimes")


async def test_open_context_passes_timezone(monkeypatch):
    captured: dict = {}

    class FakeContext:
        async def add_init_script(self, _script):
            return None

    class FakeChromium:
        async def launch_persistent_context(self, **kwargs):
            captured.update(kwargs)
            return FakeContext()

    class FakePW:
        chromium = FakeChromium()

    collector = TripCollector(
        _settings(default_timezone="Asia/Jakarta", playwright_user_data_dir="/tmp/profile")
    )
    await collector.open_playwright_context(FakePW(), _request())
    assert captured["timezone_id"] == "Asia/Jakarta"
    assert captured["locale"] == "id-ID"
    assert captured["channel"] == "msedge"
    assert "user_agent" not in captured


# ---------- currency symbols & price captions ----------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Rp", "IDR"), ("rp", "IDR"), ("idr", "IDR"), ("RM", "MYR"), ("€", "EUR"), ("$", "$")],
)
def test_normalize_currency_code(raw, expected):
    from hotelrate.core.money import normalize_currency_code

    assert normalize_currency_code(raw) == expected


def test_raw_offer_accepts_rp_symbol():
    offer = RawRateOffer(
        platform=Platform.AGODA,
        platform_hotel_id="x",
        room_name="Deluxe",
        currency="Rp",
        final_price=Decimal(2475000),
        checkin=date(2027, 1, 14),
        checkout=date(2027, 1, 15),
        adults=2,
        children=0,
    )
    assert offer.currency == "IDR"


@pytest.mark.parametrize(
    ("caption", "expected"),
    [
        ("Per malam tidak termasuk pajak dan biaya lainnya", ("per_night", False)),
        ("Termasuk pajak dan biaya lainnya", (None, True)),
        ("Belum termasuk pajak", (None, False)),
        ("Per night including taxes and fees", ("per_night", True)),
        ("Total for 2 nights, taxes and fees included", ("total_stay", True)),
        ("+ Rp 520.000 pajak dan biaya", (None, False)),
        ("", (None, None)),
    ],
)
def test_price_semantics_from_text(caption, expected):
    from hotelrate.core.money import price_semantics_from_text

    assert price_semantics_from_text(caption) == expected


def test_agoda_room_grid_reads_amount_number_and_caption():
    from hotelrate.collectors.agoda.collector import AgodaCollector

    collector = AgodaCollector(_settings())
    payloads = [
        {
            "url": "https://www.agoda.com/api/v1/property/room-grid",
            "data": {
                "rooms": [
                    {
                        "name": "Deluxe King",
                        "offers": [
                            {
                                "price": {
                                    "original": {"amount": "9.900.000", "currency": "Rp"},
                                    "final": {
                                        "amount": "2.475.000",
                                        "currency": "Rp",
                                        "amountNumber": 2475000.0,
                                    },
                                    "priceInfo": ["Per malam tidak termasuk pajak dan biaya lainnya"],
                                }
                            }
                        ],
                    }
                ]
            },
        }
    ]
    offers = collector._parse_room_grid_payloads(request=_request(), payloads=payloads)
    assert len(offers) == 1
    offer = offers[0]
    assert offer.final_price == Decimal("2475000.00")
    assert offer.currency == "IDR"
    assert (offer.price_basis, offer.taxes_included) == ("per_night", False)
