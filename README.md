# 9Router Copilot Fusion Patch

Patch kecil (satu skrip Python, tanpa dependensi) yang memperbaiki error
GitHub Copilot berikut di [9Router](https://github.com/decolua/9router)
v0.5.123:

```
POST gh/gpt-5.6-luna-free-auto      → 400 model_not_supported
POST gh/gpt-6-luna                 → 400 model_not_supported
POST gh/gpt-6-astra                → 400 model_not_supported
POST gh/gpt-6-luna(minimal)        → 400 invalid_request_body ('minimal' tidak didukung)
POST gh/claude-opus-4.8(high)      → 400 model_not_supported (sebelum patch ini)
POST gh/gpt-6-sol(high)            → 400 model_not_supported (sebelum patch ini)
```

## Kenapa error ini terjadi

Model-model seperti `gpt-5.6-luna-free-auto` dan `gpt-6-luna` **tidak bisa
dipanggil langsung** di paket Copilot Free/Limited — upstream menolaknya
dengan `400 "The requested model is not supported."` Alur resmi Copilot
untuk model semacam ini adalah **Fusion (Auto) routing**:

1. `POST https://api.individual.githubcopilot.com/auto` — server memilihkan
   model dan mengembalikan `session_token` + `selected_model`.
2. Inference dikirim ke `/responses` memakai **model terpilih dari server**
   dan header `Copilot-Session-Token`.

Ada satu jebakan kedua: session token Fusion itu terikat ke identitas
Copilot CLI. Request inference yang tetap memakai header `vscode-chat`
standar 9Router (ada `openai-intent`, `editor-version`, dst.) akan ditolak
dengan error 400 yang sama. Karena itu request inference harus tampil
sebagai `copilot-developer-cli`.

Issue upstream terkait: [decolua/9router#3477](https://github.com/decolua/9router/issues/3477).

## Yang dilakukan patch ini

Patcher mengubah bundle terpasang `app/.next-cli-build/server/chunks/5330.js`
di dalam instalasi global 9Router dengan tiga edit terverifikasi anchor:

1. Model yang cocok `/(luna|astra|sol|claude|gemini|kimi|mai-code)/i`
   dirutekan ke method baru `executeWithAutoRoute` — cabang Fusion ini
   sengaja ditaruh **sebelum** route Claude `/v1/messages`, karena
   model-model seperti `claude-opus-*` / `gemini-*` / `kimi-k3` /
   `gpt-6-sol` juga tidak tersedia langsung di paket free/limited dan
   ditolak upstream dengan `model_not_supported` yang sama. Nama model
   apa pun yang cocok pola di atas akan dibalas model terpilih Fusion
   (`mai-code-2-flash` pada pengujian kami), bukan model aslinya.
2. `executeWithAutoRoute` memanggil `/auto` di host individual, mengambil
   `session_token` + `selected_model.id`, lalu memanggil endpoint responses
   yang sudah ada dengan model terpilih dan header session. Prompt yang
   dikirim ke `/auto` diambil dari teks percakapan (bukan JSON mentah) dan
   ditambahi primer tugas berat — router hydra memilih model berdasarkan
   skor isi prompt: prompt pendek polos selalu jatuh ke model ringan,
   sedangkan prompt coding/reasoning berat dipilihkan `gpt-6-luna` asli
   (terbukti di `copilot_usage` respons `/responses`). Primer itu hanya
   untuk panggilan `/auto`, tidak masuk body inference kamu.
3. `executeWithResponsesEndpoint` menerima `_extraHeaders` dan — bila ada
   session token — mengosongkan header identitas VS Code lalu memakai
   identitas CLI (`copilot-developer-cli`, User-Agent copilot CLI,
   `X-GitHub-Api-Version: 2026-08-01`).

Model lain (mis. `gpt-5.4-nano`) tidak berubah sama sekali, dan respons
upstream saat ini juga ikut diteruskan utuh (sebelumnya body error hilang
di caller).

Body yang diterjemahkan ke `/responses` juga dinormalisasi effort-nya:
nilai `minimal` diubah menjadi `low` (baik `reasoning_effort` maupun
`reasoning.effort`), karena endpoint keluarga Luna menolak `minimal`
dengan `400 invalid_request_body` — sebagian client mengirimnya lewat
suffix nama model `(minimal)`, misalnya `gh/gpt-6-luna(minimal)`.

Selain Fusion chat, patch ini juga mengaktifkan **quota completions**
(2.000/bulan di Copilot Free) tanpa memasang aplikasi IDE tambahan.
Dua permukaan proxy upstream yang hidup untuk itu:

- **Engines legacy** — `POST {proxy}/v1/engines/<engine>/completions`
  (wajib streaming). Engine yang hidup: `gpt-41-copilot`, `copilot-codex`.
- **NES / inline completions** — `POST {proxy}/chat/completions` di host
  proxy dengan header editor. Model yang hidup: `copilot-nes-xtab`,
  `copilot-nes-oct` (di luar katalog `/models` proxy — nama dari source
  VS Code Copilot Chat) plus katalog `/models` proxy itu sendiri
  (`nes-callisto*`, `copilot-suggestions-prod-euporie-03`,
  `gpt-4o-instant-apply*`, `copilot-test-fireworks-ppe`).

Keduanya butuh token hasil exchange
`GET https://api.github.com/copilot_internal/v2/token` (yang memuat
`proxy-ep`), bukan token chat biasa. Di 9Router cukup panggil lewat
route yang sudah ada — tidak ada route lokal baru:

```bash
curl http://127.0.0.1:20128/v1/chat/completions \
  -H "Authorization: Bearer <key-9...amu>" \
  -d '{"model":"gh/copilot-nes-xtab","messages":[{"role":"user","content":"Say OK"}]}'
curl http://127.0.0.1:20128/v1/chat/completions \
  -H "Authorization: Bearer <key-9...amu>" \
  -d '{"model":"gh/gpt-41-copilot","messages":[{"role":"user","content":"Say OK"}]}'
```

Untuk engines, request lokal format chat diterjemahkan menjadi
`prompt` legacy dengan `stream=true` (proxy menolak non-streaming).
Request ini mengurangi kuota **completions**, bukan kuota chat —
terverifikasi dari snapshot `quota_snapshots` akun pool sesudah jeda
pemrosesan upstream (completions turun, chat tetap).

## Syarat

- 9Router **v0.5.123** terpasang (global npm). Versi lain dengan layout
  bundle berbeda akan ditolak patcher dengan aman — tidak ada file yang
  diubah bila anchor tidak ketemu persis satu kali.
- Akun GitHub Copilot dengan plan yang punya akses model Fusion/Auto
  (terbukti jalan di SKU `free_limited_copilot`).
- Python 3.9+.
- `node` untuk cek sintaks otomatis (opsional, bisa dilewati).

## Cara pakai

```bash
# 1) ambil repo ini
git clone https://github.com/fajrisilmi6-prog/9router-copilot-fusion-patch.git
cd 9router-copilot-fusion-patch

# 2) (opsional) lihat dulu tanpa mengubah apa pun
python3 patch_copilot_fusion.py --dry-run

# 3) pasang patch (target 5330.js terdeteksi otomatis dari instalasi npm global)
python3 patch_copilot_fusion.py

# 4) restart 9Router
sudo systemctl restart 9router.service
#    atau cara restart lain sesuai instalasi kamu
```

Hasilnya, kedua model ini menjawab HTTP 200 lewat localhost 9Router kamu
(model aktual yang membalas adalah model terpilih server, di pengujian kami
`mai-code-2-flash`):

```bash
curl http://127.0.0.1:20128/v1/chat/completions \
  -H "Authorization: Bearer <key-9router-kamu>" \
  -d '{"model":"gh/gpt-5.6-luna-free-auto","messages":[{"role":"user","content":"Say OK"}]}'
```

## Rollback

Patcher selalu membuat backup berdampingan, misalnya
`5330.js.bak-fusion-20261205-151102`. Untuk mengembalikan:

```bash
python3 patch_copilot_fusion.py --restore path/ke/5330.js.bak-fusion-*
# lalu restart 9Router lagi
```

Menjalankan patcher dua kali juga aman — run kedua melaporkan
`already patched` dan tidak mengubah apa pun.

## Tes

```bash
python3 -m unittest discover -s tests -v
```

## Catatan

- Patch ini menempel pada **bundle hasil build**, jadi akan hilang bila
  9Router diupgrade/diinstall ulang. Jalankan patcher sekali setelah tiap
  upgrade (sampai/along upstream mengintegrasikan Fusion secara natif).
- Patch ini tidak mengubah token, kuota, atau data akun apa pun; ia hanya
  mengubah alur request executor GitHub.
- Dibuat dan diverifikasi pada 9Router v0.5.123 (5 Desember 2026).

## Lisensi

MIT — lihat [LICENSE](LICENSE).
