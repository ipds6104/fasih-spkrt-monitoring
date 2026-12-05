# FASIH-SM Live Monitoring & Headless Auto-Sync

Pipeline **100% headless** (Python standard library + `curl`) untuk menarik data progres petugas dari **FASIH-SM BPS** (`progress-users-by-role` & agregasi periode survei) dan menyinkronkannya secara live serta terjadwal ke **Google Sheets** hingga level **Petugas** dan **Wilayah Terkecil (Sub-SLS / Blok Sensus)**.

Dirancang sebagai **upstream repository** yang fleksibel dan portabel:
- **100% Env-Configurable:** Seluruh kredensial Google Sheets, cookie FASIH-SM, ID Spreadsheet tujuan & sumber alokasi, UUID survei, mode koneksi, hingga jadwal target dapat diatur penuh via **Environment Variables / `.env`** (tanpa wajib membuat `config.json` atau `cookie.txt`).
- **Fleksibel 1 PC maupun 2 PC:** Dapat berjalan di **1 PC saja** (langsung via VPN BPS dengan `"direct"` mode) maupun **2 PC** (Server Linux 24/7 + PC Windows VPN Relay via Tailscale/LAN).
- **Zero Pip Dependencies:** Hanya memakai Python 3.9+ bawaan dan `curl`.

---

## Fitur Utama

1. **Dua Mode Koneksi (`direct` & `relay`)**
   - **Mode 1 PC (`FASIH_MODE=direct`):** Menembak langsung `https://fasih-sm.bps.go.id` dari PC Windows/Linux/macOS yang sedang terkoneksi VPN BPS.
   - **Mode 2 PC (`FASIH_MODE=relay`):** Server Linux 24/7 menembak FASIH-SM melalui PC Windows yang terhubung VPN BPS + Tailscale/LAN (`netsh interface portproxy` port `8889`), tanpa menaruh skrip Python atau ekstensi browser di PC Windows.
2. **Desain Google Sheets Anti-Break (Tahan Penambahan Status Baru)**
   - Pada tab **`Rekap_KabKota`**, **`Monitoring_SubSLS`**, dan **`Rekap_Petugas`**, seluruh kolom progres (**`Progress Pencacah`**, **`% Progress Pencacah`**, **`% Approved Pengawas`**) ditempatkan di **sebelah kiri** sebelum kolom rincian status assignment (`OPEN`, `DRAFT`, `SUBMITTED BY Pencacah`, `APPROVED BY Pengawas`, `REJECTED BY Pengawas`, `REVOKED BY Pengawas`, `EDITED BY Pengawas`, `SUBMITTED RESPONDENT`, `Status Lainnya`).
   - Jika FASIH-SM memunculkan status baru di tengah jalan:
     - `Progress Pencacah` (`Total - OPEN - DRAFT`) otomatis langsung menghitungnya.
     - Rinciannya otomatis tercatat di `FASIH_Raw` (`Status Lainnya` + `Detail Status Lain`).
     - Kolom status baru tersebut otomatis ditambahkan di sisi paling kanan (`Q+` di `FASIH_Raw`, `S+` di `Rekap_KabKota`, `AB+` di `Monitoring_SubSLS`, `T+` di `Rekap_Petugas`) tanpa menggeser kolom progres atau merusak rumus.
3. **Auto-Sort & Pewarnaan Otomatis Target Waktu (`TARGET_DATE_START` – `TARGET_DATE_END`)**
   - **`Rekap_Petugas`** otomatis terurut dari `% Progress Pencacah` **terendah ke tertinggi** via rumus live `LET + BYROW + HSTACK + SORT` (tanpa circular reference).
   - **Target Waktu Linear:** Dihitung otomatis dari `TARGET_DATE_START` s.d. `TARGET_DATE_END` (mis. `2026-12-05` s.d. `2026-12-12` = 8 hari, hari terakhir = `100%`).
   - **Conditional Formatting 1 Baris Penuh** di `Rekap_KabKota`, `Monitoring_SubSLS`, dan `Rekap_Petugas`:
     - **Merah lembut:** `% Progress Pencacah < Target Waktu`
     - **Kuning lembut:** `% Progress Pencacah >= Target Waktu`, namun `% Approved Pengawas < Target Waktu`
     - **Hijau lembut:** Pencacah & Pengawas `>= Target Waktu`
4. **Ketahanan Operasional**
   - **Atomic Sheet Write:** `PUT` langsung ke `FASIH_Raw` tanpa `clear` massal di awal (mencegah dashboard berkedip kosong).
   - **Anti-Partial Overwrite Guard:** Menolak menimpa `FASIH_Raw` jika pagination terputus sebelum `totalElements`.
   - **Rate-Limit & Network Resilience:** Jeda antar halaman `2.8` detik + retry otomatis `HTTP 429` (`10s, 20s, 35s, 60s`) + retry error jaringan `curl`.
   - **Jadwal + Auto-Retry (`--if-needed`) + Keepalive (`--keepalive`):** Sync utama + retry otomatis (berhenti instan `[noop]` jika hari itu sudah `OK_FULL`), serta *keepalive* tiap 2 jam untuk menyegarkan cookie di `cookiejar.txt`.
   - **Smart Scope Merge:** Jika dijalankan dengan akun tingkat Kab/Kota, hanya meng-upsert prefix kab/kota terkait tanpa menghapus wilayah lain.

---

## Struktur Repository

```text
.
├── .env.example                        # Template seluruh ENV (kredensial, sheet, survei, jadwal)
├── config.example.json                 # Alternatif template konfigurasi berbasis JSON
├── .gitignore                          # Melindungi file secret/runtime agar tidak ter-commit
├── google_auth.py                      # Autentikasi Google API (OAuth2 / Service Account / Infisical)
├── sheet_writer.py                     # Mesin tulis Google Sheets, smart merge & status dinamis
├── sync_headless.py                    # Runner penarikan FASIH-SM (--direct / relay / --if-needed / --keepalive)
├── setup_sheet.py                      # Bootstrap otomatis 6 tab, formula, format & conditional formatting
└── deploy/
    ├── systemd/                        # Unit service & timer Linux (24/7)
    ├── windows/
    │   ├── harden_windows_vpn.ps1      # Anti-sleep, NIC power saving off & Tailscale unattended
    │   ├── register_windows_tasks.ps1  # Task Scheduler otomatis untuk Mode 1 PC Windows
    │   └── setup_portproxy.ps1         # Portproxy VPN Relay untuk Mode 2 PC (opsional)
```

---

## Cara Mendapatkan Setiap Credential & ID Konfigurasi

Seluruh parameter di bawah dapat diatur lewat file **`.env`** (atau Environment Variables OS). Jika Anda juga memakai `config.json`, nilai di **ENV / `.env` selalu menjadi prioritas utama (override)**.

### 1. Google Sheets API Credentials (Pilih Salah Satu)

#### Opsi A — Google Service Account (Paling Praktis untuk Server / 1 PC)
1. Buka **[Google Cloud Console](https://console.cloud.google.com/)** $\rightarrow$ buat atau pilih Project.
2. Masuk ke **APIs & Services $\rightarrow$ Library** $\rightarrow$ cari dan aktifkan (**Enable**):
   - **Google Sheets API**
   - **Google Drive API** *(opsional, untuk akses lintas file/membuat sheet)*
3. Masuk ke **IAM & Admin $\rightarrow$ Service Accounts** $\rightarrow$ **Create Service Account** $\rightarrow$ beri nama (mis. `fasih-sync`) $\rightarrow$ **Done**.
4. Klik service account yang baru dibuat $\rightarrow$ tab **Keys** $\rightarrow$ **Add Key $\rightarrow$ Create new key $\rightarrow$ JSON** $\rightarrow$ unduh file JSON-nya.
5. Simpan file tersebut sebagai `service_account.json` di folder repo (atau isi path-nya ke `GOOGLE_APPLICATION_CREDENTIALS`, atau tempel isi JSON 1 baris ke `GOOGLE_SERVICE_ACCOUNT_JSON` di `.env`).
6. **Wajib:** Buka Google Spreadsheet target (dan spreadsheet alokasi sumber jika ada) $\rightarrow$ klik **Share** $\rightarrow$ masukkan alamat email `client_email` dari file JSON (mis. `fasih-sync@project-id.iam.gserviceaccount.com`) dengan akses **Editor** (untuk sheet tujuan) / **Viewer** (untuk sheet alokasi).
   > *Catatan Windows:* Fallback JWT bawaan tanpa `pip` memakai perintah `openssl`. Jika Windows belum punya `openssl` di `PATH`, cukup jalankan `pip install google-auth` atau gunakan **Opsi B (OAuth2 Refresh Token)** yang 100% pure HTTP `urllib`.

#### Opsi B — Google OAuth2 Refresh Token (100% Pure Python, Tanpa `openssl`/`pip`)
1. Di **Google Cloud Console** $\rightarrow$ aktifkan **Google Sheets API**.
2. Masuk ke **APIs & Services $\rightarrow$ OAuth consent screen** $\rightarrow$ pilih **External** (atau Internal) $\rightarrow$ tambahkan email Google Anda di **Test users**.
3. Masuk ke **APIs & Services $\rightarrow$ Credentials $\rightarrow$ Create Credentials $\rightarrow$ OAuth client ID $\rightarrow$ Web application** $\rightarrow$ tambahkan `https://developers.google.com/oauthplayground` di **Authorized redirect URIs** $\rightarrow$ catat **`Client ID`** dan **`Client Secret`**.
4. Buka **[Google OAuth 2.0 Playground](https://developers.google.com/oauthplayground/)**:
   - Klik ikon gerigi (⚙️) di kanan atas $\rightarrow$ centang **Use your own OAuth credentials** $\rightarrow$ masukkan `Client ID` & `Client Secret`.
   - Di panel kiri Step 1, pilih scope `https://www.googleapis.com/auth/spreadsheets` $\rightarrow$ klik **Authorize APIs** $\rightarrow$ login akun Google pemilik/editor Spreadsheet.
   - Di Step 2, klik **Exchange authorization code for tokens** $\rightarrow$ salin **`Refresh token`**.
5. Masukkan ke `.env`:
   ```env
   GOOGLE_CLIENT_ID=xxx.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=GOCSPX-xxx
   GOOGLE_REFRESH_TOKEN=1//0xxx
   ```

---

### 2. ID Google Spreadsheet Tujuan & Sumber Alokasi

Setiap Google Sheet memiliki ID pada bagian tengah URL-nya:
`https://docs.google.com/spreadsheets/d/`**`<SPREADSHEET_ID>`**`/edit#gid=0`

- **`SPREADSHEET_ID`**: ID Google Sheet **tujuan** tempat dashboard monitoring (6 tab) ditulis.
  - Jika belum punya sheet, kosongkan `SPREADSHEET_ID` lalu jalankan `python3 setup_sheet.py --create "Monitoring FASIH-SM"` — ID sheet baru akan tercetak otomatis.
- **`ALOKASI_SPREADSHEET_ID`** *(opsional)*: ID Google Sheet sumber alokasi petugas (untuk ditarik live lewat `IMPORTRANGE` ke tab `Alokasi_Live`).
- **`ALOKASI_KAB_TABS`**: Daftar nama tab pada spreadsheet alokasi, dipisahkan koma (mis. `6101,6102,6103`).
- **`ALOKASI_RANGE`**: Range kolom per tab alokasi (default `A2:V150`, dengan asumsi kolom `A..V` mengikuti struktur master wilayah + kode/nama PML & PPL).

---

### 3. Cookie & Identitas Survei FASIH-SM (`FASIH_*`)

1. Sambungkan PC ke **VPN BPS (FortiClient)** lalu login **SSO BPS** di browser (Chrome/Edge) hingga masuk ke halaman dashboard survei di `https://fasih-sm.bps.go.id`.
2. Perhatikan URL di address bar:
   `https://fasih-sm.bps.go.id/app/surveys/`**`<FASIH_SURVEY_ID>`**`/`**`<FASIH_SURVEY_PERIOD_ID>`**
   - Segmen pertama UUID adalah **`FASIH_SURVEY_ID`**.
   - Segmen kedua UUID adalah **`FASIH_SURVEY_PERIOD_ID`**.
3. Tekan **`F12` (DevTools) $\rightarrow$ tab `Network` $\rightarrow$ filter `Fetch/XHR`** lalu muat ulang halaman (`F5`) atau klik menu **Rekap Petugas**:
   - Klik request **`progress-users-by-role`** (Method `POST`):
     - Buka sub-tab **Payload / Request** $\rightarrow$ salin nilai `surveyRoleId` saat tab Pencacah aktif ke **`FASIH_ROLE_PENCACAH_ID`**, dan saat tab Pengawas aktif ke **`FASIH_ROLE_PENGAWAS_ID`**.
     - Buka sub-tab **Headers $\rightarrow$ Request Headers** $\rightarrow$ klik kanan nilai **`cookie:`** $\rightarrow$ **Copy value**.
4. Simpan nilai cookie tersebut ke **`FASIH_COOKIE=...`** di `.env` *(atau simpan ke file `cookie.txt` di folder repo)*.
   > Setiap kali Anda memperbarui `FASIH_COOKIE` di `.env` atau `cookie.txt`, skrip otomatis mendeteksi perubahan hash dan membangun ulang `cookiejar.txt`.

---

### 4. Notifikasi Gagal via Discord (`DISCORD_WEBHOOK_URL`, Opsional)

1. Di Discord server Anda, buka **Channel Settings (⚙️) $\rightarrow$ Integrations $\rightarrow$ Webhooks $\rightarrow$ New Webhook**.
2. Klik **Copy Webhook URL** dan tempel ke **`DISCORD_WEBHOOK_URL=`** di `.env`.
3. Jika sinkronisasi gagal (`ERROR_SSO_OR_ANTIBOT`, `ERROR_VPN_PROXY_UNREACHABLE`, atau `ERROR_SYNC_FAILED`), bot langsung mengirim detail error ke channel tersebut.

---

## Referensi Lengkap Environment Variables (`.env`)

| Variabel | Wajib | Default | Keterangan |
| :--- | :---: | :--- | :--- |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN` | Salah satu metode auth | - | Kredensial OAuth2 Google Sheets |
| `GOOGLE_APPLICATION_CREDENTIALS` / `GOOGLE_SERVICE_ACCOUNT_JSON` | Salah satu metode auth | `./service_account.json` | Path atau isi JSON Service Account Google |
| `SPREADSHEET_ID` | Ya *(kecuali `--create`)* | - | ID Google Spreadsheet tujuan output |
| `ALOKASI_SPREADSHEET_ID` | Tidak | - | ID Google Sheet sumber alokasi petugas (`IMPORTRANGE`) |
| `ALOKASI_KAB_TABS` | Jika pakai alokasi | - | Daftar nama tab alokasi dipisah koma (mis. `KAB1,KAB2`) |
| `ALOKASI_RANGE` | Tidak | `A2:V150` | Range sel per tab alokasi |
| `FASIH_COOKIE` / `FASIH_COOKIE_FILE` | Ya | `./cookie.txt` | String cookie sesi FASIH-SM atau path file cookie |
| `FASIH_SURVEY_ID` | Ya | - | UUID Survei FASIH-SM |
| `FASIH_SURVEY_PERIOD_ID` | Ya | - | UUID Periode Survei FASIH-SM |
| `FASIH_ROLE_PENCACAH_ID` | Ya | - | UUID Role Pencacah (`progress-users-by-role`) |
| `FASIH_ROLE_PENGAWAS_ID` | Tidak | - | UUID Role Pengawas |
| `FASIH_MODE` | Tidak | `direct` *(atau `relay` jika `proxy_host` diisi)* | `direct` (1 PC VPN) atau `relay` (2 PC portproxy) |
| `FASIH_PROXY_HOST` / `FASIH_PROXY_PORT` | Jika `relay` | `""` / `443` (`8889` relay) | IP & port Windows VPN portproxy |
| `FASIH_PAGE_DELAY_SECONDS` | Tidak | `2.8` | Jeda antar halaman (detik) untuk mencegah `HTTP 429` |
| `FASIH_SCHEDULE_START` / `FASIH_SCHEDULE_END` | Tidak | `2026-12-05` / `2026-12-14` | Rentang tanggal aktif cron/scheduler (`YYYY-MM-DD`) |
| `TARGET_DATE_START` / `TARGET_DATE_END` | Tidak | `2026-12-05` / `2026-12-12` | Rentang tanggal target progres linear (`0%` $\rightarrow$ `100%`) |
| `TOTAL_REGION_CODE` / `TOTAL_REGION_LABEL` | Tidak | `ALL` / `TOTAL SEMUA WILAYAH` | Label baris total pada `Rekap_KabKota` baris 19 |
| `MONITORING_TITLE` | Tidak | `MONITORING PROGRES FASIH-SM...` | Judul baris 1 pada `Rekap_KabKota` |
| `DISCORD_WEBHOOK_URL` | Tidak | - | Webhook alert jika sync gagal |

---

## Panduan Setup — Mode A: 1 PC Saja (Windows / Linux / macOS)

1. **Clone & isi `.env`:**
   ```bash
   git clone https://github.com/ipds6104/fasih-spkrt-monitoring.git
   cd fasih-spkrt-monitoring
   cp .env.example .env
   ```
   Isi `.env` minimal: kredensial Google, `SPREADSHEET_ID` *(atau buat baru di langkah 2)*, `FASIH_COOKIE`, `FASIH_SURVEY_ID`, `FASIH_SURVEY_PERIOD_ID`, `FASIH_ROLE_PENCACAH_ID`, dan `FASIH_MODE=direct`.

2. **Inisialisasi Google Sheet:**
   ```bash
   # Jika ingin membuat Spreadsheet baru sekaligus memasang 6 tab + rumus + pewarnaan:
   python3 setup_sheet.py --create "Monitoring FASIH-SM"
   # Catat SPREADSHEET_ID yang tercetak ke dalam .env

   # Atau pasang rumus & tata letak pada SPREADSHEET_ID yang sudah ada di .env:
   python3 setup_sheet.py
   ```
   > Jika memakai `ALOKASI_SPREADSHEET_ID`, buka tab `Alokasi_Live` di browser sekali lalu klik **Allow access** pada cell `A2` (`IMPORTRANGE`).

3. **Uji penarikan langsung (pastikan VPN BPS aktif):**
   ```bash
   python3 sync_headless.py --direct --force
   ```

4. **Aktifkan jadwal otomatis:**
   - **Windows (PowerShell Run as Administrator):**
     ```powershell
     powershell -ExecutionPolicy Bypass -File .\deploy\windows\register_windows_tasks.ps1
     ```
     Pastikan pengaturan daya Windows diset **Never Sleep** saat tercolok listrik.
   - **Linux:** Gunakan unit `deploy/systemd/*.service` & `*.timer` dengan `FASIH_MODE=direct`.

---

## Panduan Setup — Mode B: 2 PC (Server Linux 24/7 + PC Windows VPN Relay)

1. **Di PC Windows (yang terkoneksi VPN BPS / GlobalProtect & Tailscale):**
   Jalankan PowerShell **Run as Administrator**:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\deploy\windows\setup_portproxy.ps1 -TailscaleIP <IP_TAILSCALE_WINDOWS> -ListenPort 8889
   powershell -ExecutionPolicy Bypass -File .\deploy\windows\harden_windows_vpn.ps1
   ```
   *(Tidak ada file Python, cookie, atau ekstensi browser yang perlu ditaruh di PC Windows; `harden_windows_vpn.ps1` mematikan Sleep AC, Power Management Wi-Fi/Ethernet, dan mengaktifkan mode unattended Tailscale).*

2. **Di Server Linux 24/7:**
   - Set di `.env`:
     ```env
     FASIH_MODE=relay
     FASIH_PROXY_HOST=<IP_TAILSCALE_WINDOWS>
     FASIH_PROXY_PORT=8889
     ```
   - Salin `deploy/systemd/*.service` dan `*.timer` ke `/etc/systemd/system/`, sesuaikan `User=` dan path repo, lalu aktifkan:
     ```bash
     sudo systemctl daemon-reload
     sudo systemctl enable --now fasih-spkrt-sync.timer fasih-spkrt-keepalive.timer
     systemctl list-timers "fasih-spkrt-*"
     ```

---

## Daftar Perintah CLI

```bash
python3 setup_sheet.py --create "Judul Sheet Baru"  # Buat sheet baru + seluruh rumus & CF
python3 setup_sheet.py                              # Pasang/perbarui rumus & CF pada SPREADSHEET_ID
python3 sync_headless.py --force                    # Tarik penuh paksa (mengabaikan rentang tanggal)
python3 sync_headless.py --if-needed                # Tarik hanya jika hari ini belum OK_FULL
python3 sync_headless.py --direct --force           # Paksa koneksi langsung (Mode 1 PC)
python3 sync_headless.py --keepalive                # Ping 1x untuk menyegarkan cookie sesi
python3 sync_headless.py --vpn-ping                 # TLS handshake ringan tiap 10m agar VPN tidak idle (0 kuota API)
```

---

## Troubleshooting

| Gejala / Status di `Sync_Log` | Penyebab | Solusi |
| :--- | :--- | :--- |
| `ERROR_SSO_OR_ANTIBOT` (`HTTP 401/403`) | Sesi SSO BPS sudah *expired* | Ambil ulang header `cookie` dari browser yang login FASIH-SM, perbarui `FASIH_COOKIE` di `.env` (atau `cookie.txt`), lalu jalankan `--force`. |
| `ERROR_SSO_OR_ANTIBOT` (`Bot Detected` / `/TSPD/`) | Request terblokir F5 WAF | Jangan kecilkan jeda di bawah `2.8s` dan gunakan hanya endpoint bawaan skrip. |
| `ERROR_VPN_PROXY_UNREACHABLE` | VPN putus, PC Windows *sleep*, atau `portproxy` hilang | Pastikan VPN FortiClient tersambung, PC *Never Sleep*, dan jalankan ulang `setup_portproxy.ps1` jika Mode 2 PC. |
| `HTTP 429` saat halaman banyak | Rate limit API FASIH-SM | Naikkan `FASIH_PAGE_DELAY_SECONDS=3.5` di `.env`. |
| `Alokasi_Live` muncul `#REF!` | `IMPORTRANGE` belum diizinkan | Buka tab `Alokasi_Live` di browser dan klik **Allow access** pada sel `A2`. |
