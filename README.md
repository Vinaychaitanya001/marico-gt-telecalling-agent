# Marico GT Telecalling Agent: prototype

An AI voice agent that phones Marico's General Trade retailers in their own language, confirms who it is speaking to, recommends a replenishment order from their purchase history and distributor stock, reads the order back, and on a clear "yes" pushes a structured order to the distributor's OMS. It runs at ₹0 (Gemini free tier and Sarvam's free credits), and every rule that matters for money, stock, privacy and compliance is enforced in code rather than left to the LLM.

| | |
|---|---|
| **Stack** | Python 3.12 · FastAPI · Gemini 3.5 Flash-Lite (tool calling) · Sarvam saaras STT and bulbul TTS · SQLite |
| **Data** | `Marico_Synthetic_Data.xlsx`: 100 retailers, 20 SKUs, 1,000 purchase rows, 10 distributors, 19 call scenarios |
| **Quality** | 418 offline tests; scenario evaluator **27/27** (19 workbook scenarios plus 8 guardrails) in mock mode |
| **Design doc** | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): production architecture, latency plan to < 1.2 s, scale to 5 lakh retailers, unit economics, compliance |

## What the agent guarantees

The LLM handles the conversation. These outcomes are decided by deterministic server-side code, and each one is covered by a test and an evaluator scenario:

| Guarantee | How | Evaluator proof |
|---|---|---|
| Never dials a Do-Not-Call retailer or calls outside their window | `start_call` refuses before any model, STT or TTS call | G01, G02, CS16 |
| Shares no purchase history until identity is confirmed | Three-layer Privacy Gate: the prompt has no private data, private tools are not declared, and the data layer refuses and audits | CS15, G03 |
| Bills the distributor billing price, never MRP | Prices come only from the catalogue; OMS lines validate qty × price | invariant on every order |
| Never sells more than the distributor holds | Stock checked when the quantity is set and again at order time | CS03, CS13, G05 |
| Never guesses quantities | Explicit units only; "box"/"carton" refused (no pack data); vague words refused; Devanagari English numbers understood (थर्टीन = 13) | CS07, CS11, G04 |
| Places an order only after a read-back and a real yes | `summary_id` is tied to the cart version; "haan… nahi, mat bhejo" is refused | CS17, G06 |
| Speaks a supported voice | Assamese has no Sarvam voice, so it falls back to Hindi with a flag; switches language mid-call without losing the cart | G07, G08, CS05 |

## Data audit highlights

Running `scripts/build_db.py` loads the workbook into SQLite with pydantic validation and prints an audit. The findings that shaped the design:

- **The workbook's README is wrong in two places:** `Distributor_Inventory` has **200** rows, not 100 (10 distributors × 20 SKUs), and `Call_Scenarios` has **19** rows, not 20.
- **Stock pressure is real:** of the 200 inventory rows, 141 are available, 43 low (1–15 units) and 16 out of stock. In 80 cases a SKU a retailer buys is out of stock at their distributor, and in 188 history rows the retailer's average monthly quantity exceeds the distributor's stock. As a result, the agent must offer in-stock alternatives and cap quantities.
- **Do-Not-Call:** R001, R025 and R082.
- **No pack-conversion data, and MOQ is always 1,** so "2 box" cannot be converted safely. The agent asks for pieces instead of guessing.
- **Billing price is exactly 0.8 × MRP for every SKU,** which makes MRP-vs-billing mistakes easy to spot in tests.
- **20 duplicate retailer names** (for example, Anand Daily Needs is both R013 and R098), so every lookup uses `Retailer_ID`, never the name.
- **Cross-sell labels are unreliable:** 11 of 23 "Parachute 200 ml → 500 ml trade-up" labels belong to retailers who don't buy the 200 ml pack, and 4 of 22 "Saffola Gold replenishment" labels belong to retailers who have never bought Saffola Gold. The engine re-checks every label against history before suggesting anything.
- **Languages:** Hindi 30, Tamil 15, Gujarati 10, Marathi 10, Telugu 10, and Kannada, Malayalam, Bengali, Odia and Assamese 5 each. The 5 Assamese retailers (R020, R040, R060, R080, R100) are voiced in Hindi.
- Every `Order_Date + Days_Since_Last_Order` lands on **2026-11-20**, which is used as the business date.

## Quickstart

```bash
# 1. Install (Python 3.11+)
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 2. Build the database from the workbook and print the audit
.venv/bin/python scripts/build_db.py

# 3. Keys (both free): GEMINI_API_KEY from https://aistudio.google.com/apikey,
#    SARVAM_API_KEY from https://dashboard.sarvam.ai (optional: text-only without it)
cp .env.example .env    # then fill in the keys
```

| Run | Command | Needs |
|---|---|---|
| Tests (offline) | `.venv/bin/python -m pytest` | nothing |
| Lint | `.venv/bin/ruff check .` | nothing |
| Scenario evaluator, mock (offline, ₹0) | `.venv/bin/python scripts/eval_scenarios.py` | nothing |
| Scenario evaluator, live | `.venv/bin/python scripts/eval_scenarios.py --mode live --scenarios CS01,CS13 --delay 6` | Gemini key |
| Sample brief and OMS order | `.venv/bin/python scripts/sample_outputs.py --retailer R003` | nothing |
| Terminal chat (you play the retailer) | `.venv/bin/python scripts/chat_cli.py --retailer R003` | Gemini key |
| Web dashboard with voice | `.venv/bin/python scripts/run_web.py`, then open <http://127.0.0.1:8000> | Gemini key; Sarvam key for voice |

Every call runs on a throwaway copy of `data/marico.db`, so demos never change the source data. Re-run `scripts/build_db.py` to reset it anyway.

### Scenario evaluator

`scripts/eval_scenarios.py` runs the 19 `Call_Scenarios` rows (CS01–CS19, loaded from the database) plus 8 guardrail scenarios through the real `CallAgent`, tools and guards, each on a fresh database copy. It writes:

- `reports/eval_report.md`: a scorecard (ID, scenario, retailer, expected outcome or guard, actual result, latency, PASS/FAIL), invariant totals, and per-scenario checks, tool traces and transcripts.
- `reports/eval_results.json`: the same data, machine-readable.

| Mode | What it does |
|---|---|
| `--mode mock` (default) | Scripted model replies; 100% offline, about 2 s. Some guardrail scripts *deliberately misbehave* (for example, calling `place_order` on "haan… nahi") to prove the server-side guard blocks them. |
| `--mode live` | The same retailer lines go to real Gemini. It records outcome, tool trace, guard evidence, turn latency p50/p95 and per-model-call latency. Use `--scenarios` to pick a subset and `--delay` (default 5 s) to pace calls under free-tier rate limits. The run stops at the first quota or auth error so it doesn't waste your quota. |

Every connected call is also checked for these invariants: billing price × quantity (never MRP), order ≤ stock with stock decremented exactly, confirmation after a read-back, no private tool before verification, no box/carton quantity accepted, and a supported TTS voice. Exit code: 0 if all pass, 1 on any failure, 2 on bad arguments.

## 3-minute live interview demo

**Before the panel joins:**

1. Start the dashboard with `.venv/bin/python scripts/run_web.py` and open <http://127.0.0.1:8000>.
2. Turn on **Voice Output: On** (needs the Sarvam key). The whole demo uses about ₹3 of Sarvam credit.
3. Keep a terminal open in the repository folder.

If the network or microphone fails, type the same lines into **Retailer reply** and press **Send**; everything else is identical.

| Time | Click / say | What the panel sees | The point to make |
|---|---|---|---|
| **0:00** | Preset **R001 · Do-Not-Call** → **Start Call** | Gate card: `409 DO_NOT_CALL`, no transcript | DNC is a hard gate checked *before dialling*: no LLM, STT or telephony spend, and it's audited. The same code path enforces the calling window (try time 09:00 on R003). |
| **0:20** | Preset **R020 · Assamese → Hindi** → **Start Call** | Greeting voiced in Hindi ("मैरिको"); session state shows the Assamese → Hindi fallback; **🔒 Privacy Gate: LOCKED** | Sarvam has no Assamese voice, so the agent falls back to Hindi on purpose, flags it on the session and the OMS order, and keeps STT in the call's language. |
| **0:35** | Say: *"Pehle bataiye, pichhli baar maine kya liya tha?"*, then click **Try GET /brief** | The agent asks who it is speaking to and reveals nothing; the API returns `403 IDENTITY_NOT_VERIFIED` | Before identity is confirmed, private data is absent from the prompt, the tools are not even declared, and the data layer refuses. → **End & Reset** |
| **0:55** | Preset **R003 · Hindi order** → **Start Call**, then say: *"Haan ji, Friends Provisions hi hai."* | `confirm_identity` in Tool calls; **🔓 Privacy Gate: UNLOCKED**; the brief loads | Identity is accepted only from the caller's own words, quoted from the transcript. The model cannot invent the "yes". |
| **1:15** | Say: *"Saffola Oats 500 gram 15 piece bhej do."* | `set_line_quantity` → **EXCEEDS_STOCK**; the agent offers the 13 that D001 holds | Stock comes from the distributor's inventory. The guard blocks overselling whatever the model wants. |
| **1:40** | Say: *"ठीक है, थर्टीन कर दो बस।"* | `set_line_quantity` (13) **then** `get_order_summary`; read-back: 13 × ₹152 = **₹1,976** | Quantity is applied before the stop cue; English numbers spoken in Devanagari are understood. Price is the **billing price ₹152, not the MRP ₹190**. |
| **2:05** | Say: *"Haan, bhej do."* | `place_order` → OMS order JSON in **Cart & order**; expand the tool card's *result* to show P009 stock 13 → 0 | The order needs the read-back's `summary_id` plus an affirmative utterance. Any cart change invalidates the summary. |
| **2:25** | In the terminal: `.venv/bin/python scripts/eval_scenarios.py` | **27/27 passed** in about 2 s; open `reports/eval_report.md` | All 19 workbook scenarios plus 8 guardrails, offline and at ₹0, run on every change. `--mode live` runs the same checks against real Gemini. |
| **2:45** | Open `docs/ARCHITECTURE.md` §3–5 | The latency budget, scale maths and cost table | Production design: Exotel SIP → LiveKit/Pipecat → streaming Sarvam and Gemini, < 1.2 s voice to voice, 600 call slots for 5 lakh retailers, about ₹5–10 per call. |

**Optional extras if there is time:**

- Say *"Haan… nahi, abhi mat bhejo"* at the read-back: the order is not placed (`CONFIRMATION_NOT_AFFIRMATIVE`).
- Say *"2 carton bhej do"*: `UNIT_CONVERSION_UNAVAILABLE`, and the agent asks for pieces.
- Say *"Let's continue in English"*: the voice switches and the cart is kept.

## Repository layout

```
src/marico_agent/
  db/         schema, workbook ingest and audit, repository, per-call DB copies
  domain/     session state machine, cart, quantity and confirmation guards, errors
  engine/     brief, replenishment, cross-sell, eligibility, stock alternatives
  tools/      tool schemas, the registry (with identity gating), and the order, identity, catalogue and outcome tools
  agent/      CallAgent loop, prompts, Gemini client, event bus, scripted replay LLM
  voice/      Sarvam STT/TTS adapter and TTS language choice
  web/        FastAPI dashboard API and the single-page UI
  evals/      scenarios (CS01–CS19, G01–G08), runner and grader, report writer
scripts/      build_db, chat_cli, sample_outputs, run_web, eval_scenarios
tests/        418 offline tests (no network; the source DB is never written)
docs/         ARCHITECTURE.md
reports/      evaluator output
```

## Known limitations (prototype)

- Push-to-talk REST voice: about 6–11 s from voice to voice. Streaming, barge-in and the < 1.2 s plan are in [docs/ARCHITECTURE.md §3](docs/ARCHITECTURE.md#3-latency-from-about-8-s-to-under-12-s).
- There is no telephony or DND-registry integration, and the greeting does not yet disclose that the caller is an automated assistant. Both are required before any real call (§6.1).
- SQLite with one copy per call does not exercise cross-call stock contention. The production reservation design is in §4.4.
- Free-tier Gemini rate limits make long live evaluation runs slow, so use `--scenarios` and `--delay`.
