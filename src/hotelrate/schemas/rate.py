from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class Platform(str, Enum):
    TRIP = "trip"
    BOOKING = "booking"
    GOOGLE_HOTELS = "google_hotels"
    AGODA = "agoda"
    # Direct collectors that need a one-time manual bot check in the browser
    # (opt-in: only crawled when requested by name, see LiveQuoteService).
    TRAVELOKA = "traveloka"
    TIKET = "tiket"


class SearchRequest(BaseModel):
    platform_hotel_id: str
    checkin: date
    checkout: date
    adults: int = Field(default=2, ge=1, le=8)
    children: int = Field(default=0, ge=0, le=6)
    currency: str = Field(
        default="USD",
        min_length=3,
        max_length=3,
        description="ISO 4217; collectors pass uppercased codes to OTAs.",
    )
    locale: str = Field(
        default="en-US",
        min_length=2,
        max_length=35,
        description="BCP 47 locale for Playwright, Accept-Language, and site query/path hints.",
    )
    market: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z]{2}$",
        description="ISO 3166-1 alpha-2 country for Google Travel gl=; optional elsewhere.",
    )
    platform_url: str | None = None
    # Requested hotel name: collectors check the crawled page really is this hotel.
    hotel_name: str | None = None

    @field_validator("market", mode="before")
    @classmethod
    def _empty_market_to_none(cls, value: object) -> object:
        if value == "":
            return None
        return value


class RawRateOffer(BaseModel):
    platform: Platform
    platform_hotel_id: str
    room_name: str
    meal_plan: str | None = None
    cancellation_policy: str | None = None
    currency: str = Field(min_length=3, max_length=3)
    base_price: Decimal = Field(default=Decimal("0"))
    tax_fee: Decimal = Field(default=Decimal("0"))
    final_price: Decimal
    checkin: date
    checkout: date
    adults: int
    children: int
    source_url: str | None = None
    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    # Whether final_price already includes taxes & fees (None = the page did not say).
    taxes_included: bool | None = None
    # What final_price covers: one night, or the whole stay.
    price_basis: Literal["per_night", "total_stay", "unknown"] = "unknown"

    @field_validator("currency", mode="before")
    @classmethod
    def _currency_symbol_to_iso(cls, value: object) -> object:
        # Some OTAs (e.g. Agoda) return "Rp" instead of "IDR".
        # Imported here: hotelrate.core's package init imports hotelrate.schemas.
        from hotelrate.core.money import normalize_currency_code

        return normalize_currency_code(value)


class NormalizedSnapshot(BaseModel):
    mapping_id: UUID
    platform: Platform
    room_name: str
    meal_plan: str | None = None
    cancellation_policy: str | None = None
    currency: str
    base_price: Decimal
    tax_fee: Decimal
    final_price: Decimal
    checkin: date
    checkout: date
    adults: int
    children: int
    source_url: str | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    scraped_at: datetime
    rate_hash: str
