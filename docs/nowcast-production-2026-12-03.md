# Audit dan pemulihan bot peringatan dini Dataloka — 3 Desember 2026

## Hasil produksi
Snapshot siklus kedua: 13.42 WIB (06.42 UTC).
- Heartbeat pemeriksaan lengkap: **13.40.57 WIB**; sebelumnya **13.30.54 WIB**.
- BMKG: **20 provinsi aktif**, juga 20 pada laman nowcasting.
- Sejak penerapan: **10 artikel baru**, **2 pembaruan peringatan**, serta **4 anotasi kedaluwarsa** pada artikel historis.
- Antrean aktif **0**, draft intent tertunda **0**, kegagalan siklus terakhir **0**.
- **14 kegagalan transport CAP** tertangani melalui sumber resmi alternatif; **unread_urls kosong**. Endpoint XML BMKG sendiri masih bermasalah.
- **38 artikel** diverifikasi terpisah melalui REST WordPress terautentikasi pada **13.38 WIB**: publish, featured_media tersedia, marker bot, isi dan SEO cocok dengan ledger. Dua artikel tambahan pada siklus berikutnya diverifikasi lewat pembacaan balik publisher.
- Tidak ditemukan identitas provinsi–tanggal–periode ganda dalam ledger 3 Desember. Ini bukan audit seluruh arsip WordPress.
- Keeper lama menyelesaikan siklus dengan antrean kosong pada 13.28.08 WIB; pergantian terkontrol pada 13.29.53 WIB. Keeper baru menjalankan dua siklus otomatis.

## Akar masalah terverifikasi
1. Batas lima artikel meninggalkan lima kelompok antrean pada siklus 12.47 WIB.
2. Fingerprint memasukkan identifier CAP dan waktu sent.
3. Fallback melewati provinsi yang sudah memiliki CAP/artikel CAP sehingga pembaruan laman resmi dapat terabaikan.
4. Heartbeat tidak maju saat CAP 404 belum ditandai terselesaikan walaupun fallback dan publikasi berjalan.
5. Penyimpanan lama mengandalkan rebase; log memperlihatkan push ditolak saat remote berubah.
6. Keeper berulang kali dibatalkan oleh pemulihan/push; trigger rutin kini tidak membatalkan sesi sehat.

## Solusi
- Maksimal 20 kelompok per siklus; serial, jeda request minimal satu detik, anggaran publikasi delapan menit.
- Circuit breaker 429/502/503/504/522; antrean/cooldown eksponensial disimpan, Retry-After dihormati. POST tidak diulang tanpa rekonsiliasi.
- Hash substansi mengabaikan identifier/sent/headline teknis; daftar wilayah yang dikenali dinormalisasi.
- Waktu sumber dibandingkan, laman resmi menjadi fallback; empat periode lokal WIB/WITA/WIT dan tanggal malam ditangani.
- ID, slug, tanggal terbit dan gambar dipertahankan. Perlindungan suntingan editorial dan write-ahead intent tetap aktif.
- Temporary Git index, commit berbasis remote terbaru dan rekonsiliasi JSON tiga arah; tanpa force push/rebase kode runner. Konflik identitas post gagal tertutup sambil mempertahankan state lokal.
- Keeper berinterval 600 detik dan handoff antarsiklus; watchdog GitHub hanya memulihkan sesi hilang/tidak sehat.
- Pemeriksaan, publikasi, antrean dan error sumber memiliki indikator terpisah.

## Pengujian
**191 tes lulus**, lokal dan GitHub Actions. Cakupan: 20 provinsi, CAP/website, perubahan substansi, waktu/periode, timeout POST, draft intent, suntingan manual, rate limiting, expiry/revocation, kesehatan keeper, serta integration test dua penulis Git. Tidak ada stress test produksi.

## Commit dan bukti
- [Perbaikan inti](https://github.com/Rkperdana/gempa-bumi-bmkg/commit/8c79e7ea250f7cd526c2042639ad3951ce337e85)
- [Outage dan heartbeat](https://github.com/Rkperdana/gempa-bumi-bmkg/commit/d06a1242d975aebb40c4228e44177bbae81864de)
- [Circuit breaker dan verifikasi deployment](https://github.com/Rkperdana/gempa-bumi-bmkg/commit/547e304240784e4ad353ac0e9741c6653d3c11db)
- [Verifikasi produksi berhasil dan artifact JSON](https://github.com/Rkperdana/gempa-bumi-bmkg/actions/runs/47050411510)
- [Keeper aktif](https://github.com/Rkperdana/gempa-bumi-bmkg/actions/runs/47050411386)

## Artikel baru dan pembaruan
| Jenis | ID | Provinsi | URL |
|---|---:|---|---|
| Pembaruan | 12178 | Nusa Tenggara Barat | [Artikel](https://dataloka.id/berita/12178/peringatan-dini-cuaca-nusa-tenggara-barat-3-desember-2026-siang/) |
| Pembaruan | 12190 | Gorontalo | [Artikel](https://dataloka.id/berita/12190/peringatan-dini-cuaca-gorontalo-3-desember-2026-siang/) |
| Baru | 12218 | Sulawesi Utara | [Artikel](https://dataloka.id/berita/12218/peringatan-dini-cuaca-sulawesi-utara-3-desember-2026-siang/) |
| Baru | 12220 | Kalimantan Selatan | [Artikel](https://dataloka.id/berita/12220/peringatan-dini-cuaca-kalimantan-selatan-3-desember-2026-siang/) |
| Baru | 12222 | Kalimantan Utara | [Artikel](https://dataloka.id/berita/12222/peringatan-dini-cuaca-kalimantan-utara-3-desember-2026-siang/) |
| Baru | 12224 | Sumatera Selatan | [Artikel](https://dataloka.id/berita/12224/peringatan-dini-cuaca-sumatera-selatan-3-desember-2026-siang/) |
| Baru | 12226 | Maluku Utara | [Artikel](https://dataloka.id/berita/12226/peringatan-dini-cuaca-maluku-utara-3-desember-2026-sore/) |
| Baru | 12228 | Aceh | [Artikel](https://dataloka.id/berita/12228/peringatan-dini-cuaca-aceh-3-desember-2026-siang/) |
| Baru | 12230 | Sulawesi Tengah | [Artikel](https://dataloka.id/berita/12230/peringatan-dini-cuaca-sulawesi-tengah-3-desember-2026-siang/) |
| Baru | 12232 | Jawa Timur | [Artikel](https://dataloka.id/berita/12232/peringatan-dini-cuaca-jawa-timur-3-desember-2026-siang/) |
| Baru | 12238 | Maluku | [Artikel](https://dataloka.id/berita/12238/peringatan-dini-cuaca-maluku-3-desember-2026-sore/) |
| Baru | 12240 | Riau | [Artikel](https://dataloka.id/berita/12240/peringatan-dini-cuaca-riau-3-desember-2026-siang/) |

## Audit REST terpisah
Seluruh baris berikut lulus pemeriksaan status, gambar, isi dan SEO.
| ID | URL |
|---:|---|
| 12232 | [Artikel](https://dataloka.id/berita/12232/peringatan-dini-cuaca-jawa-timur-3-desember-2026-siang/) |
| 12230 | [Artikel](https://dataloka.id/berita/12230/peringatan-dini-cuaca-sulawesi-tengah-3-desember-2026-siang/) |
| 12228 | [Artikel](https://dataloka.id/berita/12228/peringatan-dini-cuaca-aceh-3-desember-2026-siang/) |
| 12226 | [Artikel](https://dataloka.id/berita/12226/peringatan-dini-cuaca-maluku-utara-3-desember-2026-sore/) |
| 12224 | [Artikel](https://dataloka.id/berita/12224/peringatan-dini-cuaca-sumatera-selatan-3-desember-2026-siang/) |
| 12222 | [Artikel](https://dataloka.id/berita/12222/peringatan-dini-cuaca-kalimantan-utara-3-desember-2026-siang/) |
| 12220 | [Artikel](https://dataloka.id/berita/12220/peringatan-dini-cuaca-kalimantan-selatan-3-desember-2026-siang/) |
| 12218 | [Artikel](https://dataloka.id/berita/12218/peringatan-dini-cuaca-sulawesi-utara-3-desember-2026-siang/) |
| 12215 | [Artikel](https://dataloka.id/berita/12215/peringatan-dini-cuaca-kalimantan-tengah-3-desember-2026-siang/) |
| 12213 | [Artikel](https://dataloka.id/berita/12213/peringatan-dini-cuaca-kep-bangka-belitung-3-desember-2026-siang/) |
| 12199 | [Artikel](https://dataloka.id/berita/12199/peringatan-dini-cuaca-sulawesi-tenggara-3-desember-2026-siang/) |
| 12197 | [Artikel](https://dataloka.id/berita/12197/peringatan-dini-cuaca-banten-3-desember-2026-siang/) |
| 12195 | [Artikel](https://dataloka.id/berita/12195/peringatan-dini-cuaca-sulawesi-selatan-3-desember-2026-siang/) |
| 12192 | [Artikel](https://dataloka.id/berita/12192/peringatan-dini-cuaca-nusa-tenggara-timur-3-desember-2026-siang/) |
| 12190 | [Artikel](https://dataloka.id/berita/12190/peringatan-dini-cuaca-gorontalo-3-desember-2026-siang/) |
| 12188 | [Artikel](https://dataloka.id/berita/12188/peringatan-dini-cuaca-bengkulu-3-desember-2026-siang/) |
| 12186 | [Artikel](https://dataloka.id/berita/12186/peringatan-dini-cuaca-kalimantan-timur-3-desember-2026-siang/) |
| 12184 | [Artikel](https://dataloka.id/berita/12184/peringatan-dini-cuaca-jawa-timur-3-desember-2026-pagi/) |
| 12180 | [Artikel](https://dataloka.id/berita/12180/peringatan-dini-cuaca-maluku-3-desember-2026-siang/) |
| 12178 | [Artikel](https://dataloka.id/berita/12178/peringatan-dini-cuaca-nusa-tenggara-barat-3-desember-2026-siang/) |
| 12175 | [Artikel](https://dataloka.id/berita/12175/peringatan-dini-cuaca-papua-3-desember-2026-siang/) |
| 12160 | [Artikel](https://dataloka.id/berita/12160/peringatan-dini-cuaca-maluku-utara-3-desember-2026-siang/) |
| 12158 | [Artikel](https://dataloka.id/berita/12158/peringatan-dini-cuaca-kalimantan-timur-3-desember-2026-pagi/) |
| 12144 | [Artikel](https://dataloka.id/berita/12144/peringatan-dini-cuaca-kalimantan-selatan-3-desember-2026-pagi/) |
| 12139 | [Artikel](https://dataloka.id/berita/12139/peringatan-dini-cuaca-jambi-3-desember-2026-pagi/) |
| 12070 | [Artikel](https://dataloka.id/berita/12070/peringatan-dini-cuaca-banten-3-desember-2026-pagi/) |
| 12066 | [Artikel](https://dataloka.id/berita/12066/peringatan-dini-cuaca-gorontalo-3-desember-2026-pagi/) |
| 12063 | [Artikel](https://dataloka.id/berita/12063/peringatan-dini-cuaca-sumatera-barat-3-desember-2026-pagi/) |
| 12058 | [Artikel](https://dataloka.id/berita/12058/peringatan-dini-cuaca-kepulauan-riau-3-desember-2026-pagi/) |
| 12056 | [Artikel](https://dataloka.id/berita/12056/peringatan-dini-cuaca-sulawesi-tengah-3-desember-2026-pagi/) |
| 12054 | [Artikel](https://dataloka.id/berita/12054/peringatan-dini-cuaca-sumatera-utara-3-desember-2026-pagi/) |
| 12052 | [Artikel](https://dataloka.id/berita/12052/peringatan-dini-cuaca-lampung-3-desember-2026-pagi/) |
| 12050 | [Artikel](https://dataloka.id/berita/12050/peringatan-dini-cuaca-kalimantan-tengah-3-desember-2026-pagi/) |
| 12048 | [Artikel](https://dataloka.id/berita/12048/peringatan-dini-cuaca-sulawesi-tenggara-3-desember-2026-pagi/) |
| 12046 | [Artikel](https://dataloka.id/berita/12046/peringatan-dini-cuaca-kalimantan-utara-3-desember-2026-pagi/) |
| 12044 | [Artikel](https://dataloka.id/berita/12044/peringatan-dini-cuaca-sumatera-selatan-3-desember-2026-pagi/) |
| 12042 | [Artikel](https://dataloka.id/berita/12042/peringatan-dini-cuaca-kep-bangka-belitung-3-desember-2026-pagi/) |
| 12039 | [Artikel](https://dataloka.id/berita/12039/peringatan-dini-cuaca-sulawesi-utara-3-desember-2026-pagi/) |

## File diubah
- `.github/workflows/dataloka-wp-cuaca-keeper.yml`
- `.github/workflows/dataloka-wp-cuaca.yml`
- `.github/workflows/dataloka-cuaca-watchdog.yml`
- `.github/workflows/dataloka-cuaca-deploy-verify.yml`
- `.github/workflows/nowcast-conflict-audit-20261202.yml`
- `.github/workflows/recover-dataloka-pagi-20261130.yml`
- `scripts/dataloka_wp_cuaca.py`
- `scripts/save-cuaca-state.sh`
- `scripts/save_cuaca_state.py`
- `scripts/dataloka-cuaca-keeper.sh`
- `scripts/cuaca_watchdog.py`
- `scripts/verify_cuaca_deployment.py`
- `tests/test_dataloka_wp_cuaca.py`
- `tests/test_dataloka_wp_cuaca_resilience.py`
- `docs/dataloka-cuaca-nowcasting.md`
- `docs/nowcast-production-2026-12-03.md` (laporan ini)

## Kendala dan batas verifikasi
- REST publik/permalink tidak dapat dibaca dari lingkungan lokal (403/fetch error). Verifikasi berhasil melalui REST terautentikasi dari GitHub Actions; akses frontend belum terverifikasi.
- Dua siklus 10 menit telah teramati. Handoff beberapa jam kemudian dan pemulihan gangguan masa depan belum diamati langsung; logika dan tes sudah diterapkan.
- Format wilayah BMKG yang belum dikenali tetap perlu divalidasi, tidak ditebak.
- Kedaluwarsa diproses bertahap: maksimal dua anotasi per siklus setelah antrean aktif kosong.
- Cron GitHub best-effort. Tidak ada jaminan bebas gangguan permanen atau masuk Google Discover.
- Bot gempa, prakiraan kota, emas, BPS, BNPB, Pirsadata, dan CPNS tidak diubah. Workflow sinkronisasi yang sudah terpicu oleh push tetap berjalan.

## Rollback
[Titik rollback](https://github.com/Rkperdana/gempa-bumi-bmkg/tree/rollback/nowcast-before-20261203).
Pulihkan hanya kode/workflow cuaca melalui commit baru. **Jangan reset main atau memulihkan ledger lama**: pertahankan post ID, publikasi, antrean dan draft intent. Pergantian publisher dilakukan setelah siklus selesai dengan concurrency yang sama.
