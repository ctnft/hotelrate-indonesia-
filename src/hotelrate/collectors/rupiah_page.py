"""Shared base for Indonesian OTAs crawled from their own hotel page (Traveloka, tiket.com).

Both sites sit behind bot checks (Cloudflare / DataDome). The crawler never tries
to get past one: the user solves it once in the Edge window
(``python scripts/platform_login_warmup.py --platform <id>``), which saves the
cookies in ``.playwright/<id>-profile``. When a check shows up again the crawl
stops with BlockedByChallengeError and a screenshot in reports/.

These platforms are opt-in: LiveQuoteService only crawls them when the request
names them (see LiveQuoteService.OPT_IN_PLATFORMS).
"""

from __future__ import annotations

from typing import ClassVar

from playwright.async_api import Page, async_playwright

from hotelrate.collectors.base import BaseCollector
from hotelrate.core.money import price_semantics_from_text
from hotelrate.schemas import RawRateOffer, SearchRequest


class RupiahPageCollector(BaseCollector):
    # Run the browser as installed: no automation-hiding flags.
    LEGACY_LAUNCH_TWEAKS: ClassVar[bool] = False
    RESPONSE_PATTERNS: ClassVar[tuple[str, ...]] = ("hotel", "room", "price", "rate")
    SETTLE_MS: ClassVar[int] = 3500

    async def fetch_rates(self, request: SearchRequest) -> list[RawRateOffer]:
        if self.settings.demo_mode:
            return [self.build_demo_offer(request, low=60, high=250)]
        url = self.build_url(request)
        if not url:
            self.logger.info("%s: no hotel page URL for %s", self.platform.value, request.platform_hotel_id)
            return []

        async with async_playwright() as pw:
            browser, context = await self.open_playwright_context(pw, request)
            try:
                page = await context.new_page()
                payloads = await self.capture_json_payloads(
                    page=page,
                    url=url,
                    response_patterns=self.RESPONSE_PATTERNS,
                    settle_ms=self.SETTLE_MS,
                    after_load=self._scroll_rooms,
                )
                if getattr(self.settings, f"{self.platform.value}_debug_save_json", False) and payloads:
                    self._save_debug_payloads(self.platform.value, payloads)

                offers = self.parse_structured(request=request, payloads=payloads)
                if not offers:
                    offers = await self.parse_ld_json_fallback(page=page, request=request, max_offers=10)
                if not offers:
                    offers = await self.parse_text_price_fallback(page=page, request=request, max_offers=6)
                    offers = await self._annotate_from_page_text(page, offers)
                await self.finish_page(page, offers, request)
                self.logger.info(
                    "%s crawl url=%s payloads=%d offers=%d",
                    self.platform.value,
                    url,
                    len(payloads),
                    len(offers),
                )
            finally:
                await self.close_playwright_context(browser=browser, context=context)
        return offers

    def build_url(self, request: SearchRequest) -> str:
        """Hotel page URL with the stay dates and guests applied."""
        raise NotImplementedError

    def parse_structured(self, *, request: SearchRequest, payloads: list[dict]) -> list[RawRateOffer]:
        """Site-specific JSON parsing. Default: none (falls back to ld+json / page text)."""
        return []

    async def _scroll_rooms(self, page: Page) -> None:
        # Room lists render lazily as you scroll down.
        for fraction in (0.3, 0.55, 0.8):
            await page.evaluate(f"window.scrollTo(0, document.body.scrollHeight * {fraction})")
            await page.wait_for_timeout(900)

    async def _annotate_from_page_text(self, page: Page, offers: list[RawRateOffer]) -> list[RawRateOffer]:
        """Use the page's own caption ("Belum termasuk pajak", "/malam") for text-fallback prices."""
        if not offers:
            return offers
        try:
            text = (await page.inner_text("body"))[:20000]
        except Exception:  # noqa: BLE001 - best effort, offers stay "unknown"
            return offers
        basis, taxes = price_semantics_from_text(text)
        return self.annotate_price_semantics(offers, {"text_fallback": (basis or "unknown", taxes)})
