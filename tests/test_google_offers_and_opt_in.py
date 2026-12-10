"""Offline tests: Google Hotels per-site offers, private mode, Traveloka / tiket.com."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from hotelrate.collectors import (
    GoogleHotelsCollector,
    TiketCollector,
    TravelokaCollector,
    TripCollector,
)
from hotelrate.collectors.base import BlockedByChallengeError
from hotelrate.collectors.google_hotels.collector import supplier_id
from hotelrate.config import Settings
from hotelrate.core.browser import uses_saved_profile, warmup_launch_args
from hotelrate.core.market_locale import google_travel_ts
from hotelrate.core.money import price_semantics_from_text
from hotelrate.schemas import Platform, SearchRequest
from hotelrate.services.live_quote_service import LiveQuoteService
from hotelrate.services.url_discovery import UrlDiscoveryService

FIXTURES = Path(__file__).parent / "fixtures"


def _settings(**overrides) -> Settings:
    base = {"demo_mode": True, "headless": True}
    base.update(overrides)
    return Settings(_env_file=None, **base)


def _request(**overrides) -> SearchRequest:
    data = {
        "platform_hotel_id": "Hotel Indonesia Kempinski Jakarta",
        "checkin": date(2027, 1, 14),
        "checkout": date(2027, 1, 15),
        "adults": 2,
        "currency": "IDR",
        "locale": "id-ID",
    }
    data.update(overrides)
    return SearchRequest(**data)


# ---------- Google Travel ts (stay dates) ----------


def test_google_ts_matches_values_google_writes_itself():
    # Both strings were copied from the Edge address bar after Google applied the dates.
    assert google_travel_ts(date(2027, 1, 14), date(2027, 1, 15), "IDR") == (
        "CAAaGhIYEhIKBwjrDxABGA4SBwjrDxABGA8yAggAKgcKBToDSURS"
    )
    assert google_travel_ts(date(2027, 2, 21), date(2027, 2, 22), "IDR") == (
        "CAAaGhIYEhIKBwjrDxACGBUSBwjrDxACGBYyAggAKgcKBToDSURS"
    )


def test_google_ts_without_currency_is_shorter():
    with_currency = google_travel_ts(date(2027, 1, 14), date(2027, 1, 15), "IDR")
    without = google_travel_ts(date(2027, 1, 14), date(2027, 1, 15), "")
    assert with_currency.startswith(without[:20])
    assert len(without) < len(with_currency)


def test_google_search_url_carries_ts_and_currency():
    url = GoogleHotelsCollector(_settings())._build_search_url(_request())
    assert "ts=CAAaGhIYEhIKBwjrDxABGA4SBwjrDxABGA8yAggAKgcKBToDSURS" in url
    assert "curr=IDR" in url


def test_discovery_google_url_carries_ts():
    service = UrlDiscoveryService(_settings())
    urls = service._generated_platform_urls(
        platform=Platform.GOOGLE_HOTELS,
        hotel_name="Hotel Indonesia Kempinski Jakarta",
        city="Jakarta",
        checkin="2027-01-14",
        checkout="2027-01-15",
        adults=2,
        children=0,
        currency="IDR",
        known_url=None,
        locale="id-ID",
        market="ID",
    )
    assert "ts=CAAaGhIYEhIKBwjrDxABGA4SBwjrDxABGA8yAggAKgcKBToDSURS" in urls[0]


# ---------- Google offer rows -> one offer per booking site ----------


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Booking.com", "booking"),
        ("tiket.com", "tiket"),
        ("Traveloka", "traveloka"),
        ("Hotels.com", "hotels_com"),
        ("Trip.com", "trip"),
        ("Expedia.co.id", "expedia"),
        ("Bluepillow.id", "bluepillow_id"),
    ],
)
def test_supplier_id(label, expected):
    assert supplier_id(label) == expected


def test_offers_from_rows_one_per_site_cheapest_first():
    rows = json.loads((FIXTURES / "google_offer_rows_kempinski.json").read_text(encoding="utf-8"))
    offers = GoogleHotelsCollector(_settings()).offers_from_rows(rows, _request())
    by_id = {o.raw_payload["supplier_id"]: o for o in offers}

    # Booking.com appears twice (sponsored + list): kept once.
    assert sorted(by_id) == ["agoda", "booking", "hotels_com", "klook", "official", "tiket", "trip"]
    assert [o.final_price for o in offers] == sorted(o.final_price for o in offers)
    assert offers[0].room_name == "Hotels.com"
    assert offers[0].final_price == Decimal(2623488)
    assert by_id["tiket"].final_price == Decimal(3012500)
    assert by_id["tiket"].source_url.endswith("pc=tiket")
    # "Rp 1.000" is below the IDR price floor.
    assert all(o.final_price >= Decimal(50000) for o in offers)
    # Google "Total per malam" = per night, taxes and fees included.
    assert all(o.price_basis == "per_night" and o.taxes_included is True for o in offers)
    assert all(o.raw_payload["mode"] == "google_offer_row" for o in offers)


@pytest.mark.parametrize(
    ("caption", "expected"),
    [
        ("Total per malam", ("per_night", True)),
        ("Harga per malam termasuk pajak + biaya", ("per_night", True)),
        ("Total menginap termasuk pajak + biaya", ("total_stay", True)),
        ("Harga per malam (tidak termasuk pajak)", ("per_night", False)),
        ("Nightly total", ("per_night", True)),
        ("", ("unknown", None)),
    ],
)
def test_google_price_semantics(caption, expected):
    assert GoogleHotelsCollector.google_price_semantics(caption) == expected


def test_best_card_index_picks_matching_hotel():
    titles = ["Ibis Budget Jakarta Menteng", "Hotel ibis Styles", "Hotel Indonesia Kempinski Jakarta", "Choska Residence"]
    assert GoogleHotelsCollector._best_card_index(titles, "Hotel Indonesia Kempinski Jakarta") == 2
    assert GoogleHotelsCollector._best_card_index(titles, "Mulia Senayan") is None


def test_live_quote_keeps_more_google_rows():
    assert LiveQuoteService.OFFER_ROW_LIMITS[Platform.GOOGLE_HOTELS] >= 20


# ---------- private mode ----------


@pytest.mark.parametrize(
    ("private", "persistent", "platform", "expected"),
    [
        (False, "", "agoda", True),
        (True, "traveloka,tiket", "agoda", False),
        (True, "traveloka, tiket", "tiket", True),
        (True, "", "traveloka", False),
    ],
)
def test_uses_saved_profile(private, persistent, platform, expected):
    assert uses_saved_profile(private_mode=private, persistent=persistent, platform=platform) is expected


def test_private_mode_ignores_profile_dir(tmp_path):
    settings = _settings(
        browser_private_mode=True,
        browser_persistent_platforms="traveloka,tiket",
        playwright_user_data_dir_trip=str(tmp_path / "trip"),
        playwright_user_data_dir_tiket=str(tmp_path / "tiket"),
    )
    assert TripCollector(settings)._resolve_user_data_dir() == ""
    assert TiketCollector(settings)._resolve_user_data_dir() == str(tmp_path / "tiket")


def test_private_mode_off_by_default_keeps_profiles(tmp_path):
    settings = _settings(playwright_user_data_dir_trip=str(tmp_path / "trip"))
    assert settings.browser_private_mode is False
    assert TripCollector(settings)._resolve_user_data_dir() == str(tmp_path / "trip")


class _FakeContext:
    def __init__(self, log):
        self.log = log

    async def add_init_script(self, script):
        self.log.append(script)


async def _launch_kwargs(collector_cls, tmp_path):
    captured: dict = {}
    init_scripts: list[str] = []

    class FakeChromium:
        async def launch_persistent_context(self, **kwargs):
            captured.update(kwargs)
            return _FakeContext(init_scripts)

    class FakePW:
        chromium = FakeChromium()

    settings = _settings(playwright_user_data_dir=str(tmp_path / "profile"))
    await collector_cls(settings).open_playwright_context(FakePW(), _request())
    return captured, init_scripts


async def test_new_collectors_launch_browser_as_installed(tmp_path):
    captured, scripts = await _launch_kwargs(TiketCollector, tmp_path)
    assert "args" not in captured
    assert scripts == []
    assert captured["channel"] == "msedge"


async def test_existing_collectors_keep_legacy_launch(tmp_path):
    captured, scripts = await _launch_kwargs(TripCollector, tmp_path)
    assert "--disable-blink-features=AutomationControlled" in captured["args"]
    assert len(scripts) == 1


def test_warmup_launch_args_match_collectors():
    assert warmup_launch_args("tiket") == []
    assert warmup_launch_args("traveloka") == []
    assert warmup_launch_args("agoda") == ["--disable-blink-features=AutomationControlled"]


# ---------- Traveloka / tiket.com ----------


def test_tiket_url_from_search_result_link():
    request = _request(
        platform_url=(
            "https://www.tiket.com/hotel/indonesia/hotel-indonesia-kempinski-jakarta-108001534490372415"
            "?checkin=2022-11-29&utm_page=productDetailPage"
        )
    )
    assert TiketCollector(_settings()).build_url(request) == (
        "https://www.tiket.com/id-id/hotel/indonesia/hotel-indonesia-kempinski-jakarta-108001534490372415"
        "?checkin=2027-01-14&checkout=2027-01-15&room=1&adult=2"
    )


def test_traveloka_url_sets_spec_with_dates():
    request = _request(
        platform_url="https://www.traveloka.com/en-id/hotel/indonesia/hotel-indonesia-kempinski-jakarta-2000000113168"
    )
    url = TravelokaCollector(_settings()).build_url(request)
    assert url.startswith("https://www.traveloka.com/id-id/hotel/indonesia/hotel-indonesia-kempinski-jakarta-2000000113168?spec=")
    assert "14-01-2027.15-01-2027.1.1.HOTEL.2000000113168" in url
    assert url.endswith(".2")


def test_opt_in_collectors_need_a_hotel_page():
    request = _request(platform_url="https://www.tiket.com/id-id/hotel")
    assert TiketCollector(_settings()).build_url(request) == ""


@pytest.mark.parametrize(
    ("platform", "url", "expected"),
    [
        (Platform.TIKET, "https://www.tiket.com/id-id/hotel/indonesia/hotel-indonesia-kempinski-jakarta-108001534490372415", True),
        (Platform.TIKET, "https://www.tiket.com/en-us/hotel/indonesia/region/jakarta-108001534490276204", False),
        (Platform.TIKET, "https://www.tiket.com/id-id/hotel", False),
        (Platform.TRAVELOKA, "https://www.traveloka.com/en-id/hotel/indonesia/hotel-indonesia-kempinski-jakarta-2000000113168", True),
        (Platform.TRAVELOKA, "https://www.traveloka.com/en-id/hotel/indonesia/region/jakarta-102813", False),
    ],
)
def test_opt_in_detail_urls(platform, url, expected):
    assert UrlDiscoveryService(_settings()).is_detail_url(platform, url) is expected


def test_opt_in_platforms_not_crawled_by_default():
    service = LiveQuoteService(_settings())
    defaults = service.default_platforms()
    assert Platform.TRAVELOKA not in defaults and Platform.TIKET not in defaults
    assert {Platform.TRIP, Platform.BOOKING, Platform.AGODA, Platform.GOOGLE_HOTELS} <= set(defaults)
    assert Platform.TIKET in service.collectors


def test_opt_in_hotel_id_from_url():
    service = LiveQuoteService(_settings())
    hotel_id = service._platform_hotel_id(
        platform=Platform.TIKET,
        url="https://www.tiket.com/id-id/hotel/indonesia/hotel-indonesia-kempinski-jakarta-108001534490372415?checkin=x",
        hotel_name="Kempinski",
    )
    assert hotel_id == "108001534490372415"


def test_tiket_page_text_fallback_skips_promos_and_reads_caption():
    text = (FIXTURES / "tiket_hotel_page.txt").read_text(encoding="utf-8")
    collector = TiketCollector(_settings())
    offers = collector.parse_text_price_fallback_from_text(body_text=text, request=_request())
    prices = sorted(o.final_price for o in offers)
    assert prices == [Decimal(2475000), Decimal(2875000)]
    assert price_semantics_from_text(text) == ("per_night", False)


async def test_text_fallback_annotated_from_page_caption():
    text = (FIXTURES / "tiket_hotel_page.txt").read_text(encoding="utf-8")

    class FakePage:
        async def inner_text(self, _selector):
            return text

    collector = TiketCollector(_settings())
    offers = collector.parse_text_price_fallback_from_text(body_text=text, request=_request())
    annotated = await collector._annotate_from_page_text(FakePage(), offers)
    assert all(o.price_basis == "per_night" and o.taxes_included is False for o in annotated)


async def test_cloudflare_check_page_raises_blocked(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    class FakePage:
        url = "https://www.tiket.com/id-id/hotel/indonesia/x-108001534490372415"

        async def title(self):
            return "Tunggu sebentar..."

        async def inner_text(self, _selector, timeout=None):
            return "Robot atau manusia?\nCentang kotak di bawah ini untuk memverifikasi bahwa kamu manusia."

        async def evaluate(self, _script):
            return None

        async def wait_for_timeout(self, _ms):
            return None

        async def screenshot(self, **_kwargs):
            return None

    collector = TiketCollector(_settings())
    with pytest.raises(BlockedByChallengeError, match="platform_login_warmup.py --platform tiket"):
        await collector.finish_page(FakePage(), [])


async def test_private_context_sends_only_cors_safe_headers():
    """Extra headers apply to every request; non-safelisted ones break CDN assets (CORS)."""
    captured: dict = {}

    class FakeBrowser:
        async def new_context(self, **kwargs):
            captured.update(kwargs)
            return _FakeContext([])

    class FakeChromium:
        async def launch(self, **_kwargs):
            return FakeBrowser()

    class FakePW:
        chromium = FakeChromium()

    settings = _settings(browser_private_mode=True, browser_persistent_platforms="")
    browser, _context = await TripCollector(settings).open_playwright_context(FakePW(), _request())
    assert browser is not None
    assert set(captured["extra_http_headers"]) == {"Accept-Language"}
