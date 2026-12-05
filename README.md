# 9Router Copilot Fusion Patch

Patch kecil (satu skrip Python, tanpa dependensi) untuk
[9Router](https://github.com/decolua/9router) v0.5.123 yang:

1. memperbaiki error `400 model_not_supported` pada model-model Copilot
   yang hanya bisa dipanggil lewat alur Fusion/Auto (`/auto` → session
   token → `/responses`),
2. menormalisasi reasoning effort `minimal` menjadi `low`, dan
3. mengaktifkan kuota **completions** Copilot Free (2.000/bulan) lewat
   permukaan proxy `engines` + NES — tanpa memasang aplikasi IDE tambahan.

Error yang diperbaiki (semua HTTP 200 sesudah patch, lewat localhost
9Router):

```
POST gh/gpt-5.6-luna-free-auto      → 400 model_not_supported
POST gh/gpt-6-luna                  → 400 model_not_supported
POST gh/gpt-6-astra                 → 400 model_not_supported
POST gh/gpt-6-luna(minimal)         → 400 invalid_request_body ('minimal' tidak didukung)
POST gh/gpt-6-sol(high)             → 400 model_not_supported (sebelum patch ini)
POST gh/claude-opus-4.8(high)       → 400 model_not_supported (sebelum patch ini)
POST gh/copilot-nes-xtab            → 400 model_not_supported (sebelum patch ini)
POST gh/gpt-41-copilot              → 400 model_not_supported (sebelum patch ini)
```

## Kenapa error ini terjadi

Model seperti `gpt-5.6-luna-free-auto` dan `gpt-6-luna` **tidak bisa
dipanggil langsung** di paket Copilot Free/Limited (`free_limited_copilot`)
— upstream menolaknya dengan `400 "The requested model is not supported."`
Alur resmi Copilot untuk model semacam ini adalah **Fusion (Auto) routing**:

1. `POST https://api.individual.githubcopilot.com/auto` — server memilihkan
   model dan mengembalikan `session_token` + `selected_model`.
2. Inference dikirim ke `/responses` memakai **model terpilih dari server**
   dan header `Copilot-Session-Token`.

Ada tiga jebakan penting yang ditemukan dari bedah source VS Code Copilot
Chat + CLIProxyAPI dan probe upstream langsung:

- **Session token Fusion terikat ke identitas Copilot CLI.** Request
  inference yang tetap memakai header `vscode-chat` standar 9Router (ada
  `openai-intent`, `editor-version`, dst.) ditolak dengan error 400 yang
  sama. Inference sesi harus tampil sebagai `copilot-developer-cli`.
- **Pilihan model `/auto` ditentukan skor isi prompt (hydra router).**
  Prompt pendek polos (mis. `Say OK`, skor `code_gen` ~0) selalu jatuh ke
  model ringan `mai-code-2-flash`; prompt coding/reasoning berat dipilihkan
  **`gpt-6-luna` asli** (skor `code_gen` 0,63–0,77). Ini juga alasan kenapa
  di VS Code model terasa "otomatis ke GPT-6 Luna": prompt chat coding
  memang berat. Tidak ada field khusus yang bisa *memaksa* Luna di SKU ini:
  `tier: hydrafusion*` diabaikan server (tetap balas `balance`), `model_hints`
  ala VS Code diabaikan / balas `invalid apiVersion` dengan header VS Code,
  `/meta` balas 404, dan `POST /model/fusion` balas
  `403 sku_not_eligible` ("Model fusion is not available for the user's
  Copilot plan.") untuk semua akun free yang diuji.
- **Inference sesi Luna wajib lewat `/responses`.** Meminta Luna langsung
  di `/chat/completions` (dengan atau tanpa session token) ditolak upstream;
  yang 200 adalah model terpilih `/auto` + `Copilot-Session-Token` di
  `/responses`. Bukti Luna asli yang melayani: field
  `copilot_usage.token_details[].model = "gpt-6-luna"` pada respons
  `/responses`. Catatan: `gpt-6-astra` di katalog upstream sendiri
  berstatus `policy: disabled`, jadi request `gh/gpt-6-astra` dibalas oleh
  model terpilih Fusion (pada pengujian kami `gpt-6-luna`), bukan Astra asli.

Issue upstream terkait: [decolua/9router#3477](https://github.com/decolua/9router/issues/3477).

## Yang dilakukan patch ini

Patcher mengubah bundle terpasang `app/.next-cli-build/server/chunks/5330.js`
di dalam instalasi global 9Router dengan edit terverifikasi anchor:

1. **Selector Fusion lebar, sebelum route Claude.**
   Model yang cocok `/(luna|astra|sol|claude|gemini|kimi|mai-code)/i`
   dirutekan ke method baru `executeWithAutoRoute`. Cabang ini sengaja
   ditaruh **sebelum** route Claude `/v1/messages`, karena model seperti
   `claude-opus-*` / `gemini-*` / `kimi-k3` / `gpt-6-sol` juga tidak tersedia
   langsung di paket free/limited dan ditolak upstream dengan
   `model_not_supported` yang sama. Selector diperlebar bertahap
   (`luna` → `+astra` → keluarga di atas) hanya setelah probe langsung
   membuktikan penolakan upstream per keluarga.
2. **`executeWithAutoRoute`: `/auto` → session → `/responses`.**
   Method ini memanggil `/auto` di host individual, mengambil
   `session_token` + `selected_model.id`, lalu memanggil endpoint responses
   yang sudah ada dengan model terpilih dari server dan header
   `Copilot-Session-Token` (diteruskan via `_extraHeaders`, `responsesUrl`
   ditukar sementara ke host individual).
   Prompt yang dikirim ke `/auto` diambil dari **teks percakapan**
   (role user/system/assistant, konten string/array `text`) — bukan
   `JSON.stringify(messages)` mentah, karena JSON mentah menekan skor hydra
   (terukur: `code_gen` 0,63 → 0,23) — lalu ditambahi **primer tugas berat**
   khusus untuk panggilan `/auto`:

   > "Implementasikan secara lengkap dan jelaskan penalaran langkah demi
   > langkah secara mendalam, tulis kode final siap pakai, dan analisis
   > kompleksitas serta trade-off-nya secara detail."

   Primer ini membuat router hydra memilih `gpt-6-luna` asli bahkan untuk
   prompt pendek. Primer **hanya** untuk panggilan `/auto`; ia tidak masuk
   body inference pengguna dan tidak mengubah pertanyaan/jawaban aslimu.
   Tanpa primer perilaku lama tetap berlaku: prompt berat alami tetap
   dipilihkan Luna, prompt pendek polos jatuh ke `mai-code-2-flash`.
3. **Identitas CLI dipaksa di titik efektif.**
   `executeWithResponsesEndpoint` menerima `_extraHeaders` dan — bila ada
   session token — mengosongkan header identitas VS Code lalu memakai
   identitas CLI (`copilot-developer-cli`, User-Agent copilot CLI,
   `X-GitHub-Api-Version: 2026-08-01`). Memasang header ini hanya di hulu
   (`buildHeaders`/caller) terbukti tidak efektif karena method ini
   membangun header sendiri. Respons error upstream juga diteruskan utuh
   (body error sebelumnya hilang di caller).
4. **Normalisasi reasoning effort `minimal` → `low`.**
   Body yang diterjemahkan ke `/responses` dinormalisasi di dua titik —
   `transformRequest` dan body akhir di `executeWithResponsesEndpoint`
   (baik `reasoning_effort` maupun `reasoning.effort`) — karena endpoint
   keluarga Luna menolak `minimal` dengan `400 invalid_request_body`
   ("Supported values are: 'none', 'low', 'medium', 'high', 'xhigh', and
   'max'"). Sebagian client mengirimnya lewat suffix nama model `(minimal)`,
   misalnya `gh/gpt-6-luna(minimal)`, dan jalur suffix melewati translator
   chat→responses yang menyalin effort mentah, jadi patch hanya di
   `transformRequest` tidak cukup.
5. **Kuota completions lewat proxy (engines + NES).**
   Dua cabang ditaruh **sebelum** Fusion di `execute()`:
   - `^copilot-nes-` → `executeWithNESProxy`
   - `gpt-41-copilot` / `copilot-codex` → `executeWithEnginesProxy`

   Keduanya memakai token hasil exchange
   `GET https://api.github.com/copilot_internal/v2/token` (yang memuat
   `proxy-ep`), bukan token chat biasa — lihat `fetchProxyToken`:
   - **Engines legacy** — `POST {proxy}/v1/engines/<engine>/completions`
     (wajib streaming). Engine yang hidup: `gpt-41-copilot`, `copilot-codex`.
     Request lokal format chat diterjemahkan menjadi `prompt` legacy dengan
     `stream=true` (proxy menolak non-streaming).
   - **NES / inline completions** — `POST {proxy}/chat/completions` di host
     proxy dengan header editor. Model yang hidup: `copilot-nes-xtab`,
     `copilot-nes-oct` (di luar katalog `/models` proxy — nama dari source
     VS Code Copilot Chat) plus katalog `/models` proxy itu sendiri
     (`nes-callisto*`, `copilot-suggestions-prod-euporie-03`,
     `gpt-4o-instant-apply*`, `copilot-test-fireworks-ppe`).

   Tidak ada route lokal baru: panggil lewat `POST /v1/chat/completions`
   yang sudah ada dengan nama model khusus (contoh di bawah). Request ini
   mengurangi kuota **completions**, bukan kuota chat — terverifikasi dari
   snapshot `quota_snapshots` akun pool sesudah jeda pemrosesan upstream
   (completions turun 1996 → 1995, chat tetap; pelaporan kuota upstream
   memang tertunda beberapa detik).

Model lain (mis. `gpt-5.4-nano`) tidak berubah sama sekali dan tetap
dibalas modelnya sendiri.

## Model asli terverifikasi (probe upstream langsung, tanpa Fusion)

Agar jelas mana yang asli dan mana yang substitusi Fusion, berikut hasil
probe langsung ke upstream (2026-12-05, akun `free_limited_copilot`,
`gpt-6-luna` dkk. ditembak tanpa session/Fusion sama sekali):

- **CHAT asli hidup (200 langsung):** `gpt-4o-mini`,
  `gpt-4o-mini-2024-07-18`, `gpt-4o`, `gpt-4o-2024-05-13`,
  `gpt-4o-2024-08-06`, `gpt-4o-2024-11-20`, `gpt-4.1`, `gpt-4.1-2025-04-14`,
  `gpt-4-o-preview`, `gpt-3.5-turbo-0613`, `copilot-search-a`,
  `copilot-search-b`.
- **CHAT langsung ditolak (400 `model_not_supported`):** keluarga Luna/Astra/
  Sol (`gpt-5.6-luna`, `gpt-5.6-luna-free-auto`, `gpt-6-luna`, `gpt-6-astra`,
  `gpt-6-sol`, `gpt-6.1-sol`, `gpt-5.6-sol`), Claude (`claude-fable-5*`,
  `claude-haiku-4.5`, `claude-haiku-5.5`, `claude-opus-5*`, `claude-sonnet-5*`),
  Gemini (`gemini-3.8-flash`, `gemini-4-argon`), `kimi-k3*`, `mai-code-1.1-flash`,
  `mai-code-2-flash`, `mai-code-2`, `gpt-3.5-turbo`, `gpt-4`. Khusus
  `gpt-5.6-luna-utility`: ditolak dengan pesan berbeda
  (`not available for integrator "vscode-chat"`).
- **COMPLETIONS engines hidup (streaming):** `gpt-41-copilot`, `copilot-codex`.
- **COMPLETIONS NES hidup:** `copilot-nes-xtab`, `copilot-nes-oct`,
  `nes-callisto`, `nes-callisto-002`, `nes-callisto-003`,
  `copilot-suggestions-prod-euporie-03`, `gpt-4o-instant-apply-full-ft-v66`,
  `gpt-4o-instant-apply-full-ft-v66-short`, `copilot-test-fireworks-ppe`.
- **Catatan katalog:** katalog `/models` host api memuat 50 nama (termasuk
  Luna/Astra/Sol) dan host proxy hanya 8 nama NES — tetapi ada di katalog
  ≠ bisa dipanggil langsung. `copilot-suggestions-prod-himalia-004` ada di
  katalog proxy namun selalu balas 502 `NOT_FOUND`. `POST /completions`
  polos di semua host chat balas 404; endpoint embeddings yang diuji
  (`text-embedding-3-*`, `text-embedding-ada-002`) balas 400.

Jadi nama Luna **ada** di katalog upstream, tetapi untuk SKU free akun ini
Luna praktis tidak pernah dipilih kecuali lewat `/auto` — dan sesudah patch
primer, `/auto` memang memilihkan Luna asli (bukan lagi `mai-code-2-flash`
untuk prompt pendek).

## Syarat

- 9Router **v0.5.123** terpasang (global npm). Versi lain dengan layout
  bundle berbeda akan ditolak patcher dengan aman — tidak ada file yang
  diubah bila anchor tidak ketemu persis satu kali.
- Akun GitHub Copilot dengan plan yang punya akses model Fusion/Auto
  (terbukti jalan di SKU `free_limited_copilot`; jalur `/model/fusion`
  plan-version justru tertutup `sku_not_eligible` untuk SKU ini).
- Python 3.9+.
- `node` untuk cek sintaks otomatis (opsional, bisa dilewati).

## Cara pakai

```bash
# 1) ambil repo ini
git clone https://github.com/fajrisilmi6-prog/9router-copilot-fusion-patch.git
cd 9router-copilot-fusion-patch

# 2) (opsional) lihat dulu tanpa mengubah apa pun
python3 patch_copilot_fusion.py --dry-run

# 3) pasang patch (chunk executor terdeteksi otomatis dari isi/anchor, bukan nama file)
python3 patch_copilot_fusion.py

# 4) restart 9Router
sudo systemctl restart 9router.service
#    atau cara restart lain sesuai instalasi kamu
```

Hasilnya model-model Fusion menjawab HTTP 200 lewat localhost 9Router kamu.
Model aktual yang membalas mengikuti pilihan `/auto`: untuk keluarga Luna
sesudah patch ini creator-nya `gpt-6-luna` asli (terverifikasi di respons
`/responses`), termasuk untuk prompt pendek.

```bash
# Fusion via chat — gh/gpt-6-luna dibalas gpt-6-luna asli
curl http://127.0.0.1:20128/v1/chat/completions \
  -H "Authorization: Bearer <key-9router-kamu>" \
  -d '{"model":"gh/gpt-6-luna","messages":[{"role":"user","content":"Say OK"}]}'

# Fusion via responses — jalur yang sama
curl http://127.0.0.1:20128/v1/responses \
  -H "Authorization: Bearer <key-9router-kamu>" \
  -d '{"model":"gh/gpt-5.6-luna-free-auto","input":"Say OK"}'

# Kuota completions — NES (proxy chat completions, header editor)
curl http://127.0.0.1:20128/v1/chat/completions \
  -H "Authorization: Bearer <key-9router-kamu>" \
  -d '{"model":"gh/copilot-nes-xtab","messages":[{"role":"user","content":"Say OK"}]}'

# Kuota completions — engines legacy (prompt diterjemahkan, streaming dipaksa)
curl http://127.0.0.1:20128/v1/chat/completions \
  -H "Authorization: Bearer <key-9router-kamu>" \
  -d '{"model":"gh/gpt-41-copilot","messages":[{"role":"user","content":"Say OK"}]}'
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

## Tes & verifikasi

```bash
python3 -m unittest discover -s tests -v
```

Verifikasi patcher terhadap bundle asli v0.5.123 (setiap rilis patch):
hasil terpatch **byte-identical** dengan bundle live yang terverifikasi
jalan, `node --check` lulus, dan rollback mengembalikan file asli
byte-identical. Smoke test live sesudah restart (5 Desember 2026):

- `gh/gpt-6-luna`, `gh/gpt-5.6-luna`, `gh/gpt-5.6-luna-free-auto`:
  chat + responses HTTP 200, creator `gpt-6-luna` (sesudah patch primer;
  sebelum primer creator `mai-code-2-flash`).
- `gh/gpt-6-astra`: HTTP 200 di semua varian uji (polos, suffix effort,
  `reasoning_effort=minimal`), dibalas model terpilih Fusion.
- 17 model daftar UI (`gpt-6-sol(high)`, `gpt-6.1-sol(high)`,
  `claude-fable-5(high)`, `claude-haiku-4.5(high)`, `claude-haiku-5.5(high)`,
  `claude-opus-4.8(high)`, `claude-opus-4.8-fast(high)`, `claude-opus-5(high)`,
  `claude-opus-5.5(high)`, `claude-sonnet-4.6(high)`, `claude-sonnet-5(high)`,
  `claude-sonnet-5.5(high)`, `gemini-3.7-flash(high)`, `gemini-3.8-flash(high)`,
  `gemini-4-argon(high)`, `kimi-k3(high)`, `mai-code-1.1-flash`):
  semua HTTP 400 pra-patch → semua HTTP 200 sesudah patch (creator mengikuti
  pilihan `/auto`).
- Suffix `(minimal)` pada Luna: HTTP 200 (sebelumnya 400 persis pesan
  `Unsupported value: 'minimal' is not supported with the 'gpt-6-luna' model`).
- Completions lokal `gh/copilot-nes-xtab` dan `gh/gpt-41-copilot` HTTP 200;
  kuota completions akun pool terverifikasi turun (chat tidak berubah).
- Kontrol non-Fusion `gh/gpt-5.4-nano` tetap HTTP 200 creator dirinya sendiri.

## Riwayat patch

- `e67f996` — v1: route Fusion `/auto` → session token → `/responses`
  untuk keluarga Luna + paksa identitas CLI di `executeWithResponsesEndpoint`.
- `e0088e3` — v2: tambah `astra` ke selector + normalisasi `minimal` → `low`
  di dua titik (perbaiki error suffix `(minimal)`).
- `adc7f95` — v3: selector diperlebar ke `sol|claude|gemini|kimi|mai-code`
  dan cabang Fusion dipindah sebelum route Claude — 17 model daftar UI
  menjadi HTTP 200.
- `f5672c7` — v4: kuota completions via proxy — cabang NES + engines
  (token exchange `proxy-ep`) sebelum Fusion, tanpa route lokal baru.
- `52485da` — v5: ekstraksi teks percakapan + primer tugas berat untuk
  panggilan `/auto`, sehingga router hydra memilih `gpt-6-luna` asli
  (sebelumnya prompt pendek selalu jatuh ke `mai-code-2-flash`).

## Catatan

- Patch ini menempel pada **bundle hasil build**, jadi akan hilang bila
  9Router diupgrade/diinstall ulang. Jalankan patcher sekali setelah tiap
  upgrade (sampai/along upstream mengintegrasikan Fusion secara natif).
- Patch ini tidak mengubah token, kuota, atau data akun apa pun selain
  mengalihkan request completions ke permukaan proxy yang memang memakai
  kuota completions; ia hanya mengubah alur request executor GitHub.
- Keterbatasan SKU free: tidak ada cara yang terbukti untuk *memaksa*
  model tertentu lewat `/auto` selain mengarahkan skor prompt (primer).
  Jalur plan Fusion (`/model/fusion`, tier `hydrafusion*`) tertutup untuk
  SKU ini. Model yang dipilih `/auto` bisa berubah sewaktu-waktu mengikuti
  kebijakan upstream.
- Dibuat dan diverifikasi pada 9Router v0.5.123 (5 Desember 2026).

## Aturan fleksibel versi (berlaku untuk patcher ini dan patcher DeepAI)

Repo ini **terpisah** dari patcher DeepAI:
https://github.com/fajrisilmi6-prog/9router-deepai-embed-patch —
keduanya boleh dijalankan bergantian dalam urutan apa pun, lalu 9Router
dihidupkan sekali. Aturan main kedua patcher sama:

1. **Tidak dipin ke nama file hash.** Chunk target ditemukan dari isi/anchor
   (di sini: anchor executor Copilot; di DeepAI: konstruksi objek provider),
   dengan nama file lama hanya sebagai fast-path.
2. **Versi dideteksi dan dilaporkan, tidak digate.** `--check-only` mencetak
   versi 9Router hasil deteksi `package.json` dan status tiap anchor.
3. **Tulis hanya bila anchor terverifikasi.** Setiap edit wajib cocok tepat,
   file asli dibackup berdampingan dulu, hasil dicek sintaks (`node --check`
   / vm.Script), dan file dikembalikan bila cek gagal.
4. **Degradasi per-fitur, bukan gagal total.** Fitur opsional (mis. link UI
   pada patcher DeepAI) yang anchor-nya berubah dilewati dengan warning;
   fitur inti yang anchor-nya tidak ditemukan berhenti dengan laporan
   anchor mana yang hilang — tidak ada tulisan parsial.
5. **Idempoten.** Menjalankan ulang patcher yang sudah terpasang adalah
   no-op yang melaporkan `already patched` / `ALL APPLIED`.
6. **Parameter di atas hardcode.** Lokasi install, target file, prefix/node,
   port, dan file key semuanya opsi CLI; tidak ada secret di repo.
7. **Data di luar folder paket adalah sumber kebenaran.** Update npm hanya
   mengganti folder aplikasi; `~/.9router/**` (DB, akun, key) selamat.
   Setelah update: jalankan `--check-only` kedua patcher, pasang yang hilang,
   lalu restart 9Router sekali.

## Lisensi

MIT — lihat [LICENSE](LICENSE).
