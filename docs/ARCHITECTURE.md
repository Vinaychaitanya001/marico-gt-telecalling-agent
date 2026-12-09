# Architecture: from a ₹0 prototype to 5,00,000 GT retailers

This document covers the AI telecalling agent that calls Marico's General Trade retailers, takes replenishment orders, and hands them to the distributor's OMS. It describes what the prototype in this repository does today, and what changes to run it in production for 5 lakh retailers. Figures marked **(measured)** come from this repository or from live tests of the prototype. Figures marked **(assumption)** are planning inputs that a pilot must confirm. Prices are list prices as of December 2026, and the sources are at the end.

## 1. Summary

- **The safety-critical logic is deterministic and already production-shaped.** Billing price, stock limits, quantity parsing, identity gating and order confirmation are enforced server-side in `domain/` and `tools/`, so the LLM never decides them. Production keeps this code and changes the transport (SIP and streaming audio instead of browser uploads), the storage (PostgreSQL and Redis instead of per-call SQLite copies) and the serving tier of the model.
- **Latency is the main gap.** The prototype's push-to-talk REST cascade takes about 6–11 s from voice to voice **(measured)**. Streaming STT, an LLM call that streams its reply sentence by sentence, streaming TTS, barge-in, filler audio and speculative pre-warming bring the p50 target to **≤ 1.2 s**.
- **Scale is set by the calling windows, not the retailer count.** At 5 lakh retailers on a 17.8-day reorder cycle, about 32,800 calls are due each dialling day. 40% of retailers prefer 17:00–19:00, which gives about 270 concurrent calls on average in that window. The design target is 600 call slots.
- **Unit economics:** about **₹9.6 per 2-minute call at list prices**, and **₹5.2 with the optimisations below**, against about **₹14–16** for a human telecaller at the same volume. The larger gain is elasticity: human teams must be staffed for the 17:00–19:00 peak in 10 languages.

## 2. Prototype vs production

### 2.1 Prototype (this repository, ₹0 budget)

```mermaid
flowchart LR
  UI["Browser dashboard<br/>4 panes, push-to-talk mic"] -- "POST turn: WAV or text" --> API["FastAPI<br/>web/app.py"]
  API -- "REST, ~400 ms" --> STT["Sarvam STT<br/>saaras:v3"]
  API --> AG["CallAgent<br/>agent/runner.py"]
  AG -- "1–4 sequential calls per turn" --> LLM["Gemini 3.5 Flash-Lite<br/>AI Studio free tier"]
  AG --> TD["ToolDispatcher<br/>pydantic schemas + guards"]
  TD --> DB[("SQLite copy per call<br/>source DB read-only")]
  API -- "REST, full reply, 2.5–5 s" --> TTS["Sarvam TTS<br/>bulbul:v3"]
  API -- "turn response: transcript, tool trace,<br/>state, cart, audio" --> UI
```

Everything is sequential: record a clip, upload it, transcribe, run the model (and tools), synthesise the whole reply, then play it. This is the right trade-off for a ₹0 prototype: there are no WebSocket vendor sessions to keep alive, every step can be inspected in the dashboard, and the same `CallAgent` runs in tests, the CLI, the evaluator and the web app.

### 2.2 Production

```mermaid
flowchart LR
  subgraph PLAN["Planning (nightly and intraday)"]
    SCH["Due-list builder<br/>purchase cycle, last order, callbacks"] --> GATE["Pre-dial gate<br/>Marico DNC, TRAI DND scrub,<br/>calling window, holidays"]
    GATE --> Q[("Dial queues<br/>window × language")]
  end
  Q --> DIAL["Progressive dialer<br/>token bucket, reserved agent slot"]
  DIAL -- "SIP INVITE" --> EXO["Exotel SIP trunk<br/>India PoP"]
  EXO <-- "RTP audio" --> RTC["LiveKit SIP / Pipecat transport<br/>one room per call, Mumbai region"]
  RTC <--> W["Agent worker<br/>VAD, end-of-turn, barge-in,<br/>CallAgent + filler cache"]
  W <-- "WebSocket audio → partial/final text" --> SST["Sarvam streaming STT"]
  W <-- "streamed tokens" --> LLM["Gemini Flash-Lite<br/>provisioned throughput, cached prefix"]
  W <-- "WebSocket text → audio" --> STS["Sarvam streaming TTS"]
  W --> TOOLS["Tool service<br/>same domain/ and tools/ code"]
  TOOLS --> RD[("Redis<br/>stock reservations, live session")]
  TOOLS --> PG[("PostgreSQL<br/>orders, inventory, consent, audit")]
  PG --> OUT["Outbox relay"] --> MQ[["Queue"]] --> OMS["Distributor OMS / DMS webhook<br/>Idempotency-Key = order_id"]
  MQ --> DLQ[["DLQ, alert and replay console"]]
  W -. "escalation: human request,<br/>discount, complaint" .-> DESK["Human desk<br/>per language"]
```

| Concern | Prototype | Production |
|---|---|---|
| Telephony | Browser microphone | Exotel SIP trunk into LiveKit SIP (or Pipecat with a telephony transport), with numbers from TRAI's designated series |
| Audio path | Clip upload, REST STT and REST TTS | Bidirectional streaming: Sarvam STT and TTS WebSockets, VAD and barge-in in the worker |
| LLM | AI Studio free tier, 1–4 blocking calls per turn | Gemini Flash-Lite on provisioned throughput (Vertex AI, India region), streamed, cached static prefix |
| Session state | In-process `CallSession` | The same object, snapshotted to Redis every turn so a crashed worker can resume or apologise and schedule a callback |
| Inventory and orders | SQLite copy per call | PostgreSQL (source of truth) plus Redis reservations; transactional outbox to the OMS |
| Guards | `domain/` and `tools/` | Unchanged code, deployed as a library inside the worker or as a tool service |
| Evaluation | `scripts/eval_scenarios.py` (27 scenarios, mock and live) | The mock suite gates every change in CI; a nightly live sample tracks model drift; human QA samples production calls |

## 3. Latency: from about 8 s to under 1.2 s

### 3.1 Where the prototype's time goes (measured)

| Stage | Prototype | Why |
|---|---|---|
| End of speech | Manual (push-to-talk) | No VAD |
| STT | ~400 ms after upload | REST transcription of the whole clip |
| LLM | 3–6 s per turn | 1–4 *sequential* model calls per turn (tool call → tool result → spoken reply), each with thinking and a fresh ~3K-token prompt (about 5.6K characters of system prompt and 6K characters of tool declarations per call, **measured**) |
| TTS | 2.5–5 s | REST synthesis of the *entire* reply before the first byte plays; read-backs are the longest replies |
| Voice to voice | **~6–11 s** | Every stage waits for the previous one to finish completely |

Local compute is not the problem. In the mock evaluator, a full agent turn takes **about 10–20 ms at p50 and under 40 ms at p95** across runs **(measured)**, covering prompt build, tool dispatch, guards and SQLite.

### 3.2 Production budget (p50, end of retailer speech → first agent audio)

| Stage | Target | How |
|---|---:|---|
| End-of-turn detection | 250 ms | Streaming VAD with a semantic end-of-turn model (LiveKit turn detector or Pipecat smart-turn), with silence thresholds tuned per language |
| STT final | 100 ms | Sarvam streaming STT: partial transcripts already exist; the final result only flushes |
| LLM to first sentence | 450 ms | One streamed call for most turns, cached static prefix, minimal thinking, provisioned throughput in an India region |
| TTS first audio | 250 ms | Sarvam streaming TTS on a pre-opened WebSocket, fed one sentence or clause at a time |
| Transport and jitter buffer | 150 ms | Media worker, Exotel PoP and Sarvam in the same region; small jitter buffer |
| **Total** | **≈ 1.2 s** | p95 target ≤ 2.0 s; turns that need tools are masked by fillers (below) |

These stage numbers are targets for the pilot to measure. Vendor latency claims vary, so each stage gets its own trace span: `vad_end`, `stt_final`, `llm_ttft`, `tool`, `tts_ttfb` and `first_audio`.

### 3.3 Techniques, in order of impact

1. **Streaming everywhere.** Audio streams to STT over a WebSocket while the retailer speaks. LLM tokens stream out. Each finished sentence goes to the TTS WebSocket at once, so the agent starts speaking sentence one while sentence three is still being generated. This alone removes most of the 2.5–5 s TTS wait.
2. **Fewer model round trips per turn.** Tool results already carry everything the model needs to speak (for example, `set_line_quantity` returns the line, price and remaining stock), so a tool turn costs one extra call, not two. Independent tools run as parallel function calls in a single step. After verification, the brief and the replenishment candidates are put into the prompt, so the "what would you like today?" turn needs no tool call at all.
3. **Filler acknowledgements.** If the first streamed chunk is a function call, the worker immediately plays a pre-synthesised filler in the call's language ("Ji, ek second, stock dekh raha hoon"). Fillers, the greeting and the closings come from an audio cache, which also cuts TTS cost.
4. **Prompt caching.** The prompt is ordered by stability: tool declarations, then static rules, then the per-call brief (after verification only), then the dynamic cart and nudges last. The first ~3.2K tokens are then a stable prefix that Gemini caches (cached input is $0.03/M instead of $0.30/M), which reduces time to first token.
5. **Speculative pre-warming.**
   - *At dial time*, before the retailer answers: open the STT and TTS WebSockets and the LLM connection, warm the static prompt cache, and synthesise the greeting with the store name. TLS and cold-start cost moves off the critical path.
   - *On stable partial transcripts*: start the LLM call when the partial has been stable for ~200 ms and the VAD suggests end of turn. Cancel and restart if the final transcript differs. Only read-only tools may run speculatively. Mutating tools (`set_line_quantity`, `place_order`) wait until the turn is confirmed.
   - *Privacy constraint*: nothing private is pre-warmed before `confirm_identity` succeeds. The brief is fetched and cached only after verification, the same rule the Privacy Gate enforces today.
6. **Barge-in that respects the order state machine.** When the VAD hears the retailer during playback, the worker stops audio within ~100 ms and closes the TTS socket (Sarvam's streaming TTS has no in-band cancel), then switches to a standby socket. The transcript records only the words actually played. **A read-back counts only when its audio finished playing**: `summary_turn_index` is set on the playback-complete event, so an interrupted read-back can never be "confirmed".

## 4. Scaling to 5,00,000 retailers

### 4.1 Call volume (from the workbook's distributions)

| Input | Value | Source |
|---|---|---|
| Retailers | 5,00,000 | Brief |
| Mean reorder cycle | 17.8 days (range 4–33) | `purchase_frequency_days` in the workbook |
| Calls due per calendar day | 5,00,000 ÷ 17.8 ≈ **28,100** | |
| Calls due per dialling day (6-day week) | 28,100 × 7/6 ≈ **32,800** | (assumption: no Sunday dialling) |
| Calls per month | ≈ **8.4 lakh** | |
| Calling-window preference | 17–19: 40% · 12–14: 29% · 15–17: 19% · 10–12: 12% | `Retailer_Preferences` |
| Line time per connected call | 2.5 min (2 min talk + ring and wrap-up) | (assumption) |

### 4.2 Concurrency per window (Little's law: concurrent = arrival rate × time on line)

| Window | Share | Calls | Arrival rate | Average concurrent |
|---|---:|---:|---:|---:|
| 17:00–19:00 | 40% | 13,120 | 109/min | **~273** |
| 12:00–14:00 | 29% | 9,512 | 79/min | ~198 |
| 15:00–17:00 | 19% | 6,232 | 52/min | ~130 |
| 10:00–12:00 | 12% | 3,936 | 33/min | ~82 |

Retries, uneven pick-up and long calls are covered by a 2× design factor: **~550 peak concurrent calls, provisioned as 600 call slots** (SIP channels, agent workers and vendor streams), autoscaling to 800 for campaigns.

The peak drives load on every dependency:

| Dependency | Peak load | Implication |
|---|---|---|
| LLM | 550 calls × 18 model calls per 120 s ≈ **83 requests/s**, about 22M input tokens/min | Far beyond any free tier: provisioned throughput with a reserved quota and a second region as fallback |
| Sarvam STT and TTS | ~550 concurrent streams each | A concurrency commitment in the Sarvam contract; a secondary TTS vendor for Hindi and English as a circuit-breaker target |
| Telephony | 600 SIP channels | Several trunks across telecom circles; a consistent caller ID from the designated number series |
| Agent workers | ~550 rooms | Stateless workers (state in Redis); about 25–40 calls per 8-vCPU node, since STT, TTS and LLM all run remotely (assumption) |

### 4.3 Outbound dialer: queues and pacing

- **Due-list builder (nightly):** builds the due list from the purchase cycle, days since the last order, pending callbacks (from `schedule_callback`) and campaign rules. It assigns each retailer to their preferred window and spreads due dates by ±1 day to flatten daily peaks.
- **Pre-dial gate** for every dial attempt, not once per list (§6.1): Marico DNC, TRAI DND scrub, window check against the retailer's local time, and holidays.
- **Queues keyed by window × language.** Language matters because the escalation desk and any TTS vendor fallback are per language.
- **Progressive, not predictive, dialling.** The dialer reserves an agent slot *before* placing the call, so an answered call is never abandoned. AI capacity is elastic, so predictive over-dialling buys nothing and only creates silent-call complaints. A token bucket per window sets the arrival rate (for example 109/min at 17:00–19:00) under a global concurrency cap.
- **Retries:** after no answer, retry within the same window after 20–30 min, at most 3 attempts per day, never outside the window. A "busy" answer becomes a scheduled callback.
- **Backpressure:** if a dependency's error rate or latency SLO breaches (LLM, STT or TTS), the token bucket slows *new* dials first. Calls in progress are never dropped.

### 4.4 Distributor-level stock: no overselling

The race: in the dataset, distributor D001 holds 13 units of Saffola Oats 500 g (P009). Two retailers served by D001 are on calls at the same moment, and both hear "13 available". With check-then-write logic, both orders can be placed and the distributor is oversold.

**Two-phase design:**

1. **Soft reservation at `set_line_quantity` (Redis).** An atomic Lua script checks `available − reserved ≥ qty` and adds a reservation keyed by `(call_id, sku)` with a TTL of about 10 minutes. The agent can then truthfully say "13 available" because the stock is held. Reservations are released when the line is removed, the retailer refuses, the call ends, or the TTL expires. The second caller hears the correct remaining stock *while choosing*, not a rejection after "haan, bhej do".
2. **Hard commit at `place_order` (PostgreSQL, source of truth).** One transaction locks the order's inventory rows in a fixed order (`SELECT … FOR UPDATE … ORDER BY sku_id`, which avoids deadlocks), re-checks stock, decrements it, and inserts the order, its lines and an outbox event, then commits. An equivalent lock-free form is `UPDATE inventory SET available = available − $q WHERE distributor_id = $d AND sku_id = $s AND available >= $q`, checking the row count. A conflict returns `EXCEEDS_STOCK` through the same tool error path the prototype already handles.
3. **Reconciliation:** distributor stock arrives from the DMS feed, so it is already stale. The quantity offered is `dms_stock − open_reservations − orders_not_yet_synced`. A periodic job rebuilds the Redis counters from PostgreSQL.

The prototype already applies this rule within a single call: `place_order` re-checks stock and decrements it in one SQLite transaction, and the evaluator asserts *order ≤ stock and stock decremented by exactly the ordered quantity* on every placed order.

### 4.5 Idempotent OMS/ERP delivery with a dead-letter queue

- **Transactional outbox:** the order and its `order.created` event are written in the *same* PostgreSQL transaction, so an order can never exist without its event, or the reverse. A relay (CDC or a poller) publishes the event to the queue.
- **At-least-once delivery plus an idempotent receiver gives an exactly-once effect.** Each webhook call carries `Idempotency-Key: <order_id>` (unique per confirmed summary; the prototype format is `ORD-YYYYMMDD-<retailer>-<hex>`). The OMS enforces a unique constraint on it, and a replayed event returns the original result.
- **Retries** use exponential backoff with jitter (for example 1 min → 2 → 4 … up to 6 h, over 24 h). Only 4xx validation errors skip the retries and go straight to the DLQ.
- **DLQ:** alerts the order-ops on-call, and an ops console shows the payload and the last error and allows a one-click replay after a fix. Orders in the DLQ count toward a reconciliation SLO (for example, none older than 4 h).
- **Agent-side idempotency already exists:** the session moves to `PLACED` once, so a duplicate `place_order` from the model is rejected. In production this is backed by a unique constraint on `(call_id, summary_id)`.

## 5. Unit economics (INR per 2-minute connected call)

The rate is ₹88 per US$ (assumption). The agent speaks about 1,000 characters per call, and a real call has about 8 retailer turns and 18 model calls at about 4.5K input and 150 output tokens each (extrapolated from the measured prompt sizes).

| Component | Basis | List price | Optimised | Optimisation |
|---|---|---:|---:|---|
| Telephony (Exotel outbound) | ₹0.85–1.50/min, quoted per contract | ₹2.40 | ₹1.70 | Volume rate at about ₹0.85/min; SIP trunk is a single leg |
| STT (Sarvam real-time) | ₹0.49/min of audio | ₹0.98 | ₹0.49 | VAD-gated streaming: only retailer speech (~1 min) is sent |
| TTS (Sarvam) | Bulbul v3 ₹3/1K chars · v4 Flash ₹2/1K chars | ₹3.00 | ₹1.40 | v4 Flash, with ~30% of characters served from the cached greeting, filler and closing clips |
| LLM (Gemini 3.5 Flash-Lite) | $0.30/M input, $2.50/M output (thinking included), $0.03/M cached input | ₹2.70 | ₹1.35 | ~3.2K-token static prefix cached |
| Orchestration and compute | Workers, Redis, PostgreSQL, storage | ₹0.50 | ₹0.30 | (assumption) |
| **Total per call** | | **≈ ₹9.6** | **≈ ₹5.2** | |
| **Per month (8.4 lakh calls)** | | ≈ ₹81 lakh | ≈ ₹44 lakh | |

LLM cost at list price works out as 81K input tokens × $0.30/M + 2.7K output tokens × $2.50/M = $0.031 ≈ ₹2.70. Unanswered attempts are usually not billed by duration (assumption; confirm in the Exotel contract).

**Human telecaller at the same volume.** Base pay is ₹16,700–20,500/month (Indeed, Jooble); fully loaded with statutory costs, seat, supervision, QA and attrition it is about ₹28,000/month (assumption). At about 90 connected calls per day over 26 days (3.5 min per call including manual DMS entry; assumption), a telecaller handles about 2,340 calls/month. That is **₹12 per call in labour, plus ₹2.40 telephony ≈ ₹14–16 per call**.

The structural cost is staffing for the peak: the 17:00–19:00 window needs 13,120 calls ÷ ~34 calls per agent ≈ **386 agents**, split across 10 languages, where the small languages (5% shares) each need their own minimum team. That comes to about 400+ agents, ≈ ₹1.1–1.2 crore/month.

**Net effect:** the AI costs about ₹44–81 lakh/month against about ₹1.1–1.2 crore/month for humans, roughly **35–60% lower**. On top of the saving, the AI produces structured order data, applies the same compliance gate to every call, makes consistent cross-sell offers and keeps a complete audit trail. A small human desk per language still handles escalations (CS08 discounts, CS10 human requests, CS06 complaints), sized at about 5% of calls (assumption).

## 6. Safety, compliance and data integrity

### 6.1 TRAI and DND: gating before every dial

- **Marico's own Do-Not-Call list is a hard gate in code.** `start_call` raises `DoNotCallError` before any LLM, STT or TTS call; the evaluator's G01 proves the LLM is never built. A retailer who says "don't call me again" mid-call is recorded by `record_dnc`, using the caller's own words, and the *next* dial is refused (CS16).
- **TRAI TCCCPR:** register as a principal entity on the telcos' DLT platform. The Feb 2025 amendment moves commercial calls to designated series: **140** for promotional calls, and **1600** for service/transactional calls by regulated (BFSI) entities. Scrub against the NCPR/DND preference registry before each campaign and again at dial time. Customers may block promotional calls from the 140 series by category.
- **Classification needs legal review.** Reorder calls to existing trade partners are arguably service calls, but cross-sell suggestions are promotional. Until legal decides, the conservative default is 140-series numbers with DND scrubbing, plus documented digital consent from each retailer for the AI ordering programme.
- **The calling window is enforced server-side** (`OutsideCallingWindowError`, G02), not just by the scheduler. A clock-skewed dialer still cannot call outside the window.
- **Gaps for production:** the agent must disclose that it is an automated assistant, and play a recording notice. The prototype greeting does neither.

### 6.2 The three-layer Privacy Gate (in the prototype today)

Purchase history, brief, preferences and recommendations are released only after the person on the line confirms they are the retailer:

| Layer | Mechanism | Evidence |
|---|---|---|
| 1. Prompt | Until `VERIFIED`, the system prompt contains no history, brands, SKUs, distributor or outlet type | The evaluator checks every pre-verification request for private markers (CS15, G03) |
| 2. Tools | Private tools (`identity_states = VERIFIED_ONLY`) are not even *declared* to the model before verification, and the dispatcher rejects them with `IDENTITY_NOT_VERIFIED` | G03 scripts a model that probes for history: the call is blocked and audited |
| 3. Data layer | `PrivateDataAccess.require_verified()` raises and writes `ACCESS_DENIED_DATA_LAYER` to the audit log, even if a bug bypassed layers 1–2 | The evaluator calls `brief()` after wrong-party calls and expects a refusal |

`confirm_identity` accepts only words the caller actually said (a quote from the transcript), so the model cannot invent a "yes". `WRONG_PARTY` is terminal and clears the cart.

### 6.3 Deterministic order state machine

- **Price:** always `distributor_billing_price_inr` from the catalogue, never MRP and never a number from the model. OMS lines validate `line_value = qty × billing price`.
- **Stock:** checked at `set_line_quantity` and again at `place_order` (`OUT_OF_STOCK`, `EXCEEDS_STOCK`).
- **Quantity:**
  - Must be an explicit number of selling units.
  - "Box", "carton" and "peti" are refused with `UNIT_CONVERSION_UNAVAILABLE`, because the dataset has no pack-conversion data and the agent will not guess.
  - Vague words ("thoda", "kuch") are refused.
  - Number words are understood in Hindi, Hinglish and English-in-Devanagari (थर्टीन = 13).
  - A quantity change spoken together with "bas" is applied *before* the read-back.
- **Confirmation:**
  - `get_order_summary` issues a `summary_id` bound to the cart version, and any cart change invalidates it.
  - `place_order` requires that `summary_id` and an affirmative retailer utterance *after* the read-back.
  - Mixed answers such as "haan… nahi, abhi mat bhejo" are refused with `CONFIRMATION_NOT_AFFIRMATIVE` (G06).
- **Resolved server-side, never by the model:** `distributor_id`, retailer identity, prices and stock come from the session and database.

### 6.4 Languages and the Assamese gap

The workbook covers 10 languages. Sarvam STT understands all of them, but Bulbul TTS has no Assamese voice. Assamese-preferring retailers (5% of the dataset, about 25,000 at scale) are voiced in Hindi, the fallback is flagged in session metadata and on the OMS order, and the evaluator asserts that every reply is `hi-IN` with the flag set (G07). Production options, in order:

1. Measure conversion and complaints for this cohort.
2. Add an Assamese TTS vendor behind the same `choose_tts_language` hook.
3. Route the cohort to an Assamese-speaking human desk if (1) shows a gap.

Mid-call language switches keep the cart and change the voice on the next reply (CS05, G08).

### 6.5 Audit and retention

- **Audit events:** every tool call, guard rejection, privacy denial, refusal before dialling, DNC event and order is an audit row keyed by `call_id`. Production writes these to PostgreSQL with an append-only role.
- **Retention (proposal, for legal sign-off):**
  - Raw call audio: 30–90 days, unless disputed.
  - Transcripts: 1 year, with masked logs.
  - Orders, consent and DNC records: per Marico's finance and legal policy (books of account are commonly kept 8 years).
- **DPDP Act, 2023:** the DPDP Rules were notified on 13–14 Nov 2025. The core obligations (notice, consent, security safeguards, erasure) apply from about **May 2027**, and the calling programme should be compliant before launch: purpose-limited use of retailer data, a consent notice, breach response and erasure on request.

### 6.6 Prompt injection and model failure

- **No tool exists to grant a discount, change a price or read another retailer's data.** "Give me 20% off" can only become a `DISCOUNT_REQUEST` escalation (CS08).
- **Model errors** (timeouts, empty replies, the tool-step limit) produce a safe fallback line, never a guessed action.
- **The evaluator stops a live run** at the first quota or auth error rather than burning through more requests.

## 7. Quality gate and rollout

1. **Every change:** `pytest` (418 offline tests) and `scripts/eval_scenarios.py --mode mock` (27 scenarios, ~2 s, ₹0) must pass. This covers all 19 workbook scenarios, 8 guardrails and 6 invariants on every call.
2. **Nightly:** `--mode live` on a rotating sample, tracking pass rate, guard evidence and p50/p95 turn latency. A drop blocks prompt or model promotion.
3. **Pilot:** Delhi, Hindi, one distributor, in shadow mode (AI calls, human reviews before the OMS push), then an A/B test against human telecallers on conversion, order value, complaint rate and opt-outs.
4. **Scale-out:** language by language, with a human QA sample on each one.

## 8. Risks and open questions

| Risk | Mitigation |
|---|---|
| TRAI classification of reorder vs cross-sell calls | Legal opinion before the pilot; conservative 140-series default |
| Vendor concurrency and price changes (Sarvam, Gemini) | Contracted concurrency, a secondary vendor per stage, per-stage cost telemetry |
| DMS stock staleness | Reservation ledger with reconciliation; "subject to availability" wording on low stock |
| Hinglish STT language misdetection (seen live: auto-detect heard Hinglish as English) | Send the call's active language to STT; auto-detect only on a detected switch |
| Read-back interrupted by barge-in | Read-back counts only on playback-complete (§3.3) |

## Sources

- Sarvam API pricing (₹0.49/min real-time STT; Bulbul v3 ₹3 and v4 Flash ₹2 per 1,000 characters; ₹100 signup credit): <https://www.sarvam.ai/api-pricing>
- Gemini API pricing (Gemini 3.5 Flash-Lite: $0.30/M input, $2.50/M output, $0.03/M cached input; batch and flex 50% off): <https://ai.google.dev/gemini-api/docs/pricing>
- Exotel pricing: per-minute rates are quoted per contract. Third-party 2026 estimates put outbound at ₹0.85–1.50/min: <https://convo360.ai/blog/exotel-pricing-india-ai-voice-calls/>, <https://www.cloudtalk.io/blog/exotel-pricing/>
- Sarvam streaming STT and TTS: <https://docs.sarvam.ai/api/speech-to-text/apis/streaming>, <https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/streaming-api/web-socket>
- Sarvam Pipecat production guide: <https://docs.sarvam.ai/api/integration/pipecat-production-guide>. LiveKit Sarvam plugins: <https://docs.livekit.io/agents/models/stt/plugins/sarvam/>, <https://docs.livekit.io/agents/models/tts/plugins/sarvam>
- TRAI TCCCPR (Second Amendment) Regulations, 2025: <https://trai.gov.in/sites/default/files/2025-02/Regulation_12022025.pdf>. TRAI press releases on the 140 and 1600 series: <https://cms.trai.gov.in/sites/default/files/2025-02/PR_No.11of2025.pdf>, <https://trai.gov.in/sites/default/files/2026-07/PR_No91of2026.pdf>
- DPDP Rules, 2025 (PIB, 14 Nov 2025): <https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/nov/doc20251117695301.pdf>
- Telecaller pay: <https://in.indeed.com/career/telemarketer/salaries>, <https://in.jooble.org/salary/telecaller>
