# Menangkap AI agent yang manggil tool yang sama berkali-kali

**Level:** Intermediate

*English: [README.md](README.md)*

Agent yang terus-terusan manggil tool yang sama itu tidak crash. Waktu saya bikin agent skrip yang nanya order yang sama delapan kali, hasilnya tetap `stop_reason=end_turn`, sama persis dengan request yang cuma butuh satu kali cek, dan bedanya baru kelihatan waktu saya buka trace-nya. Di workshop ini kamu kirim trace dari agent Strands kecil ke CloudWatch di akun AWS kamu sendiri, cari request yang muter-muter, pasang alarm, lalu hentikan loop-nya dari kode.

Waktunya sekitar 90 menit. Asumsinya kamu sudah pernah pakai console AWS dan terminal. Semuanya jalan di AWS CloudShell, jadi tidak perlu install apa-apa di laptop.

## Yang perlu disiapkan

- Akun AWS sendiri (pribadi atau sandbox) yang bisa bikin stack CloudFormation dan ubah setting X-Ray. Paling gampang pakai user admin.
- Region **Asia Pacific (Singapore), ap-southeast-1**. Semua lab pakai Region ini saja.
- Amazon Bedrock tidak wajib. Lab pertama pakai Amazon Nova Lite. Kalau Bedrock di akun kamu tidak jalan, `AGENT_MODEL=script` mengganti model dengan model "skrip" yang tidak butuh apa-apa.

## Biayanya

Hampir nol, asal kamu bersih-bersih di akhir. Satu workshop cuma mengirim beberapa ratus span, jauh di bawah 1 MB. Di halaman harga AWS, span ingestion $0,35 per GB (US East), akun baru dapat 100 GB data Application Signals gratis selama 3 bulan pertama, dan 1% span di-index gratis. Yang manggil Nova Lite cuma skenario `normal`, beberapa ribu token per run, jadi biayanya pecahan sen. Custom metric dan dua alarm-nya masih masuk free tier (masing-masing 10), dan di luar itu ditagih per jam. Logs Insights ditagih per GB yang di-scan, dan di sini cuma kilobyte.

Dua hal yang perlu diperhatikan: Transaction Search itu setting **satu akun** (dijelaskan di Lab 0), dan log group `aws/spans` tetap ada sampai kamu hapus sendiri (Lab 7).

## Lab 0: Persiapan (15 menit)

**Tujuan:** kode sudah ada di CloudShell, Transaction Search nyala, stack CloudFormation sudah ter-deploy.

Buka console AWS, ganti Region ke Singapore, lalu klik ikon CloudShell di bagian atas. Habis itu:

```bash
pip3 install --user uv
export PATH="$HOME/.local/bin:$PATH"
git clone https://github.com/suhriar/agent-tracing-workshop.git agent-workshop && cd agent-workshop
source workshop.env
uv sync
uv run pytest -q
```

`uv sync` men-download Python 3.12 dan package-nya (sekitar 100 MB). `pytest` menjalankan agent dengan model skrip dan mengecek hasilnya tanpa memanggil AWS sama sekali. Hasilnya harus `10 passed`.

Sekarang nyalakan Transaction Search. Tanpa ini, span yang dikirim ke endpoint OTLP X-Ray tidak punya tempat tujuan.

```bash
./scripts/enable-transaction-search.sh
```

Script ini menyimpan setting kamu yang sekarang dulu, supaya di Lab 7 bisa dikembalikan. Kalau di akun kamu Transaction Search sudah nyala, script-nya tidak mengubah apa-apa. Perlu diingat, setting ini berlaku untuk seluruh akun di Region ini: service lain di akun yang sama yang kirim trace ke X-Ray juga akan ikut masuk ke `aws/spans`. Di akun pribadi tidak masalah. Kalau sandbox-nya dipakai bareng, tanya dulu. Status-nya akan `PENDING` beberapa saat, dan menurut AWS bisa sampai 10 menit sebelum span bisa dicari. Makanya ini dikerjakan paling awal.

Lalu deploy stack-nya. Isi email kamu kalau mau dapat notifikasi alarm lewat email (nanti ada email konfirmasi dari SNS, klik link-nya):

```bash
aws cloudformation deploy --stack-name agent-workshop \
  --template-file infra/template.yaml \
  --parameter-overrides NotificationEmail=kamu@example.com
```

Isinya satu SNS topic, satu alarm, dan tiga saved query Logs Insights. Detailnya ada di `infra/template.yaml`.

## Lab 1: Satu request normal (12 menit)

**Tujuan:** menemukan trace dari satu request dan membaca susunan span-nya.

```bash
uv run agent_run.py normal
```

Output-nya kira-kira begini (trace id kamu pasti beda):

```text
normal: session=demo-normal model=apac.amazon.nova-lite-v1:0 stop_reason=end_turn tool_calls=1
trace id: 4bf92f3577b34da6a3ce929d0e0e4736  (X-Ray format: 1-4bf92f35-77b34da6a3ce929d0e0e4736)
```

Agent-nya nanya ke Nova Lite di mana order A-1, Nova Lite manggil tool `lookup_order`, dan tool-nya jawab "pending". Model sungguhan kadang manggil tool-nya lebih dari sekali. Itu wajar, dan justru itu bahasan lab berikutnya.

Kalau Bedrock kasih error `AccessDeniedException` atau error soal Region, jalankan `export AGENT_MODEL=script` lalu coba lagi. Lab-lab berikutnya tidak butuh Bedrock.

**Yang dilihat:** di console CloudWatch, buka **Application Signals** > **Transaction Search**. Filter `session.id = demo-normal` (atau tempel trace id-nya), lalu buka trace-nya. Pertama kali biasanya perlu tunggu satu-dua menit.

Susunannya kira-kira begini:

```text
handle_request                      <- span buatan saya yang membungkus request
└─ invoke_agent order-agent
   ├─ execute_event_loop_cycle      <- satu per putaran agent
   │  ├─ chat                       <- panggilan ke model
   │  └─ execute_tool lookup_order  <- panggilan ke tool
   └─ execute_event_loop_cycle
      └─ chat                       <- model menulis jawabannya
```

Klik `execute_tool lookup_order` dan lihat attribute-nya. `gen_ai.operation.name` isinya `execute_tool`, dan `gen_ai.tool.call.arguments` isinya semacam `hmac:421588f9c45ec36b`, bukan `{"order_id": "A-1"}`. Kenapa begitu, nanti di Lab 6.

**Intinya:** setiap panggilan tool punya span sendiri, jadi menghitung panggilan tool sama dengan menghitung span di satu trace. Cocokkan pakai `gen_ai.operation.name`, jangan pakai nama span. Dokumentasi Strands menyebut span putarannya `execute_agent_loop_cycle`, padahal Strands 1.70.0 menamainya `execute_event_loop_cycle`.

## Lab 2: Agent yang muter-muter (10 menit)

**Tujuan:** melihat loop di trace, padahal agent-nya sendiri bilang semua baik-baik saja.

```bash
uv run agent_run.py loop
uv run agent_run.py wide
```

```text
loop: session=demo-loop model=script stop_reason=end_turn tool_calls=8
wide: session=demo-wide model=script stop_reason=end_turn tool_calls=7
```

Dua skenario ini selalu pakai model skrip, walaupun Bedrock kamu jalan. Model sungguhan cuma kadang-kadang nge-loop, dan di workshop kita tidak bisa nunggu itu terjadi. Jadi `loop` itu skrip yang nanya order A-1 delapan kali, dan dapat jawaban "pending" terus. `wide` mencari tujuh order yang berbeda-beda.

**Yang dilihat:** trace `demo-loop` di Transaction Search. Isinya 28 span: 9 putaran, 9 `chat`, dan 8 `execute_tool lookup_order`. Buka beberapa span tool-nya, nilai `gen_ai.tool.call.arguments`-nya sama semua. Di `demo-wide`, ketujuh nilainya beda-beda.

**Intinya:** `stop_reason=end_turn` muncul untuk 1 panggilan tool, untuk 8 panggilan yang sama persis, dan untuk 7 panggilan yang berbeda. Kalau yang kamu log cuma hasil akhirnya, ketiganya kelihatan sama.

## Lab 3: Mencari loop dengan Logs Insights (15 menit)

**Tujuan:** menghitung panggilan tool per trace dari semua span di `aws/spans`.

Dengan Transaction Search, setiap span jadi satu log event di log group `aws/spans`. Lihat dulu satu, supaya tahu nama field yang dipakai CloudWatch:

```bash
uv run detect.py --raw
```

Yang keluar adalah span dalam bentuk JSON, dengan attribute dari Lab 1 di bawah `attributes`. Query di bawah mengandalkan bentuk itu. Kalau punya kamu kelihatan beda, kasih tahu pembicara, lalu sesuaikan nama field di folder `queries/`.

**Yang dilihat:** di console CloudWatch, buka **Logs** > **Logs Insights**. Buka **Saved queries**, jalankan `agent-workshop/1-tool-calls-per-trace`, lalu `agent-workshop/2-repeated-tool-calls` (log group `aws/spans`, 30 menit terakhir). Query kedua isinya:

```text
filter `attributes.gen_ai.operation.name` = "execute_tool"
| stats count(*) as calls by traceId, `attributes.gen_ai.tool.name`, `attributes.gen_ai.tool.call.arguments`
| sort calls desc
| limit 20
```

Trace `loop` ada di paling atas dengan angka 8. Trace `wide` muncul sebagai 7 baris yang masing-masing 1, soalnya argumennya beda semua.

Pengecekan yang sama dalam bentuk script, dengan batas: lebih dari 5 panggilan tool, atau panggilan yang sama 3 kali.

```bash
uv run detect.py
```

```text
ok   trace=ef31af93 session=demo-normal tools=1
FLAG trace=2e3107cf session=demo-loop tools=8 8 tool calls > 5; lookup_order called 8x with identical arguments
FLAG trace=7b8a5ac6 session=demo-wide tools=7 7 tool calls > 5
```

**Intinya:** loop itu pola yang tersebar di banyak span dalam satu trace. Satu log event cuma satu span, jadi perlu sesuatu yang mengelompokkan per `traceId`: query Logs Insights, atau script yang menjalankan query itu. Angka 5 dan 3 itu saya pilih tanpa mikir panjang, soalnya request normal di sini cuma manggil tool sekali. Tentukan angkamu sendiri dari bentuk request normal di sistemmu.

## Lab 4: Pasang alarm (10 menit)

**Tujuan:** dapat kabar kalau ada request yang loop, tanpa harus buka console.

```bash
uv run detect.py --publish
```

Perintah ini mengirim jumlah request yang ditandai ke metric `AgentWorkshop/FlaggedRequests`. **Yang dilihat:** CloudWatch > **Alarms** > `agent-workshop-flagged-requests`. Dalam beberapa menit status-nya jadi **In alarm**, dan kalau tadi kamu sudah konfirmasi langganan SNS, email-nya masuk. Kalau kamu publish lagi tanpa loop baru di rentang waktunya (`--minutes 1`), alarm-nya balik ke OK.

Detector ini cuma tahu kalau ada yang menjalankannya. Di production kamu jalankan secara terjadwal, misalnya dari Lambda function tiap 5 menit.

Ada cara kedua yang tidak butuh detector. `agent_run.py` menulis jumlah panggilan tool di span `handle_request` miliknya sebagai `agent_tool_calls`. Namanya sengaja tanpa titik, supaya bisa dibaca metric filter. Metric filter di `aws/spans` bisa langsung mengubah angka itu jadi metric. Deploy ulang stack-nya dengan filter dinyalakan, lalu jalankan loop sekali lagi:

```bash
aws cloudformation deploy --stack-name agent-workshop \
  --template-file infra/template.yaml \
  --parameter-overrides NotificationEmail=kamu@example.com SpansLogGroupExists=true
uv run agent_run.py loop
```

Perhatikan alarm `agent-workshop-tool-calls` dan metric `AgentWorkshop/ToolCallsPerRequest`.

**Intinya:** metric filter membaca satu log event dalam satu waktu, jadi dia tidak bisa menghitung span per trace. Di sini bisa jalan cuma karena jumlahnya sudah ditaruh di satu span oleh kode yang memang tahu angkanya.

## Lab 5: Hentikan dari kode (8 menit)

**Tujuan:** membatasi berapa putaran yang boleh dijalankan agent.

`Agent` Strands biasa tidak punya batas putaran, makanya loop tadi bisa sampai delapan kali. Batasnya dikasih di setiap panggilan:

```python
limits = {"turns": turns} if turns else None
result = agent(PROMPT, limits=limits)
```

```bash
uv run agent_run.py loop --turns 4 --tag limit
```

```text
loop: session=demo-loop-limit model=script stop_reason=limit_turns tool_calls=4
```

**Yang dilihat:** trace `demo-loop-limit`. Dia berhenti setelah 4 panggilan tool. Klik `invoke_agent order-agent`: status-nya OK, bukan error. Lalu klik `handle_request`: `agent_stop_reason` isinya `limit_turns`. Attribute ini ada karena `agent_run.py` yang menulisnya. Kalau tidak ditulis, tidak ada satu pun bagian trace yang bilang batasnya kena. `uv run detect.py` tetap menandai trace ini, soalnya 4 panggilan yang sama sudah lewat batas pengulangan 3.

**Intinya:** yang benar-benar menghentikan loop itu limit-nya. Trace dan alarm cuma memberi tahu bahwa itu sudah terjadi.

## Lab 6: Apa saja yang ikut terkirim di span (15 menit)

**Tujuan:** melihat data apa yang keluar dari kode kamu, dan bagaimana redaction bisa bikin detector salah.

Prompt-nya berisi alamat email karangan, `budi@example.com`. Strands mencatat prompt, jawaban, dan argumen tool di span, dan tempatnya tergantung `OTEL_SEMCONV_STABILITY_OPT_IN`. Di workshop ini, `redact.py` membersihkan setiap span sebelum dikirim: argumen tool diganti HMAC, prompt, jawaban, dan hasil tool dihapus, dan span event yang namanya `gen_ai.*` dibuang. Di sini tidak ada collector di tengah, jadi cuma di situ tempatnya.

**6a. Tanpa apa-apa.** Matikan opt-in dan redaction-nya:

```bash
OTEL_SEMCONV_STABILITY_OPT_IN= REDACT=off AGENT_MODEL=script uv run agent_run.py normal --tag leak
```

Jalankan saved query `agent-workshop/3-find-the-email`. Email-nya ketemu. Secara default Strands menulis prompt dan argumen tool ke span event, dan semuanya terkirim ke CloudWatch apa adanya.

**6b. Redaction nyala, opt-in mati.**

```bash
OTEL_SEMCONV_STABILITY_OPT_IN= uv run agent_run.py loop --tag no-opt-in
uv run detect.py --minutes 5
```

Kali ini email-nya tidak ada, karena `redact.py` membuang event-nya. Tapi detector sekarang bilang `arguments not readable; repeat check skipped` untuk trace ini. Ternyata argumennya juga ada di event yang dibuang tadi. Dengan `gen_ai_span_attributes_only` (sudah diset di `workshop.env`), Strands menaruhnya di span attribute, jadi bisa di-hash, tidak perlu dibuang.

**6c. Redaction bawaan Strands, lalu di-hash.** Strands bisa redact sendiri lewat nilai ketiga di variabel yang sama. Hasilnya, semua argumen tool jadi string `[REDACTED]`. `HASH_EVERYTHING=1` bikin `redact.py` ikut meng-hash string itu seperti nilai lain:

```bash
OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental,gen_ai_span_attributes_only,gen_ai_unredacted_attributes= \
  HASH_EVERYTHING=1 uv run agent_run.py wide --tag hashed-placeholder
uv run detect.py --minutes 5
```

Detector bilang `lookup_order called 7x with identical arguments` untuk `wide`, padahal `wide` mencari tujuh order yang berbeda. Ini bug yang saya temui waktu pertama kali bikin demo ini pakai collector: Strands sudah mengganti argumennya, collector meng-hash placeholder-nya, dan detector saya yang melewati kata `[REDACTED]` tidak pernah melihat kata itu. Semua `[REDACTED]` dapat hash yang sama, dan setelah di-hash tidak ada cara lagi untuk tahu bahwa itu placeholder. Jalankan sekali lagi tanpa `HASH_EVERYTHING=1`: span-nya sekarang berisi `[REDACTED]`, dan detector melewati cek pengulangan dan cuma menghitung jumlahnya.

**Intinya:** redaction dan hashing harus saling tahu. Putuskan dulu apa yang mau disimpan, baru di-hash.

## Lab 7: Bersih-bersih (5 menit)

```bash
./scripts/cleanup.sh
```

Script ini menghapus stack dan mengembalikan Transaction Search seperti sebelum Lab 0. Kalau tadinya mati, trace kembali ke X-Ray biasa. Log group `aws/spans` yang berisi span kamu (termasuk email karangan dari Lab 6a) masih ada sampai kamu hapus:

```bash
DELETE_SPANS=yes ./scripts/disable-transaction-search.sh
```

Penghapusan ini permanen. Jalankan cuma kalau tidak ada yang lain di akun itu yang menulis ke `aws/spans`. Kalau cleanup sudah terlanjur jalan, hapus log group-nya lewat console di **Logs** > **Log groups**.

## Dari laptop

Perintah yang sama jalan di macOS atau Linux dengan [uv](https://docs.astral.sh/uv/) dan AWS CLI v2. Login dulu pakai `aws configure` atau `aws sso login`. Kalau user kamu bukan admin, `infra/agent-policy.json` berisi daftar permission yang dipanggil agent dan detector. Untuk menyalakan Transaction Search, permission X-Ray dan Logs-nya ada di [halaman ini](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Enable-TransactionSearch.html).

Mau pakai Region lain? Ubah `AWS_REGION` di `workshop.env` dan pilih profile Nova Lite yang ada di Region itu, misalnya `us-east-1` dengan `us.amazon.nova-lite-v1:0`.

## Bagaimana span sampai ke AWS

Tidak ada collector. `tracing.py` mengarahkan exporter OTLP OpenTelemetry ke `https://xray.<region>.amazonaws.com/v1/traces`, dan `sigv4.py` menandatangani setiap request pakai credential AWS kamu. Versi awal demo ini pakai ADOT Collector di Docker untuk pekerjaan yang sama. Tanpa collector, ada satu hal lebih sedikit yang perlu dijalankan di CloudShell, dan redaction-nya pindah dari config collector ke `redact.py`.

`TRACES_EXPORT=file` menulis span yang sudah dibersihkan ke `out/spans.jsonl`, dan `uv run detect.py --file out/spans.jsonl` membacanya. Begitu cara test-nya jalan tanpa AWS.

## File

| File | Fungsinya |
|---|---|
| `agent_run.py` | Satu request di dalam span `handle_request`; `normal`, `loop`, `wide`; `--turns`, `--tag` |
| `tracing.py`, `sigv4.py` | Setup exporter: endpoint OTLP X-Ray dengan SigV4, atau file lokal |
| `redact.py` | HMAC untuk argumen tool, hapus konten, buang event `gen_ai.*` |
| `detect.py` | Query Logs Insights ke `aws/spans`, menandai trace, `--publish` |
| `scripted_model.py` | Model yang sengaja nge-loop |
| `infra/template.yaml` | SNS topic, alarm, saved query, metric filter opsional |
| `scripts/` | Nyalakan dan matikan Transaction Search, cleanup |
| `queries/` | Query Logs Insights dalam bentuk teks, untuk di-copy |
| `tests/` | Test offline, tanpa AWS |

Versi yang dipakai: `strands-agents[otel]` 1.70.0 dan OpenTelemetry 1.46.2, lihat `uv.lock`.

## Sumber

- [CloudWatch: endpoint OTLP](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-OTLPEndpoint.html)
- [CloudWatch: menyalakan Transaction Search](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Enable-TransactionSearch.html) dan [mencari span dengan Logs Insights](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search-search-analyze-spans.html)
- [CloudWatch: fitur yang jalan di log group aws/spans](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Transaction-Search-ingesting-span-log-groups.html)
- [Bedrock: model card Nova Lite dan inference profile](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-lite.html), [akses model](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html)
- [Strands: traces](https://strandsagents.com/latest/documentation/docs/user-guide/observability-evaluation/traces/), [lifecycle controls dan limits](https://strandsagents.com/docs/user-guide/sdk/agents/lifecycle-controls/)
- [Harga CloudWatch](https://aws.amazon.com/cloudwatch/pricing/)
