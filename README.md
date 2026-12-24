# film-cli

Aplikasi CLI bergaya `ani-cli` untuk mencari dan menonton film (Indonesia maupun luar negeri bersubtitle Indonesia) langsung dari terminal menggunakan `mpv` dan `fzf` — dilengkapi **pencarian paralel multi-provider**, **sinkronisasi domain mirror otomatis**, dan **failover otomatis** saat provider sedang down.

## Fitur Utama

- **Mode `auto` (Default — Multi-Provider & Failover Otomatis):**
  - Mencari secara paralel ke beberapa provider aktif sekaligus (**MovieBox**, **Ngefilm**, **Indomax**, **Savefilm**, **BlurayUFR**).
  - Provider yang down/timeout/diblokir dilewati otomatis tanpa mengganggu hasil pencarian.
  - **Stream Verification & Failover:** sebelum pemutaran, stream diuji ketersediaannya (`HTTP 200/206` / `#EXTM3U`). Jika semua server di provider pilihan sedang mati, `film-cli` otomatis mencari judul yang sama di provider cadangan hingga menemukan stream aktif.
- **Auto-Sync Domain Mirror:** menyinkronkan daftar mirror terbaru dari registry komunitas (dengan cache lokal 6 jam), atau paksa refresh dengan `--sync-mirrors`.
- **Ekstraktor Embed Lengkap:** mendukung **Vidara API**, **Abyss/HydraX**, **Dean Edwards packed JS** (`eval(function(p,a,c,k,e,d))`), ekspansi master playlist HLS (`1080p`/`720p`/`480p`), *nested iframe*, prioritas subtitle Bahasa Indonesia, dan fallback **Playwright** (`--playwright`).
- **Pemutar `mpv`, Resume & Download:**
  - Meneruskan `--referrer`, `--user-agent`, `--http-header-fields`, dan `--sub-file` otomatis agar stream tidak terkena `403 Forbidden`.
  - Melacak posisi terakhir via IPC `mpv` untuk fitur lanjut nonton (`--history`).
  - Unduh video + subtitle Indonesia via `yt-dlp` / `ffmpeg` (`-d`).

## Prasyarat

- **Python 3.10+** (direkomendasikan 3.10–3.12 untuk wheel `curl_cffi`)
- **`mpv`** (pemutar video)
- **`fzf`** (opsional, untuk TUI interaktif; otomatis fallback ke menu angka jika tidak ada)
- **`yt-dlp`** atau **`ffmpeg`** (opsional, untuk fitur `-d/--download`)

## Instalasi

```bash
git clone https://github.com/<username>/Film-cli.git
cd Film-cli

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
```

Opsional — pasang wrapper global agar bisa dipanggil langsung dari mana saja tanpa mengaktifkan `.venv`:

```bash
cat << EOF > ~/.local/bin/film-cli
#!/usr/bin/env bash
exec "$(pwd)/.venv/bin/python" "$(pwd)/main.py" "\$@"
EOF
chmod +x ~/.local/bin/film-cli
```

Opsional — dukungan Playwright untuk halaman embed ber-JS berat:

```bash
pip install playwright
playwright install chromium
```

## Cara Penggunaan

```bash
# Cari & tonton film secara interaktif (mode auto: paralel + failover)
film-cli
film-cli "Agak Laen"
film-cli "Dune" -q 720p

# Unduh film + subtitle Indonesia via yt-dlp / ffmpeg
film-cli "Inception" -d

# Lanjutkan menonton dari riwayat & posisi terakhir
film-cli --history

# Pilih provider spesifik
film-cli "Oppenheimer" -p moviebox
film-cli "Siksa Kubur" -p ngefilm

# Paksa refresh daftar domain mirror terbaru & cetak log debug lengkap
film-cli "Interstellar" --sync-mirrors --debug

# Uji langsung satu URL halaman film atau URL embed
film-cli --url "https://mirror-aktif.example/judul-film/" --debug
```

## Struktur Proyek

```text
Film-cli/
├── main.py                    # Entry point CLI
├── config.json                # Urutan provider, daftar mirror, kualitas, mpv, user-agent
├── config_loader.py           # Loader konfigurasi
├── mirror_registry.py         # Sinkronisasi mirror aktif + cache lokal
├── player.py                  # Integrasi mpv (header, subtitle, IPC resume) & downloader
├── history.py                 # Riwayat tontonan & posisi terakhir (JSON lokal)
├── ui.py                      # Selector fzf dengan fallback menu angka
├── providers/
│   ├── __init__.py            # Registry & factory provider
│   ├── base.py                # Model data, HttpClient (curl_cffi), ABC BaseProvider
│   ├── auto.py                # AutoProvider (parallel search + stream probe + failover)
│   ├── moviebox.py            # Provider REST API MovieBox
│   ├── muvipro.py             # Provider tema Muvipro (Ngefilm, Indomax, Savefilm, BlurayUFR)
│   ├── indo_scraper.py        # Template scraper custom (CSS selector terpisah di atas)
│   └── embed_extractor.py     # Ekstraktor Vidara, Abyss/HydraX, packed JS, HLS, Playwright
└── tests/
    └── test_film_cli.py       # Unit test
```

## Menjalankan Tes

```bash
python -m unittest discover -s tests -v
```

## Roadmap Pengembangan

- [ ] Mode browse **Trending / Film Terbaru / Film Indonesia** tanpa harus mengetik judul
- [ ] TUI interaktif penuh ala `ani-tui` (preview sinopsis, rating, tahun, dan pilihan episode/server)
- [ ] Pilihan subtitle interaktif & dukungan pencarian subtitle eksternal (OpenSubtitles / SubDL)
- [ ] Integrasi `watchlist` / bookmark lokal

## Disclaimer

Proyek ini dibuat untuk tujuan pembelajaran *web scraping* dan otomasi CLI. Aplikasi ini tidak menghosting atau mendistribusikan file media apa pun; seluruh konten berasal dari sumber pihak ketiga yang dapat diakses publik.

## Lisensi

[MIT](LICENSE)
