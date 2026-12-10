from __future__ import annotations

import csv
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from hotelrate.collectors import TripCollector
from hotelrate.collectors.google_hotels.collector import supplier_id
from hotelrate.config import Settings
from hotelrate.schemas import (
    LiveAttempt,
    LiveOffer,
    LivePlatformResult,
    LiveQuoteRequest,
    LiveQuoteResponse,
    Platform,
    SearchRequest,
)
from hotelrate.services.price_watch import (
    WatchItem,
    Watchlist,
    WatchState,
    append_history,
    blocked_alert,
    blocked_platforms,
    breakfast_of,
    drop_alerts,
    load_watchlist,
    rows_from_response,
    rupiah,
    summary_lines,
    target_alert,
)
from hotelrate.services.url_discovery import UrlDiscoveryService

ROOT = Path(__file__).resolve().parents[1]
CHECKIN, CHECKOUT = date(2026, 12, 20), date(2026, 12, 21)


def _settings() -> Settings:
    return Settings(_env_file=None, demo_mode=True, headless=True)


def _offer(price, **kw) -> LiveOffer:
    data = {
        "room_name": "Superior Twin",
        "final_price": Decimal(price),
        "base_price": Decimal(price),
        "tax_fee": Decimal(0),
        "currency": "IDR",
        "taxes_included": True,
        "price_basis": "per_night",
        "nights": 1,
        "price_per_night": Decimal(price),
    }
    data.update(kw)
    return LiveOffer(**data)


def _response(results: list[LivePlatformResult], checkout: date = CHECKOUT) -> LiveQuoteResponse:
    request = LiveQuoteRequest(
        hotel_name="Mercure Convention Center Ancol",
        city="Jakarta",
        checkin=CHECKIN,
        checkout=checkout,
        children=1,
        currency="IDR",
        locale="id-ID",
    )
    return LiveQuoteResponse(request=request, results=results)


def _result(platform: Platform, offers: list[LiveOffer], **kw) -> LivePlatformResult:
    data = {
        "platform": platform,
        "selected_url": f"https://{platform.value}.example/hotel",
        "selected_checkin": CHECKIN,
        "selected_checkout": CHECKOUT,
        "offers": offers,
        "offer_count": len(offers),
    }
    data.update(kw)
    return LivePlatformResult(**data)


def _sample_response() -> LiveQuoteResponse:
    return _response(
        [
            _result(
                Platform.BOOKING,
                [
                    _offer(920001),
                    _offer(1000000, cancellation_policy="Free cancellation"),
                    _offer(1070001, meal_plan="Breakfast included"),
                ],
            ),
            _result(
                Platform.TRIP,
                [
                    _offer(920000, meal_plan="Great breakfast for IDR 165,289 (optional)"),
                    _offer(1070001, meal_plan="Includes 2 great breakfasts"),
                ],
            ),
            # Agoda: per night before taxes.
            _result(Platform.AGODA, [_offer(760331, taxes_included=False)]),
            _result(
                Platform.GOOGLE_HOTELS,
                [
                    _offer(900000, room_name="Traveloka.com", supplier="Traveloka.com", supplier_id="traveloka"),
                    _offer(920000, room_name="Booking.com", supplier="Booking.com", supplier_id="booking"),
                ],
            ),
        ]
    )


def _rows(response=None, checked_at="2026-12-10T20:00:00+07:00"):
    return rows_from_response(
        response or _sample_response(), watch_id="ancol", checked_at=checked_at, tax_service_rate=0.21
    )


# ---------- watchlist ----------


def test_example_watchlist_is_valid():
    watchlist = load_watchlist(ROOT / "watchlist.example.json")
    assert [w.id for w in watchlist.watches] == ["mercure-ancol-des", "padma-legian-30hari"]
    ancol = watchlist.watches[0]
    # Whole stay first, then each of the 5 nights.
    stays = ancol.stays(date(2026, 12, 10))
    assert stays[0] == (date(2026, 12, 18), date(2026, 12, 23))
    assert stays[1:] == [(date(2026, 12, d), date(2026, 12, d + 1)) for d in range(18, 23)]


def test_rolling_dates_follow_today():
    item = WatchItem(id="roll", hotel="Padma Resort Legian", checkin_offset_days=30, nights=2)
    assert item.stays(date(2026, 12, 10)) == [(date(2027, 1, 9), date(2027, 1, 11))]


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "x", "hotel": "Hotel A"},  # no date at all
        {"id": "x", "hotel": "Hotel A", "checkin": "2026-12-20", "checkout": "2026-12-19"},
        {"id": "bad id!", "hotel": "Hotel A", "checkin": "2026-12-20"},
        {"id": "x", "hotel": "Hotel A", "checkin": "2026-12-20", "platforms": ["pegipegi"]},
    ],
)
def test_invalid_watch_items_are_rejected(bad):
    with pytest.raises(ValidationError):
        WatchItem.model_validate(bad)


def test_duplicate_watch_ids_are_rejected():
    item = {"id": "same", "hotel": "Hotel A", "checkin": "2026-12-20"}
    with pytest.raises(ValidationError):
        Watchlist.model_validate({"watches": [item, item]})


# ---------- rows ----------


@pytest.mark.parametrize(
    ("meal", "expected"),
    [
        ("Breakfast included", "ya"),
        ("Includes 2 great breakfasts", "ya"),
        ("Termasuk sarapan", "ya"),
        ("Great breakfast for IDR 165,289 (optional)", "tidak"),
        ("Tanpa sarapan", "tidak"),
        ("Room only", "tidak"),
        (None, "?"),
    ],
)
def test_breakfast_of(meal, expected):
    assert breakfast_of(meal) == expected


def test_rows_cheapest_per_seller_and_breakfast_taxes_included():
    rows = _rows()
    by = {(r.platform, r.seller, r.breakfast): r for r in rows}

    assert rows[0].seller == "traveloka" and rows[0].price_per_night == 900000
    assert rows[0].seller_name == "Traveloka.com"
    # Booking: room-only free-cancel offer is dropped (more expensive), breakfast kept apart.
    assert by[("booking", "booking", "?")].price_per_night == 920001
    assert by[("booking", "booking", "ya")].price_per_night == 1070001
    assert by[("trip", "trip", "tidak")].price_per_night == 920000
    # Agoda before taxes: +21% so it compares with the others.
    agoda = by[("agoda", "agoda", "?")]
    assert agoda.price_per_night == 920001
    assert agoda.taxes_included.startswith("tidak")
    # Google rows keep their site, not the Google page.
    assert by[("google_hotels", "booking", "?")].url == "https://google_hotels.example/hotel"
    assert len(rows) == 7


def test_rows_skip_offers_for_other_dates_and_currency():
    response = _response(
        [
            _result(Platform.BOOKING, [_offer(500000)], selected_checkin=date(2026, 12, 23)),
            _result(Platform.TRIP, [_offer(100, currency="USD")]),
        ]
    )
    assert _rows(response) == []


def test_total_uses_nights():
    response = _response(
        [_result(Platform.BOOKING, [_offer(960480)], selected_checkout=date(2026, 12, 25))],
        checkout=date(2026, 12, 25),
    )
    (row,) = _rows(response)
    assert row.nights == 5 and row.total_price == 960480 * 5


def test_history_csv_appends_with_one_header(tmp_path):
    path = tmp_path / "reports" / "history.csv"
    assert append_history(path, _rows()) == 7
    assert append_history(path, _rows()) == 7
    with path.open(encoding="utf-8-sig", newline="") as handle:
        records = list(csv.DictReader(handle))
    assert len(records) == 14
    assert records[0]["hotel"] == "Mercure Convention Center Ancol"
    assert records[0]["price_per_night"] == "900000"
    assert {"checked_at", "platform", "taxes_included", "url"} <= set(records[0])


# ---------- alerts ----------


def test_drop_alert_only_after_a_real_drop(tmp_path):
    state = WatchState(tmp_path / "state.json")
    assert drop_alerts(_rows(), state, 5) == []  # first run: nothing to compare

    cheaper = _sample_response()
    cheaper.results[0].offers[0] = _offer(850000)  # Booking room-only: -7.6%
    cheaper.results[1].offers[0] = _offer(  # Trip: -1%, below the threshold
        910800, meal_plan="Great breakfast for IDR 165,289 (optional)"
    )
    alerts = drop_alerts(_rows(cheaper), state, 5)
    assert len(alerts) == 1
    assert "Booking.com" in alerts[0] and "Rp 920.001 → Rp 850.000" in alerts[0]

    state.save()
    assert WatchState(tmp_path / "state.json").last_prices == state.last_prices


def test_target_alert_fires_once_and_rearms_on_new_target(tmp_path):
    state = WatchState(tmp_path / "state.json")
    item = WatchItem(id="ancol", hotel="Mercure", checkin=CHECKIN, target_price=Decimal(910000))
    stay = {"checkin": CHECKIN.isoformat(), "checkout": CHECKOUT.isoformat()}

    first = target_alert(item, _rows(), state, **stay)
    assert first and "Traveloka.com (via Google)" in first and "Rp 900.000" in first
    assert target_alert(item, _rows(), state, **stay) is None  # already told

    item.target_price = Decimal(905000)
    assert target_alert(item, _rows(), state, **stay) is not None


def test_target_alert_respects_breakfast_filter(tmp_path):
    state = WatchState(tmp_path / "state.json")
    stay = {"checkin": CHECKIN.isoformat(), "checkout": CHECKOUT.isoformat()}
    with_breakfast = WatchItem(
        id="ancol", hotel="Mercure", checkin=CHECKIN, target_price=Decimal(1000000), target_breakfast="with"
    )
    assert target_alert(with_breakfast, _rows(), state, **stay) is None  # cheapest with breakfast: 1.070.001
    with_breakfast.target_price = Decimal(1070001)
    assert "dengan sarapan" in target_alert(with_breakfast, _rows(), state, **stay)


def test_blocked_platform_asks_user_once_a_day(tmp_path):
    response = _response(
        [
            _result(
                Platform.TIKET,
                [],
                attempts=[
                    LiveAttempt(
                        url="https://www.tiket.com/x",
                        checkin=CHECKIN,
                        checkout=CHECKOUT,
                        offer_count=0,
                        structured_offer_count=0,
                        diagnosis="blocked: tiket: captcha/login required (cloudflare)",
                    )
                ],
            )
        ]
    )
    blocked = blocked_platforms(response)
    assert blocked and blocked[0][0] == "tiket"
    state = WatchState(tmp_path / "state.json")
    message = blocked_alert(blocked, state, date(2026, 12, 10))
    assert message and "python ota_watch.py --login tiket" in message
    assert blocked_alert(blocked, state, date(2026, 12, 10)) is None
    assert blocked_alert(blocked, state, date(2026, 12, 11)) is not None


def test_summary_names_every_site_at_the_cheapest_price():
    rows = _rows()
    item = WatchItem(id="ancol", hotel="Mercure Convention Center Ancol", checkin=CHECKIN)
    lines = summary_lines(
        item,
        rows,
        checkin=CHECKIN.isoformat(),
        checkout=CHECKOUT.isoformat(),
        failed=[("tiket", "blocked: captcha")],
    )
    assert "Termurah: Rp 900.000/malam" in lines[1] and "Traveloka.com (via Google)" in lines[1]
    assert "Termurah dengan sarapan: Rp 1.070.001/malam" in lines[2]
    assert "Booking.com" in lines[2] and "Trip.com" in lines[2]
    assert lines[3].startswith("  ! tiket.com")


def test_rupiah_format():
    assert rupiah(4802399) == "Rp 4.802.399"


def test_state_file_survives_missing_and_round_trip(tmp_path):
    path = tmp_path / "state.json"
    state = WatchState(path)
    state.last_prices["k"] = 1
    state.targets_hit["t"] = "900000"
    state.save()
    assert json.loads(path.read_text(encoding="utf-8"))["targets_hit"] == {"t": "900000"}


# ---------- fixes found while comparing Mercure Ancol ----------


def test_supplier_id_whole_word():
    assert supplier_id("BusinessHotels.com") == "businesshotels_com"
    assert supplier_id("Hotels.com") == "hotels_com"
    assert supplier_id("Tripadvisor.co.id") == "tripadvisor_co_id"


def test_trip_room_list_reads_idr_thousands():
    collector = TripCollector(_settings())
    request = SearchRequest(
        platform_hotel_id="2196330",
        checkin=CHECKIN,
        checkout=CHECKOUT,
        adults=2,
        currency="IDR",
        locale="id-ID",
    )
    payload = {
        "url": "https://www.trip.com/restapi/soa2/33269/getHotelRoomListOversea",
        "data": {
            "data": {
                "physicRoomMap": {},
                "saleRoomMap": {
                    "a": {"name": "Superior King", "totalPriceInfo": {"total": {"content": "Rp 966.000"}}},
                    "b": {"name": "Grand Deluxe", "totalPriceInfo": {"total": {"content": "Rp 1.104.000"}}},
                },
            }
        },
    }
    offers = collector._parse_room_list_oversea_payloads(request=request, payloads=[payload])
    assert sorted(o.final_price for o in offers) == [Decimal("966000.00"), Decimal("1104000.00")]


def test_agoda_urls_carry_the_stay_length():
    service = UrlDiscoveryService(_settings())
    common = {
        "checkin": "2026-12-18",
        "checkout": "2026-12-23",
        "adults": 2,
        "children": 1,
        "currency": "IDR",
        "locale": "id-ID",
    }
    generated = service._generated_platform_urls(
        platform=Platform.AGODA, hotel_name="Mercure Ancol", city="Jakarta", known_url=None, **common
    )
    assert all("los=5" in url for url in generated)
    canonical = service._canonicalize_platform_url(
        platform=Platform.AGODA,
        url="https://www.agoda.com/mercure-convention-center-ancol-jakarta/hotel/jakarta-id.html",
        **common,
    )
    assert "los=5" in canonical
