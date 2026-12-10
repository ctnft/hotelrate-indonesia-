"""Pantau harga hotel di beberapa OTA, simpan riwayat, kirim alert Telegram.

    python ota_watch.py --once                 # cek sekali (untuk Task Scheduler)
    python ota_watch.py --every 180            # cek tiap 180 menit sampai Ctrl+C
    python ota_watch.py --login tiket          # buka Edge untuk captcha / login manual

Input  : watchlist.json (contoh: watchlist.example.json)
Output : reports/ota_price_history.csv, reports/ota_watch_state.json, reports/ota_watch.log
Alert  : Telegram (TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID di .env), kalau kosong hanya di terminal.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Profile folders, .env and reports/ are resolved from the project folder, also
# when Task Scheduler starts the script from C:\Windows\System32.
os.chdir(ROOT)
os.environ.setdefault("HOTELRATE_HOME", str(ROOT))

from hotelrate.config import Settings, get_settings
from hotelrate.core.browser import persistent_platforms, uses_saved_profile
from hotelrate.schemas import LiveQuoteRequest, Platform
from hotelrate.services import LiveQuoteService
from hotelrate.services.price_watch import (
    PLATFORM_NAMES,
    WatchItem,
    Watchlist,
    WatchState,
    append_history,
    blocked_alert,
    blocked_platforms,
    drop_alerts,
    failed_platforms,
    load_watchlist,
    now_local,
    rows_from_response,
    send_telegram,
    summary_lines,
    target_alert,
)

REPORTS = ROOT / "reports"
HISTORY_CSV = REPORTS / "ota_price_history.csv"
STATE_FILE = REPORTS / "ota_watch_state.json"
LOG_FILE = REPORTS / "ota_watch.log"
LOCK_FILE = REPORTS / "ota_watch.lock"
LOCK_STALE_SECONDS = 4 * 3600
LOGIN_PLATFORMS = ("trip", "booking", "agoda", "traveloka", "tiket")

log = logging.getLogger("ota_watch")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Pantau harga hotel di OTA (riwayat CSV + alert Telegram)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="cek semua watchlist sekali lalu selesai")
    mode.add_argument("--every", type=int, metavar="MENIT", help="cek terus setiap N menit (min. 30)")
    mode.add_argument(
        "--login",
        nargs="?",
        const="",
        metavar="PLATFORM",
        help="buka Edge untuk captcha/login manual, mis. --login tiket,traveloka",
    )
    parser.add_argument("--watchlist", default=str(ROOT / "watchlist.json"), help="file watchlist JSON")
    parser.add_argument("--only", default="", help="hanya id watch ini (pisahkan koma)")
    parser.add_argument("--send-summary", action="store_true", help="kirim juga ringkasan ke Telegram")
    parser.add_argument("--test-telegram", action="store_true", help="kirim pesan uji ke Telegram lalu selesai")
    parser.add_argument("--verbose", action="store_true", help="tampilkan log crawler")
    return parser.parse_args()


def setup_logging(verbose: bool) -> None:
    REPORTS.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    console.setLevel(logging.INFO if verbose else logging.WARNING)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console)


def say(text: str = "") -> None:
    """Print to the terminal and keep a copy in the log file."""
    print(text, flush=True)
    for line in text.splitlines() or [""]:
        log.info(line)


class Notifier:
    def __init__(self, settings: Settings) -> None:
        self.token = settings.telegram_bot_token.strip()
        self.chat_id = settings.telegram_chat_id.strip()

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    async def send(self, text: str) -> None:
        say(text)
        if not self.enabled:
            return
        error = await send_telegram(self.token, self.chat_id, text)
        if error:
            say(f"(Telegram gagal: {error})")


def acquire_lock() -> bool:
    REPORTS.mkdir(exist_ok=True)
    if LOCK_FILE.exists() and time.time() - LOCK_FILE.stat().st_mtime < LOCK_STALE_SECONDS:
        return False
    LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


def release_lock() -> None:
    try:
        LOCK_FILE.unlink()
    except FileNotFoundError:
        pass


def selected_watches(watchlist: Watchlist, only: str) -> list[WatchItem]:
    wanted = {w.strip() for w in only.split(",") if w.strip()}
    items = [w for w in watchlist.watches if w.enabled and (not wanted or w.id in wanted)]
    unknown = wanted - {w.id for w in watchlist.watches}
    if unknown:
        say(f"Id tidak ditemukan di watchlist: {', '.join(sorted(unknown))}")
    return items


async def run_once(settings: Settings, watchlist: Watchlist, args: argparse.Namespace) -> int:
    notifier = Notifier(settings)
    state = WatchState(STATE_FILE)
    service = LiveQuoteService(settings)
    started = now_local(settings.default_timezone)
    today = started.date()
    say(f"=== Cek harga {started:%Y-%m-%d %H:%M} ===")
    if not notifier.enabled:
        say("(Telegram belum diatur: alert hanya tampil di sini)")

    summaries: list[str] = []
    saved = 0
    first = True
    for item in selected_watches(watchlist, args.only):
        if item.child_ages and item.children:
            log.info("%s: umur anak %s belum bisa dikirim ke situs", item.id, item.child_ages)
        for checkin, checkout in item.stays(today):
            if checkin < today:
                summaries.append(f"{item.hotel} | {checkin} → {checkout}: tanggal sudah lewat, dilewati")
                continue
            if not first and watchlist.pause_seconds:
                await asyncio.sleep(watchlist.pause_seconds)
            first = False
            say(f"- {item.hotel}: {checkin} → {checkout} ...")
            request = LiveQuoteRequest(
                hotel_name=item.hotel,
                city=item.city,
                checkin=checkin,
                checkout=checkout,
                adults=item.adults,
                children=item.children,
                currency=watchlist.currency.upper(),
                platforms=item.platforms,
                locale=settings.default_locale,
                market=settings.default_market or None,
            )
            try:
                response = await service.quote(request)
            except Exception as exc:  # one bad stay must not stop the others
                log.exception("quote failed for %s", item.id)
                summaries.append(f"{item.hotel} | {checkin} → {checkout}: gagal ({exc})")
                continue

            checked_at = now_local(settings.default_timezone).isoformat()
            rows = rows_from_response(
                response,
                watch_id=item.id,
                checked_at=checked_at,
                tax_service_rate=settings.watch_tax_service_rate,
            )
            saved += append_history(HISTORY_CSV, rows)

            for alert in drop_alerts(rows, state, item.drop_percent or watchlist.drop_percent):
                await notifier.send(alert)
            hit = target_alert(
                item, rows, state, checkin=checkin.isoformat(), checkout=checkout.isoformat()
            )
            if hit:
                await notifier.send(hit)
            blocked = blocked_alert(blocked_platforms(response), state, today)
            if blocked:
                await notifier.send(blocked)
            state.save()

            summaries.extend(
                summary_lines(
                    item,
                    rows,
                    checkin=checkin.isoformat(),
                    checkout=checkout.isoformat(),
                    failed=failed_platforms(response),
                )
            )

    say("")
    say("=== Ringkasan (per malam, termasuk pajak) ===")
    for line in summaries:
        say(line)
    say(f"\n{saved} baris disimpan ke {HISTORY_CSV.relative_to(ROOT)}")
    if args.send_summary and notifier.enabled and summaries:
        error = await send_telegram(
            notifier.token, notifier.chat_id, "📋 Ringkasan harga hotel\n\n" + "\n".join(summaries)
        )
        if error:
            say(f"(Telegram gagal: {error})")
    return 0


async def run_login(settings: Settings, watchlist: Watchlist | None, raw: str) -> int:
    from hotelrate.apps.mcp.cli.warmup import open_login_browser

    if raw.strip():
        platforms = [p.strip().lower() for p in raw.split(",") if p.strip()]
    else:
        used: set[str] = set()
        for item in (watchlist.watches if watchlist else []):
            defaults = [p for p in Platform if p not in LiveQuoteService.OPT_IN_PLATFORMS]
            for platform in item.platforms or defaults:
                used.add(platform.value)
        platforms = [p for p in LOGIN_PLATFORMS if p in used] or ["traveloka", "tiket"]
    unknown = [p for p in platforms if p not in LOGIN_PLATFORMS]
    if unknown:
        say(f"Platform tidak dikenal: {', '.join(unknown)}. Pilihan: {', '.join(LOGIN_PLATFORMS)}")
        return 2

    keep = persistent_platforms(settings.browser_persistent_platforms)
    for platform in platforms:
        name = PLATFORM_NAMES.get(platform, platform)
        if not uses_saved_profile(
            private_mode=settings.browser_private_mode, persistent=keep, platform=platform
        ):
            say(
                f"Catatan: mode privat aktif, jadi profil {name} tidak dipakai saat cek harga. "
                f"Tambahkan '{platform}' ke BROWSER_PERSISTENT_PLATFORMS di .env kalau login ini perlu diingat."
            )
        say(f"\n>>> {name}: selesaikan captcha / login di jendela Edge, lalu TUTUP jendelanya.")
        await open_login_browser(platform, settings, timeout_seconds=600, on_status=say)
    say("\nSelesai. Jalankan lagi: python ota_watch.py --once")
    return 0


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.test_telegram:
        notifier = Notifier(settings)
        if not notifier.enabled:
            say("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID di .env masih kosong.")
            return 2
        error = await send_telegram(notifier.token, notifier.chat_id, "✅ ota_watch terhubung ke Telegram.")
        say(error or "Pesan uji terkirim. Cek Telegram Anda.")
        return 1 if error else 0

    watchlist_path = Path(args.watchlist)
    watchlist: Watchlist | None = None
    if watchlist_path.exists():
        try:
            watchlist = load_watchlist(watchlist_path)
        except ValueError as exc:  # JSON or validation error
            say(f"watchlist tidak valid ({watchlist_path.name}):\n{exc}")
            return 2

    if args.login is not None:
        return await run_login(settings, watchlist, args.login)

    if watchlist is None:
        say(f"File {watchlist_path} belum ada. Salin dulu: copy watchlist.example.json watchlist.json")
        return 2
    if settings.demo_mode:
        say("DEMO_MODE=true di .env: harga palsu. Ubah ke DEMO_MODE=false untuk harga asli.")

    if args.every is not None and args.every < 30:
        say("--every minimal 30 menit (jangan membebani situs).")
        return 2

    while True:
        if not acquire_lock():
            say("Pengecekan lain masih berjalan (reports/ota_watch.lock). Dilewati.")
            code = 0
        else:
            try:
                code = await run_once(settings, watchlist, args)
            finally:
                release_lock()
        if args.every is None:
            return code
        say(f"\nCek berikutnya {args.every} menit lagi. Tekan Ctrl+C untuk berhenti.")
        await asyncio.sleep(args.every * 60)
        watchlist = load_watchlist(watchlist_path)  # pick up edits between runs


def main() -> int:
    # Windows consoles, redirected output and Task Scheduler default to cp1252,
    # which cannot print "→", "Rp" alerts with emoji, etc.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    setup_logging(args.verbose)
    # Same as the MCP server: prefer the system Node.js for Playwright when present.
    if not os.environ.get("PLAYWRIGHT_NODEJS_PATH"):
        node = shutil.which("node")
        if node:
            os.environ["PLAYWRIGHT_NODEJS_PATH"] = node
    try:
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        say("\nDihentikan.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
