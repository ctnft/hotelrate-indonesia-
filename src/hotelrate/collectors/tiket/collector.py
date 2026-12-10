from __future__ import annotations

import re
from typing import ClassVar
from urllib.parse import urlparse, urlunparse

from hotelrate.collectors.rupiah_page import RupiahPageCollector
from hotelrate.schemas import Platform, SearchRequest


class TiketCollector(RupiahPageCollector):
    """tiket.com hotel page: /id-id/hotel/indonesia/<slug>-<id>?checkin=..&checkout=..&room=1&adult=2"""

    platform = Platform.TIKET
    RESPONSE_PATTERNS: ClassVar[tuple[str, ...]] = ("tiket.com/ms-gateway", "hotel", "room", "price")
    # Bare hotel page path, with or without a locale prefix (/id-id, /en-us).
    HOTEL_PATH_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^/(?:[a-z]{2}-[a-z]{2}/)?(hotel/[a-z]+/[a-z0-9-]+-\d{6,})/?$", re.IGNORECASE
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
        prefix = "id-id" if request.locale.lower().startswith("id") else "en-id"
        base = urlunparse(("https", "www.tiket.com", f"/{prefix}/{match.group(1)}", "", "", ""))
        query: dict[str, object] = {
            "checkin": request.checkin.isoformat(),
            "checkout": request.checkout.isoformat(),
            "room": 1,
            "adult": request.adults,
        }
        if request.children:
            query["child"] = request.children
        return self.merge_url_query(base, query)
