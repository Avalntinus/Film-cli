# film-cli

Aplikasi **TUI & CLI lintas platform** (Linux Fedora/Arch/Ubuntu, Windows, macOS, dan Android via Termux) untuk mencari, menjelajah katalog, dan menonton film **Indonesia maupun luar negeri bersubtitle Indonesia** langsung dari terminal — dengan **pencarian paralel multi-provider**, **auto-sync domain mirror**, dan **failover otomatis**.

## Fitur Utama

- **Full-Screen TUI (`film-cli` / `Textual`):** jalankan cukup dengan `film-cli` untuk antarmuka layar penuh bergaya `ani-tui`:
  - **7 Tab Kategori (`←` / `→`):** `Trending`, `Film Indo`, `Terbaru`, `Series`, `Horor`, `Watchlist`, dan `Riwayat` — cukup pakai tombol panah kiri/kanan.
  - **Filter Genre (`g`):** 12 genre (`Action`, `Comedy`, `Horror`, `Drama`, `Romance`, `Thriller`, `Sci-Fi`, `Animation`, `Adventure`, `Crime`, `Fantasy`, `Mystery`), termasuk kombinasi `Film Indo` + Genre.
  - **Pagination (`[` / `]`):** jelajahi halaman berikutnya/sebelumnya pada katalog, genre, maupun hasil pencarian.
  - **Preview Poster TrueColor:** merender poster film langsung di panel detail TUI (via `chafa` / Pillow / `ffmpeg`, tanpa dependensi Python tambahan; nonaktifkan dengan `--no-poster`).
  - **Pemilih Server & Subtitle Interaktif (`s`):** muat daftar stream aktif & track subtitle langsung di TUI sebelum diputar atau diunduh.
  - **Animasi Loading & Peringatan Visual:** indikator animasi loading saat mencari/memuat/failover, banner peringatan berwarna (`⚠`/`✖`/`✔`), toast notifikasi, serta kartu ilustrasi visual saat hasil kosong/error.
  - **Indikator Peluang Pemutaran (`●`/`◐`/`✖`/`✔`):** menandai peluang setiap film bisa diputar langsung di daftar & panel detail (berdasarkan `hasResource`, ketersediaan server embed, serta hasil verifikasi live).
  - **Kontrol Simpel:** `←`/`→` pindah tab, `↑`/`↓` pilih film, `Enter` putar, `/` cari (`Esc` batal), `g` genre, `s` server/sub, `b` watchlist, `Ctrl+D` unduh, `[`/`]` halaman, `q` keluar — plus dukungan klik mouse/sentuh.
- **Mode CLI Cepat (`ani-cli` style):** jalankan `film-cli "Agak Laen"` langsung cari & pilih via `fzf` (atau menu angka bawaan).
- **Multi-Provider Paralel + Failover Otomatis:** mencari serentak ke **MovieBox**, **Dutafilm**, **Ngefilm**, **Indomax**, **Savefilm**, dan **BlurayUFR**. Provider yang down/timeout otomatis dilewati, stream diverifikasi (`HTTP 200/206` / `#EXTM3U`) sebelum diputar, plus fallback **Playwright** (opsional) untuk embed ber-JS berat.
- **Auto-Sync Domain Mirror:** menyinkronkan domain aktif terbaru otomatis (cache lokal 6 jam, paksa refresh lewat `--sync-mirrors`).
- **Lintas Perangkat (Linux / Windows / macOS / Android Termux):**
  - **Linux & macOS:** `mpv` (dengan `--referrer`, `--user-agent`, `--http-header-fields`, `--sub-file`, dan pelacakan posisi IPC) + fallback `vlc`.
  - **Windows:** `mpv.exe` + fallback `vlc.exe`.
  - **Android (Termux):** deteksi otomatis Termux dan langsung meluncurkan **mpv-android** atau **VLC Android** via Android Intent (`am start`).

---

## Instalasi Lintas OS

### 1. Linux (Fedora, Arch, Ubuntu/Debian)

```bash
# Pasang dependency sistem:
# Fedora:
sudo dnf install mpv fzf ffmpeg yt-dlp python3

# Arch Linux:
sudo pacman -S mpv fzf ffmpeg yt-dlp python

# Ubuntu / Debian:
sudo apt install mpv fzf ffmpeg yt-dlp python3-venv

# Clone & install film-cli:
git clone https://github.com/Avalntinus/Film-cli.git
cd Film-cli
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Opsional — buat perintah global `film-cli`:

```bash
cat << EOF > ~/.local/bin/film-cli
#!/usr/bin/env bash
exec "$(pwd)/.venv/bin/python" "$(pwd)/main.py" "\$@"
EOF
chmod +x ~/.local/bin/film-cli
```

### 2. Windows (PowerShell / Windows Terminal)

```powershell
# Pasang mpv (dan opsional yt-dlp, fzf):
winget install shinchiro.mpv
# atau via Scoop: scoop install mpv yt-dlp fzf

git clone https://github.com/Avalntinus/Film-cli.git
cd Film-cli
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .

# Jalankan TUI langsung:
film-cli
```

### 3. Android (Termux)

1. Pasang aplikasi **Termux** (dari F-Droid) dan **mpv-android** (atau **VLC**) dari Play Store / F-Droid.
2. Di dalam Termux, jalankan:

```bash
pkg update && pkg install -y python git libxml2 libxslt clang rust
git clone https://github.com/Avalntinus/Film-cli.git
cd Film-cli
pip install -r requirements.txt
pip install -e .

# Jalankan TUI di Termux (bisa tap layar atau pakai keyboard):
film-cli
```

> Saat memutar film di Termux, `film-cli` otomatis membuka stream di **mpv-android** (atau **VLC** jika mpv-android tidak terpasang).

---

## Cara Penggunaan

```bash
# Buka antarmuka TUI penuh (←/→ pindah tab, ↑/↓ pilih film, Enter putar, / cari, g genre)
film-cli

# Buka TUI langsung dengan hasil pencarian atau genre tertentu
film-cli --tui "Dune"
film-cli --tui -g horror

# Mode CLI cepat ala ani-cli (cari / filter genre -> pilih via fzf -> putar mpv)
film-cli "Agak Laen"
film-cli -g action --page 2 -q 720p
film-cli "Interstellar" --sub-pick
film-cli "Dune" --no-sub

# Unduh film + subtitle Indonesia via yt-dlp / ffmpeg
film-cli "Inception" -d

# Lanjutkan menonton dari riwayat & posisi terakhir
film-cli --history

# Pilih satu provider tertentu / paksa refresh mirror / debug
film-cli "Oppenheimer" -p moviebox
film-cli "Siksa Kubur" --sync-mirrors --debug
```

## Struktur Proyek

```text
Film-cli/
├── main.py                    # Entry point CLI & peluncur TUI (`film-cli`)
├── tui.py                     # Antarmuka TUI layar penuh berbasis Textual
├── poster.py                  # Renderer poster TrueColor half-block (chafa / Pillow / ffmpeg)
├── platform_utils.py          # Deteksi OS & path default (Linux/Windows/macOS/Termux)
├── player.py                  # Integrasi mpv, VLC, Android Termux Intent & downloader
├── history.py                 # Riwayat tontonan & posisi terakhir (JSON lokal)
├── watchlist.py               # Penyimpanan bookmark / watchlist lokal
├── mirror_registry.py         # Auto-sync domain mirror aktif + cache lokal
├── config.json                # Konfigurasi provider, kualitas, player_backend, mirror
├── config_loader.py           # Loader konfigurasi
├── ui.py                      # Selector fzf + fallback menu angka (mode --cli)
├── providers/
│   ├── __init__.py            # Registry & factory provider
│   ├── base.py                # Model data, HttpClient (curl_cffi), ABC BaseProvider
│   ├── auto.py                # AutoProvider (parallel search, catalog, probe & failover)
│   ├── moviebox.py            # Provider REST API MovieBox
│   ├── muvipro.py             # Provider Muvipro (Ngefilm, Indomax, Savefilm, BlurayUFR)
│   ├── indo_scraper.py        # Template scraper custom (CSS selector terpisah di atas)
│   └── embed_extractor.py     # Ekstraktor Vidara, Abyss/HydraX, packed JS, HLS, Playwright
└── tests/
    └── test_film_cli.py       # Unit test & Textual TUI test
```

## Menjalankan Tes

```bash
python -m unittest discover -s tests -v
```

## Roadmap

- [x] `v0.1.0` — Modular multi-provider CLI, auto-failover, auto-sync mirror, `mpv` + `fzf`
- [x] `v0.2.0` — Full-screen TUI (`Textual`), menu Browse/Trending/Film Indo, Watchlist, dukungan Windows & Android (Termux), CI & release binary builder
- [x] `v0.2.1` — Filter Genre (`-g`/`g`), Navigasi Tab Panah (`←`/`→`), Pagination (`[`/`]` & `--page`), Preview Poster TrueColor, serta Pemilih Server & Subtitle interaktif (`s` / `--sub-pick`)
- [x] `v0.2.2` — Perbaikan TUI (`chafa --probe=off`, `MarkupError`, focus/download safety, resume anti-EOF), update endpoint MovieBox (`h5.aoneroom.com`), provider `Dutafilm` + smart Playwright HLS intercept, animasi loading/peringatan visual, serta indikator peluang pemutaran (`●`/`◐`/`✖`/`✔`)
- [ ] `v0.3.0` — Aplikasi GUI standalone lintas platform (Android `.apk` & Windows/Linux Desktop) berbasis Flutter + `media_kit` (`libmpv`)

## Disclaimer

Proyek ini dibuat untuk tujuan pembelajaran *web scraping* dan otomasi CLI/TUI. Aplikasi ini tidak menghosting atau mendistribusikan file media apa pun; seluruh konten berasal dari sumber pihak ketiga yang dapat diakses publik.

## Lisensi

[MIT](LICENSE)
