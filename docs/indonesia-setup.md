# Pemantau harga hotel Indonesia (Edge, IDR, MCP, ota_watch)

Panduan ini menjelaskan pengaturan proyek untuk memantau harga hotel di Indonesia:
browser Microsoft Edge, harga dalam Rupiah (termasuk pajak), server MCP untuk
Claude Code, dan pemantau otomatis `ota_watch.py` dengan alert Telegram.

Semua perintah dijalankan dari folder proyek (`D:\AI\hotelrate-crawl`) dengan
Python dari `.venv`:

```powershell
cd D:\AI\hotelrate-crawl
.\.venv\Scripts\Activate.ps1
```

## 1. Pengaturan `.env`

File `.env` berisi rahasia dan tidak ikut di-commit. Kunci yang dipakai:

| Kunci | Nilai | Arti |
|---|---|---|
| `DEMO_MODE` | `false` | harga asli, bukan contoh |
| `PLAYWRIGHT_BROWSER_CHANNEL` | `msedge` | browser yang dipakai (bisa `chrome` atau `chromium`) |
| `HEADLESS` | `false` | jendela Edge terlihat; captcha bisa Anda selesaikan sendiri |
| `DEFAULT_LOCALE` / `DEFAULT_CURRENCY` / `DEFAULT_MARKET` | `id-ID` / `IDR` / `ID` | bahasa, mata uang, negara |
| `DEFAULT_TIMEZONE` | `Asia/Jakarta` | zona waktu browser dan riwayat harga |
| `BROWSER_PRIVATE_MODE` | `true` | setiap cek memakai jendela baru tanpa riwayat (seperti InPrivate) |
| `BROWSER_PERSISTENT_PLATFORMS` | `traveloka,tiket` | situs yang tetap memakai profil tersimpan (hasil verifikasi manual) |
| `GOOGLE_SKIP` | `false` | Google Hotels ikut dicek (sumber harga Traveloka, tiket.com, Expedia, dll.) |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | (isi sendiri) | alert Telegram; kosong = hanya di terminal |
| `WATCH_TAX_SERVICE_RATE` | `0.21` | pajak + layanan yang ditambahkan bila situs menampilkan harga sebelum pajak |

## 2. Status platform

| Platform | Cara | Status |
|---|---|---|
| Booking.com | crawl langsung | berhasil: kamar, sarapan, pembatalan, termasuk pajak |
| Trip.com | crawl langsung | berhasil: kamar, sarapan, pembatalan, termasuk pajak |
| Agoda | crawl langsung | berhasil: harga per malam **sebelum pajak** (+21% dihitung otomatis); info sarapan tidak terbaca |
| Google Hotels | crawl langsung | berhasil: satu harga per situs penjual, per malam, termasuk pajak; tanpa info sarapan |
| Traveloka | lewat Google Hotels | sering muncul di Google; crawl langsung diblokir ("Akses dibatasi") |
| tiket.com | lewat Google Hotels | muncul di Google; crawl langsung terhalang Cloudflare |
| Expedia, Hotels.com, Klook, dll. | lewat Google Hotels | muncul bila Google menampilkannya |
| Pegipegi | — | sudah tutup |

Catatan:
- Umur anak belum bisa dikirim ke situs. Google menghitung tanpa anak. Selalu cek
  kebijakan anak di halaman hotel sebelum memesan.
- Traveloka dan tiket.com langsung bersifat *opt-in*: hanya dicek bila disebut
  (`"platforms": ["traveloka", "tiket", ...]`). Proyek ini **tidak** memakai teknik
  untuk melewati captcha. Untuk mencoba lagi (misalnya dari jaringan lain):
  `python scripts/platform_login_warmup.py --platform tiket` (atau `traveloka`),
  selesaikan verifikasinya di jendela Edge, lalu tutup jendelanya.

## 3. MCP di Claude Code (VS Code)

File `.mcp.json` (tidak di-commit; contoh: `.mcp.json.example`) menjalankan
`.venv\Scripts\hotelrate-mcp.exe`. Setelah mengubahnya, muat ulang jendela VS Code.

Contoh pertanyaan ke Claude:
- "Bandingkan harga Mercure Convention Center Ancol 18–23 Desember 2026, 2 dewasa + 1 anak."
- "Cek harga per malam tanggal 18 sampai 23 Desember, mana yang paling murah?"

Satu pencarian butuh 2–6 menit. Bila Claude Code menghentikan tool terlalu cepat,
tambahkan variabel lingkungan `MCP_TOOL_TIMEOUT=900000` (milidetik) sebelum membuka VS Code.

## 4. Pemantau otomatis `ota_watch.py`

### 4.1 Watchlist

Salin contoh lalu ubah sesuai kebutuhan:

```powershell
copy watchlist.example.json watchlist.json
```

| Kolom | Wajib | Arti |
|---|---|---|
| `id` | ya | nama pendek unik (huruf, angka, `-`, `_`, `.`) |
| `hotel`, `city` | ya / disarankan | nama hotel seperti di OTA, dan kotanya |
| `checkin`, `checkout` | salah satu | tanggal tetap `YYYY-MM-DD` |
| `checkin_offset_days`, `nights` | salah satu | tanggal bergeser: check-in N hari dari hari ini, menginap `nights` malam |
| `split_nights` | tidak | `true` = cek juga setiap malam terpisah (cari malam termurah) |
| `adults`, `children`, `child_ages` | tidak | tamu (`child_ages` hanya catatan) |
| `platforms` | tidak | default: `trip`, `booking`, `agoda`, `google_hotels` |
| `target_price` | tidak | Rupiah **per malam termasuk pajak**; alert sekali saat tercapai |
| `target_breakfast` | tidak | `any`, `with` (harus dengan sarapan), `without` |
| `drop_percent` | tidak | alert bila harga turun minimal sekian persen (default di atas: 5) |
| `enabled` | tidak | `false` = dilewati |

Di tingkat atas: `currency` (IDR), `drop_percent` (default semua watch) dan
`pause_seconds` (jeda antar pencarian, default 20 detik).

### 4.2 Menjalankan

```powershell
python ota_watch.py --once                    # cek sekali
python ota_watch.py --once --only mercure-ancol-des
python ota_watch.py --every 180               # cek tiap 3 jam sampai Ctrl+C (minimal 30 menit)
python ota_watch.py --login tiket             # buka Edge untuk captcha / login manual
python ota_watch.py --once --send-summary     # kirim juga ringkasan ke Telegram
python ota_watch.py --test-telegram           # uji koneksi Telegram
```

Hasil:
- `reports/ota_price_history.csv`: satu baris per situs per jenis sarapan (harga
  termurah), dengan waktu cek, hotel, tanggal, platform, penjual, sarapan, harga per malam,
  total, status pajak, kamar, pembatalan, dan URL. Buka di Excel lewat *Data → From Text/CSV*.
- `reports/ota_watch_state.json`: harga terakhir dan alert yang sudah dikirim.
- `reports/ota_watch.log`: log lengkap.

Alert:
- **Harga turun**: turun minimal `drop_percent` dibanding pengecekan sebelumnya,
  dibandingkan per situs dan per jenis sarapan.
- **Target tercapai**: hanya sekali. Ubah `target_price` untuk mengaktifkan lagi.
- **Captcha / login**: bila situs meminta verifikasi, situs itu dilewati dan Anda
  diminta menjalankan `python ota_watch.py --login <platform>` (maksimal sekali sehari per situs).

### 4.3 Telegram

1. Di Telegram, buka **@BotFather**, kirim `/newbot`, ikuti petunjuknya, salin token.
2. Kirim pesan apa saja ke bot baru Anda.
3. Buka `https://api.telegram.org/bot<TOKEN>/getUpdates` di browser, cari `"chat":{"id":...}`.
4. Isi `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_CHAT_ID` di `.env`.
5. Uji: `python ota_watch.py --test-telegram`.

### 4.4 Jadwal otomatis (Windows Task Scheduler)

Jalankan sekali di PowerShell (contoh: setiap 3 jam):

```powershell
schtasks /Create /TN "HotelRate OTA Watch" /SC HOURLY /MO 3 /F `
  /TR "\"D:\AI\hotelrate-crawl\.venv\Scripts\python.exe\" \"D:\AI\hotelrate-crawl\ota_watch.py\" --once"
```

- Tugas berjalan saat Anda login ke Windows, dan jendela Edge akan muncul sebentar
  (`HEADLESS=false`). Jangan tutup jendela itu kecuali diminta.
- Bila dua pengecekan bertabrakan, yang kedua dilewati (`reports/ota_watch.lock`).
- Cek manual: `schtasks /Run /TN "HotelRate OTA Watch"`. Hapus: `schtasks /Delete /TN "HotelRate OTA Watch" /F`.
- Jangan terlalu sering (misalnya tiap 10 menit): situs bisa menganggapnya bot.

## 5. Catatan teknis

- Mode API/worker memakai enum Postgres `platform_enum`. Platform baru (`traveloka`,
  `tiket`) perlu migrasi `ALTER TYPE platform_enum ADD VALUE ...` bila mode itu dipakai.
  MCP dan `ota_watch.py` tidak memakai database.
- File yang tidak boleh di-commit: `.env`, `.playwright/`, `.mcp.json`, `watchlist.json`,
  `reports/*` (riwayat, state, log, screenshot debug).
