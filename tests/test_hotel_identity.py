"""Wrong-hotel protection and per-attempt timeout."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import pytest

from hotelrate.collectors.agoda.collector import AgodaCollector
from hotelrate.collectors.base import HotelMismatchError
from hotelrate.config import Settings
from hotelrate.core.hotel_match import distinctive_tokens, hotel_name_score, is_same_hotel
from hotelrate.schemas import LiveQuoteRequest, Platform, RawRateOffer, SearchRequest
from hotelrate.services.live_quote_service import LiveQuoteService
from hotelrate.services.url_mapping_cache import UrlMappingCache, UrlMappingRecord


def _settings(tmp_path, **overrides) -> Settings:
    base = {
        "demo_mode": False,
        "headless": True,
        "url_mapping_cache_path": str(tmp_path / "cache.json"),
        "firecrawl_enabled": False,
        "debug_screenshots": "never",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


@pytest.mark.parametrize(
    ("wanted", "page", "expected"),
    [
        ("Padma Resort Legian", "Ayodhya Villa Patran, Yogyakarta - Harga Terbaru", False),
        ("Padma Resort Legian", "Padma Resort Legian (Bali) - Agoda", True),
        ("Padma Resort Legian", "Padma Resort Ubud, Bali", False),
        ("Hotel Indonesia Kempinski Jakarta", "Hotel Indonesia Kempinski Jakarta, Jakarta | Trip.com", True),
        ("Ibis Jakarta Senayan", "ibis Jakarta Arcadia", False),
        ("Hôtel Mulia Senayan", "Hotel Mulia Senayan, Jakarta", True),
        ("Padma Resort Legian", "", None),
    ],
)
def test_is_same_hotel(wanted, page, expected):
    assert is_same_hotel(wanted, page) is expected


def test_generic_words_do_not_count():
    assert distinctive_tokens("The Hotel Resort & Spa Padma") == {"padma"}
    assert hotel_name_score("Padma Resort", "Resort Hotel Spa") == 0.0


class _FakePage:
    def __init__(self, identity: str):
        self.identity = identity

    async def evaluate(self, _script):
        return self.identity


def _offer() -> RawRateOffer:
    return RawRateOffer(
        platform=Platform.AGODA,
        platform_hotel_id="x",
        room_name="Deluxe",
        currency="IDR",
        base_price=Decimal(1000000),
        tax_fee=Decimal(0),
        final_price=Decimal(1000000),
        checkin=date(2026, 12, 20),
        checkout=date(2026, 12, 21),
        adults=2,
        children=0,
        raw_payload={},
    )


def _search(hotel_name: str | None) -> SearchRequest:
    return SearchRequest(
        platform_hotel_id="x",
        checkin=date(2026, 12, 20),
        checkout=date(2026, 12, 21),
        currency="IDR",
        hotel_name=hotel_name,
    )


async def test_finish_page_rejects_other_hotel(tmp_path):
    collector = AgodaCollector(_settings(tmp_path))
    with pytest.raises(HotelMismatchError, match="Padma Resort Legian"):
        await collector.finish_page(_FakePage("Ayodhya Villa Patran | Agoda"), [_offer()], _search("Padma Resort Legian"))


async def test_finish_page_accepts_same_hotel_or_no_name(tmp_path):
    collector = AgodaCollector(_settings(tmp_path))
    await collector.finish_page(_FakePage("Padma Resort Legian, Bali"), [_offer()], _search("Padma Resort Legian"))
    await collector.finish_page(_FakePage("Anything"), [_offer()], _search(None))


def _request() -> LiveQuoteRequest:
    return LiveQuoteRequest(
        hotel_name="Padma Resort Legian",
        city="Bali",
        checkin=date(2026, 12, 20),
        checkout=date(2026, 12, 21),
        adults=2,
        currency="IDR",
        platforms=[Platform.AGODA],
        known_urls={"agoda": "https://www.agoda.com/ayodhya-villa-patran/hotel/yogyakarta-id.html"},
        probe_days_ahead=0,
    )


async def test_wrong_hotel_attempt_is_dropped_and_cache_forgotten(tmp_path, monkeypatch):
    service = LiveQuoteService(_settings(tmp_path))
    bad = "https://www.agoda.com/ayodhya-villa-patran/hotel/yogyakarta-id.html"

    async def fake_discover(**_kwargs):
        return [bad]

    async def fake_fetch(_search):
        raise HotelMismatchError("agoda: page is not 'Padma Resort Legian'")

    monkeypatch.setattr(service.discovery, "discover", fake_discover)
    monkeypatch.setattr(service.collectors[Platform.AGODA], "fetch_rates", fake_fetch)
    service.mapping_cache.set(
        UrlMappingRecord(
            platform=Platform.AGODA,
            hotel_name="Padma Resort Legian",
            city="Bali",
            url=bad,
            structured_offer_count=9,
            offer_count=9,
            diagnosis="",
        )
    )

    response = await service.quote(_request())
    result = response.results[0]
    assert result.offers == []
    assert any("wrong hotel" in a.diagnosis for a in result.attempts)
    assert UrlMappingCache(str(tmp_path / "cache.json")).get(
        platform=Platform.AGODA, hotel_name="Padma Resort Legian", city="Bali"
    ) is None


async def test_hung_attempt_times_out(tmp_path, monkeypatch):
    service = LiveQuoteService(_settings(tmp_path, platform_attempt_timeout_seconds=30))
    monkeypatch.setattr(service.settings, "platform_attempt_timeout_seconds", 0.05)

    async def fake_discover(**_kwargs):
        return ["https://www.agoda.com/padma-resort-legian/hotel/bali-id.html"]

    async def hang(_search):
        await asyncio.sleep(10)

    monkeypatch.setattr(service.discovery, "discover", fake_discover)
    monkeypatch.setattr(service.collectors[Platform.AGODA], "fetch_rates", hang)
    response = await asyncio.wait_for(service.quote(_request()), timeout=5)
    assert any("timeout" in a.diagnosis for a in response.results[0].attempts)


async def test_text_fallback_from_search_page_is_not_reported(tmp_path, monkeypatch):
    service = LiveQuoteService(_settings(tmp_path))
    search_url = "https://www.booking.com/searchresults.html?ss=Padma+Resort+Legian+Bali"

    async def fake_discover(**_kwargs):
        return [search_url]

    async def fake_fetch(search):
        return [_offer().model_copy(update={"platform": Platform.BOOKING, "raw_payload": {"mode": "text_fallback"}})]

    monkeypatch.setattr(service.discovery, "discover", fake_discover)
    monkeypatch.setattr(service.collectors[Platform.BOOKING], "fetch_rates", fake_fetch)
    request = _request().model_copy(update={"platforms": [Platform.BOOKING], "known_urls": {}})
    result = (await service.quote(request)).results[0]
    assert result.offer_count == 1  # still visible in diagnostics
    assert result.offers == []  # but not reported as a price
