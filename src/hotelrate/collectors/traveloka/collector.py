from __future__ import annotations

import re
from typing import ClassVar
from urllib.parse import urlparse, urlunparse

from hotelrate.collectors.rupiah_page import RupiahPageCollector
from hotelrate.schemas import Platform, SearchRequest


class TravelokaCollector(RupiahPageCollector):
    """Traveloka hotel page: /id-id/hotel/indonesia/<slug>-<id>?spec=<checkin>.<checkout>.<nights>.<rooms>.HOTEL.<id>.<name>.<adults>"""

    platform = Platform.TRAVELOKA
    RESPONSE_PATTERNS: ClassVar[tuple[str, ...]] = ("traveloka.com/api", "hotel", "room", "rate")
    HOTEL_PATH_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^/(?:[a-z]{2}-[a-z]{2}/)?hotel/([a-z]+)/([a-z0-9-]+)-(\d{6,})/?$", re.IGNORECASE
    )

    def build_url(self, request: SearchRequest) -> str:
        path = ""
        if request.platform_url:
            path = urlparse(request.platform_url).path
        elif request.platform_hotel_id.strip("/").startswith("hotel/"):
            path = "/" + request.platform_hotel_id.strip("/")
        match = self.HOTEL_PATH_RE.match(path)
        if not match:
            return ""
        country, slug, hotel_id = match.groups()
        prefix = "id-id" if request.locale.lower().startswith("id") else "en-id"
        base = urlunparse(("https", "www.traveloka.com", f"/{prefix}/hotel/{country}/{slug}-{hotel_id}", "", "", ""))
        nights = max((request.checkout - request.checkin).days, 1)
        name = slug.replace("-", " ").title()
        spec = ".".join(
            [
                request.checkin.strftime("%d-%m-%Y"),
                request.checkout.strftime("%d-%m-%Y"),
                str(nights),
                "1",
                "HOTEL",
                hotel_id,
                name,
                str(request.adults),
            ]
        )
        return self.merge_url_query(base, {"spec": spec})
