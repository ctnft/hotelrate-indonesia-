"""Price watch: watchlist, price history, drop / target alerts (used by ``ota_watch.py``).

The crawling itself is :class:`LiveQuoteService`; this module only decides what to
ask for, turns the answer into comparable rows (IDR per night, taxes included),
remembers the last prices and words the alerts.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field, field_validator, model_validator

from hotelrate.schemas import LiveQuoteResponse, Platform

Breakfast = Literal["ya", "tidak", "?"]
BreakfastFilter = Literal["any", "with", "without"]

# ── Watchlist ─────────────────────────────────────────────────────────


class WatchItem(BaseModel):
    """One hotel stay to watch. Prices compare per night, taxes included."""

    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    hotel: str = Field(min_length=2)
    city: str = ""
    # Either fixed dates, or a check-in N days from today (rolling window).
    checkin: date | None = None
    checkout: date | None = None
    checkin_offset_days: int | None = Field(default=None, ge=0, le=365)
    nights: int = Field(default=1, ge=1, le=30)
    # Also price every night on its own (one quote per night).
    split_nights: bool = False
    adults: int = Field(default=2, ge=1, le=8)
    children: int = Field(default=0, ge=0, le=6)
    # Kept for your notes: the crawlers cannot send children's ages yet.
    child_ages: list[int] = Field(default_factory=list)
    platforms: list[Platform] | None = None
    target_price: Decimal | None = Field(default=None, gt=0, description="IDR per night, taxes included")
    target_breakfast: BreakfastFilter = "any"
    drop_percent: float | None = Field(default=None, gt=0, le=90)
    enabled: bool = True
    note: str = ""

    @model_validator(mode="after")
    def _dates(self) -> WatchItem:
        if self.checkin is None and self.checkin_offset_days is None:
            raise ValueError(f"{self.id}: set 'checkin' (YYYY-MM-DD) or 'checkin_offset_days'")
        if self.checkin and self.checkout and self.checkout <= self.checkin:
            raise ValueError(f"{self.id}: 'checkout' must be after 'checkin'")
        return self

    def stay(self, today: date) -> tuple[date, date]:
        if self.checkin is not None:
            checkin = self.checkin
            checkout = self.checkout or checkin + timedelta(days=self.nights)
        else:
            checkin = today + timedelta(days=self.checkin_offset_days or 0)
            checkout = checkin + timedelta(days=self.nights)
        return checkin, checkout

    def stays(self, today: date) -> list[tuple[date, date]]:
        """Stays to quote: the whole stay, plus each night when ``split_nights``."""
        checkin, checkout = self.stay(today)
        result = [(checkin, checkout)]
        if self.split_nights and (checkout - checkin).days > 1:
            day = checkin
            while day < checkout:
                result.append((day, day + timedelta(days=1)))
                day += timedelta(days=1)
        return result


class Watchlist(BaseModel):
    currency: str = Field(default="IDR", min_length=3, max_length=3)
    drop_percent: float = Field(default=5.0, gt=0, le=90)
    # Seconds to wait between two quotes (be gentle with the sites).
    pause_seconds: int = Field(default=20, ge=0, le=600)
    watches: list[WatchItem] = Field(min_length=1)

    @field_validator("watches")
    @classmethod
    def _unique_ids(cls, value: list[WatchItem]) -> list[WatchItem]:
        ids = [w.id for w in value]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate watch id: {', '.join(duplicates)}")
        return value


def load_watchlist(path: Path) -> Watchlist:
    data = json.loads(path.read_text(encoding="utf-8"))
    return Watchlist.model_validate(data)


# ── Price rows ────────────────────────────────────────────────────────

# Breakfast you pay for on top ("Great breakfast for IDR 165,289 (optional)") or none.
_NO_BREAKFAST = re.compile(
    r"optional|opsional|not included|tidak termasuk|tanpa sarapan|room only|hanya kamar|no meal",
    re.IGNORECASE,
)
_BREAKFAST = re.compile(r"breakfast|sarapan", re.IGNORECASE)


def breakfast_of(meal_plan: str | None) -> Breakfast:
    if not meal_plan:
        return "?"
    if _NO_BREAKFAST.search(meal_plan):
        return "tidak"
    if _BREAKFAST.search(meal_plan):
        return "ya"
    return "?"


def breakfast_matches(value: Breakfast, wanted: BreakfastFilter) -> bool:
    if wanted == "with":
        return value == "ya"
    if wanted == "without":
        return value != "ya"
    return True


@dataclass
class PriceRow:
    checked_at: str
    watch_id: str
    hotel: str
    checkin: str
    checkout: str
    nights: int
    platform: str  # the crawled site: booking / agoda / trip / google_hotels / ...
    seller: str  # who sells this price: booking, agoda, traveloka (via Google), ...
    seller_name: str
    breakfast: Breakfast
    price_per_night: int  # IDR, taxes included
    total_price: int
    taxes_included: str  # "ya" | "tidak (+21% dihitung)" | "?"
    room_name: str
    cancellation: str
    url: str

    @property
    def key(self) -> str:
        return (
            f"{self.watch_id}|{self.checkin}|{self.checkout}|"
            f"{self.platform}|{self.seller}|{self.breakfast}"
        )


CSV_FIELDS = [f.name for f in fields(PriceRow)]

PLATFORM_NAMES = {
    "trip": "Trip.com",
    "booking": "Booking.com",
    "agoda": "Agoda",
    "google_hotels": "Google Hotels",
    "traveloka": "Traveloka",
    "tiket": "tiket.com",
}


def _whole(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rows_from_response(
    response: LiveQuoteResponse,
    *,
    watch_id: str,
    checked_at: str,
    tax_service_rate: float,
) -> list[PriceRow]:
    """Cheapest offer per (site, seller, breakfast), as IDR per night incl. taxes."""
    request = response.request
    nights = max((request.checkout - request.checkin).days, 1)
    best: dict[tuple[str, str, Breakfast], PriceRow] = {}
    for result in response.results:
        platform = result.platform.value
        # Only offers for the dates asked: a probe on other dates is not this stay.
        if result.selected_checkin not in (None, request.checkin):
            continue
        if result.selected_checkout not in (None, request.checkout):
            continue
        for offer in result.offers:
            if offer.currency.upper() != request.currency.upper():
                continue
            per_night = offer.price_per_night
            if per_night is None or per_night <= 0:
                continue
            if offer.taxes_included is False:
                per_night = per_night * (Decimal(1) + Decimal(str(tax_service_rate)))
                taxes = f"tidak (+{tax_service_rate:.0%} dihitung)"
            else:
                taxes = "ya" if offer.taxes_included else "?"
            if offer.supplier_id:
                seller, seller_name = offer.supplier_id, offer.supplier or offer.supplier_id
            else:
                seller, seller_name = platform, PLATFORM_NAMES.get(platform, platform)
            breakfast = breakfast_of(offer.meal_plan)
            ppn = _whole(per_night)
            slot = (platform, seller, breakfast)
            current = best.get(slot)
            if current is not None and current.price_per_night <= ppn:
                continue
            best[slot] = PriceRow(
                checked_at=checked_at,
                watch_id=watch_id,
                hotel=request.hotel_name,
                checkin=request.checkin.isoformat(),
                checkout=request.checkout.isoformat(),
                nights=nights,
                platform=platform,
                seller=seller,
                seller_name=seller_name,
                breakfast=breakfast,
                price_per_night=ppn,
                total_price=ppn * nights,
                taxes_included=taxes,
                room_name="" if offer.supplier_id else offer.room_name,
                cancellation=offer.cancellation_policy or "",
                url=result.selected_url or offer.source_url or "",
            )
    return sorted(best.values(), key=lambda r: (r.price_per_night, r.platform, r.seller))


def blocked_platforms(response: LiveQuoteResponse) -> list[tuple[str, str]]:
    """Platforms that hit a captcha / bot check / login wall: (platform, diagnosis)."""
    found: list[tuple[str, str]] = []
    for result in response.results:
        if result.offers:
            continue
        for attempt in result.attempts:
            if attempt.diagnosis.startswith("blocked"):
                found.append((result.platform.value, attempt.diagnosis))
                break
    return found


def failed_platforms(response: LiveQuoteResponse) -> list[tuple[str, str]]:
    """Platforms without any price, with their diagnosis (for the summary)."""
    return [(r.platform.value, r.diagnosis or "no offers") for r in response.results if not r.offers]


def append_history(path: Path, rows: Iterable[PriceRow]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists() or path.stat().st_size == 0
    # utf-8-sig: Excel opens the file with the right characters.
    with path.open("a", encoding="utf-8-sig" if new_file else "utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        if new_file:
            writer.writeheader()
        for row in rows:
            writer.writerow(asdict(row))
    return len(rows)


# ── State and alerts ──────────────────────────────────────────────────


class WatchState:
    """Last seen prices and alerts already sent (reports/ota_watch_state.json)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.last_prices: dict[str, int] = {}
        self.targets_hit: dict[str, str] = {}
        self.blocked_notified: dict[str, str] = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.last_prices = {k: int(v) for k, v in data.get("last_prices", {}).items()}
            self.targets_hit = dict(data.get("targets_hit", {}))
            self.blocked_notified = dict(data.get("blocked_notified", {}))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "last_prices": self.last_prices,
            "targets_hit": self.targets_hit,
            "blocked_notified": self.blocked_notified,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)


def rupiah(value: int | Decimal) -> str:
    return "Rp " + f"{int(value):,}".replace(",", ".")


def _stay_label(row: PriceRow) -> str:
    start = date.fromisoformat(row.checkin)
    end = date.fromisoformat(row.checkout)
    return f"{start:%d %b %Y} → {end:%d %b %Y} ({row.nights} malam)"


def _seller_label(row: PriceRow) -> str:
    if row.platform == Platform.GOOGLE_HOTELS.value:
        return f"{row.seller_name} (via Google)"
    return row.seller_name


def _breakfast_label(value: Breakfast) -> str:
    return {"ya": "dengan sarapan", "tidak": "tanpa sarapan", "?": "sarapan tidak disebut"}[value]


def drop_alerts(rows: list[PriceRow], state: WatchState, drop_percent: float) -> list[str]:
    """Alerts for prices that fell by at least ``drop_percent`` since the last check.

    Updates ``state.last_prices`` with the new prices.
    """
    alerts: list[str] = []
    threshold = Decimal(str(drop_percent)) / 100
    for row in rows:
        previous = state.last_prices.get(row.key)
        state.last_prices[row.key] = row.price_per_night
        if previous is None or previous <= 0:
            continue
        drop = (Decimal(previous) - Decimal(row.price_per_night)) / Decimal(previous)
        if drop >= threshold:
            alerts.append(
                f"📉 Harga turun {drop:.0%}: {row.hotel}\n"
                f"{_stay_label(row)}\n"
                f"{_seller_label(row)}, {_breakfast_label(row.breakfast)}\n"
                f"{rupiah(previous)} → {rupiah(row.price_per_night)} per malam "
                f"(total {rupiah(row.total_price)})\n{row.url}"
            )
    return alerts


def target_alert(
    item: WatchItem, rows: list[PriceRow], state: WatchState, *, checkin: str, checkout: str
) -> str | None:
    """Alert the first time the cheapest matching price reaches ``target_price``."""
    if item.target_price is None:
        return None
    matching = [
        r
        for r in rows
        if r.checkin == checkin
        and r.checkout == checkout
        and breakfast_matches(r.breakfast, item.target_breakfast)
    ]
    if not matching:
        return None
    best = min(matching, key=lambda r: r.price_per_night)
    if best.price_per_night > item.target_price:
        return None
    key = f"{item.id}|{checkin}|{checkout}|{item.target_breakfast}"
    marker = str(item.target_price)
    if state.targets_hit.get(key) == marker:
        return None  # already told; a new target_price re-arms the alert
    state.targets_hit[key] = marker
    return (
        f"🎯 Target tercapai: {best.hotel}\n"
        f"{_stay_label(best)}\n"
        f"{_seller_label(best)}, {_breakfast_label(best.breakfast)}: "
        f"{rupiah(best.price_per_night)} per malam (target {rupiah(item.target_price)})\n"
        f"Total {rupiah(best.total_price)}\n{best.url}"
    )


def blocked_alert(blocked: list[tuple[str, str]], state: WatchState, today: date) -> str | None:
    """Ask the user to solve a captcha / login once per platform per day."""
    fresh = [p for p, _ in blocked if state.blocked_notified.get(p) != today.isoformat()]
    if not fresh:
        return None
    for platform in fresh:
        state.blocked_notified[platform] = today.isoformat()
    names = ", ".join(PLATFORM_NAMES.get(p, p) for p in fresh)
    return (
        f"⚠️ {names} meminta captcha / verifikasi / login. Harga dari situs ini dilewati.\n"
        f"Selesaikan sendiri di jendela Edge: python ota_watch.py --login {','.join(fresh)}"
    )


def summary_lines(
    item: WatchItem,
    rows: list[PriceRow],
    *,
    checkin: str,
    checkout: str,
    failed: list[tuple[str, str]],
) -> list[str]:
    stay_rows = [r for r in rows if r.checkin == checkin and r.checkout == checkout]
    nights = (date.fromisoformat(checkout) - date.fromisoformat(checkin)).days
    head = f"{item.hotel} | {checkin} → {checkout} ({nights} malam)"
    lines = [head]
    if not stay_rows:
        lines.append("  Tidak ada harga.")
    for label, wanted in (("Termurah", "any"), ("Termurah dengan sarapan", "with")):
        candidates = [r for r in stay_rows if breakfast_matches(r.breakfast, wanted)]  # type: ignore[arg-type]
        if not candidates:
            continue
        best = min(candidates, key=lambda r: r.price_per_night)
        same = sorted(
            {_seller_label(r) for r in candidates if r.price_per_night == best.price_per_night}
        )
        lines.append(
            f"  {label}: {rupiah(best.price_per_night)}/malam, total {rupiah(best.total_price)}"
            f" ({', '.join(same)})"
        )
    for platform, diagnosis in failed:
        lines.append(f"  ! {PLATFORM_NAMES.get(platform, platform)}: {diagnosis[:120]}")
    return lines


# ── Telegram ──────────────────────────────────────────────────────────

TELEGRAM_LIMIT = 4000


async def send_telegram(token: str, chat_id: str, text: str) -> str | None:
    """Send *text*; return None on success or a short error (never the token)."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    chunks = [text[i : i + TELEGRAM_LIMIT] for i in range(0, len(text), TELEGRAM_LIMIT)] or [""]
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            for chunk in chunks:
                response = await client.post(
                    url,
                    data={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": "true"},
                )
                if response.status_code != 200:
                    try:
                        detail = response.json().get("description", "")
                    except ValueError:
                        detail = ""
                    return f"Telegram HTTP {response.status_code} {detail}".strip()
    except httpx.HTTPError as exc:
        return f"Telegram error: {type(exc).__name__}"
    return None


def now_local(tz_name: str) -> datetime:
    if tz_name:
        try:
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(tz_name)).replace(microsecond=0)
        except (ImportError, KeyError, ValueError):
            pass
    return datetime.now().astimezone().replace(microsecond=0)
