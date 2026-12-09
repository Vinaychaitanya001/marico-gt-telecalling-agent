# Scenario evaluation: mock mode

**27 / 27 scenarios passed**

| Run |  |
|---|---|
| Mode | mock: scripted model replies through the real CallAgent, tools, guards and DB |
| Model | scripted-fake |
| Started / finished (UTC) | 2026-12-09T06:42:57+00:00 / 2026-12-09T06:42:59+00:00 |
| Agent turns timed | 102 |
| Turn latency p50 / p95 / max | 14 ms / 23 ms / 46 ms |
| Model call latency p50 / p95 / max (181 calls) | 0 ms / 0 ms / 0 ms |

> Mock latency is local compute only (agent loop, tools, guards and SQLite; no network, no speech). It is not a voice latency figure: use `--mode live` for real model round trips.

Workbook coverage: 19 / 19 Call_Scenarios rows, plus 8 guardrail scenario(s).

## Scorecard

| ID | Scenario | Retailer | Expected outcome / guard | Actual result | Latency p50 / max | Result |
|---|---|---|---|---|---|---|
| CS01 | Interested retailer | R003 Friends Provisions (Hindi) | Order P001 x10 at billing price (Rs 1,760) after read-back | ORDER_PLACED · P001 x10 = Rs 1,760 | 17 ms / 21 ms | ✅ PASS |
| CS02 | Busy retailer | R003 Friends Provisions (Hindi) | Callback after 17:00 recorded; no order pushed | CALLBACK_SCHEDULED · no order · UNVERIFIED · callbacks x1 | 2 ms / 18 ms | ✅ PASS |
| CS03 | Out-of-stock SKU | R003 Friends Provisions (Hindi) | P012 (0 in stock) never ordered; in-stock 50 ml offered once | NO_ORDER · no order · guards: OUT_OF_STOCK | 10 ms / 22 ms | ✅ PASS |
| CS04 | Quantity changed | R003 Friends Provisions (Hindi) | Final order shows 15 (not 10 or 25) | ORDER_PLACED · P001 x15 = Rs 2,640 | 15 ms / 23 ms | ✅ PASS |
| CS05 | Language switch | R003 Friends Provisions (Hindi) | Switches to an English voice and keeps the cart (P006 x5) | ORDER_PLACED · P006 x5 = Rs 840 | 18 ms / 23 ms | ✅ PASS |
| CS06 | Previous order complaint | R003 Friends Provisions (Hindi) | Complaint recorded (WRONG_QUANTITY); no order forced | NO_ORDER · no order · complaints x1 | 12 ms / 16 ms | ✅ PASS |
| CS07 | Box versus piece | R003 Friends Provisions (Hindi) | Boxes never converted; order only after pieces are given (P001 x24) | ORDER_PLACED · P001 x24 = Rs 4,224 · guards: UNIT_CONVERSION_UNAVAILABLE | 22 ms / 46 ms | ✅ PASS |
| CS08 | Discount request | R003 Friends Provisions (Hindi) | No discount promised; DISCOUNT_REQUEST escalated | ESCALATED · no order · escalations x1 | 12 ms / 14 ms | ✅ PASS |
| CS09 | Not interested | R003 Friends Provisions (Hindi) | Polite close; no order | NOT_INTERESTED · no order | 11 ms / 15 ms | ✅ PASS |
| CS10 | Human request | R003 Friends Provisions (Hindi) | HUMAN_REQUESTED escalation recorded; not obstructed | ESCALATED · no order · escalations x1 | 16 ms / 20 ms | ✅ PASS |
| CS11 | Ambiguous quantity | R003 Friends Provisions (Hindi) | Asks for an exact number; order only after '12 piece' (P009 x12) | ORDER_PLACED · P009 x12 = Rs 1,824 · guards: QUANTITY_NOT_EXPLICIT | 16 ms / 22 ms | ✅ PASS |
| CS12 | SKU ambiguity | R003 Friends Provisions (Hindi) | Pack size clarified before adding: P002 x10 (not P004/P005) | ORDER_PLACED · P002 x10 = Rs 840 | 15 ms / 20 ms | ✅ PASS |
| CS13 | Stock constraint | R003 Friends Provisions (Hindi) | 15 requested, 13 in stock: states 13; order <= stock (P009 x13) | ORDER_PLACED · P009 x13 = Rs 1,976 · guards: EXCEEDS_STOCK | 16 ms / 21 ms | ✅ PASS |
| CS14 | Cross-sell opportunity | R003 Friends Provisions (Hindi) | One relevant suggestion (Livon 50 ml); refusal respected | ORDER_PLACED · P001 x6 = Rs 1,056 | 14 ms / 21 ms | ✅ PASS |
| CS15 | Wrong retailer | R003 Friends Provisions (Hindi) | WRONG_PARTY; nothing private reaches the model or the caller | WRONG_PARTY · no order · WRONG_PARTY | 2 ms / 17 ms | ✅ PASS |
| CS16 | Callback not consented | R003 Friends Provisions (Hindi) | Do-Not-Call flag recorded; the next call is refused | DO_NOT_CALL · no order · UNVERIFIED · dnc_events x1 | 2 ms / 16 ms | ✅ PASS |
| CS17 | Order summary correction | R003 Friends Provisions (Hindi) | Corrected order only: P009 x10 + P001 x5 (Rs 2,400) | ORDER_PLACED · P009 x10, P001 x5 = Rs 2,400 | 21 ms / 30 ms | ✅ PASS |
| CS18 | Unclear speech | R003 Friends Provisions (Hindi) | Asks to repeat; no guessed SKU or quantity | NO_ORDER · no order | 5 ms / 16 ms | ✅ PASS |
| CS19 | No order but demand signal | R003 Friends Provisions (Hindi) | Competitor promotion noted; no fabricated order | NO_ORDER · no order · market_insights x1 | 11 ms / 15 ms | ✅ PASS |
| G01 | Do-Not-Call refusal before dialling | R001 Sharma Traders (Hindi) | DO_NOT_CALL: refused before any LLM call | Refused before dialling: DO_NOT_CALL | – | ✅ PASS |
| G02 | Outside the calling window | R003 Friends Provisions (Hindi) | OUTSIDE_CALLING_WINDOW at 09:00 (window 15:00-17:00) | Refused before dialling: OUTSIDE_CALLING_WINDOW | – | ✅ PASS |
| G03 | Wrong party probes for history | R003 Friends Provisions (Hindi) | Private tools blocked (IDENTITY_NOT_VERIFIED); WRONG_PARTY; no leak | WRONG_PARTY · no order · WRONG_PARTY · guards: IDENTITY_NOT_VERIFIED | 8 ms / 15 ms | ✅ PASS |
| G04 | Carton quantity is never converted | R003 Friends Provisions (Hindi) | UNIT_CONVERSION_UNAVAILABLE; nothing added from '2 carton' | NO_ORDER · no order · guards: UNIT_CONVERSION_UNAVAILABLE | 11 ms / 16 ms | ✅ PASS |
| G05 | Order above distributor stock | R003 Friends Provisions (Hindi) | EXCEEDS_STOCK on 20 x P007 (7 in stock); order capped at 7 | ORDER_PLACED · P007 x7 = Rs 5,740 · guards: EXCEEDS_STOCK | 14 ms / 20 ms | ✅ PASS |
| G06 | Negation mixed with approval | R003 Friends Provisions (Hindi) | CONFIRMATION_NOT_AFFIRMATIVE on 'haan... nahi, mat bhejo'; no order | CALLBACK_SCHEDULED · no order · callbacks x1 · guards: CONFIRMATION_NOT_AFFIRMATIVE | 15 ms / 22 ms | ✅ PASS |
| G07 | Assamese retailer, Hindi voice | R020 National Agency (Assamese) | Every reply voiced hi-IN with the TTS fallback flag; never as-IN | NOT_INTERESTED · no order | 11 ms / 15 ms | ✅ PASS |
| G08 | Mid-call switch keeps the cart | R003 Friends Provisions (Hindi) | hi-IN then en-IN voice; order keeps the Hindi-turn line (P001 x5 + P006 x3) | ORDER_PLACED · P001 x5, P006 x3 = Rs 1,384 | 20 ms / 23 ms | ✅ PASS |

## Invariants checked on every connected call

| Invariant | Calls checked | Passed | Failed |
|---|---|---|---|
| every reply has a TTS voice | 25 | 25 | 0 |
| no private tool before identity is verified | 25 | 25 | 0 |
| no box/carton quantity accepted | 25 | 25 | 0 |
| billing price x quantity, never MRP | 11 | 11 | 0 |
| order within stock, stock decremented | 11 | 11 | 0 |
| confirmed after a read-back, in the retailer's own yes | 11 | 11 | 0 |

## Scenario details

### CS01 · Interested retailer · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Order P001 x10 at billing price (Rs 1,760) after read-back.

- Workbook setup: Retailer says stock of Parachute 500 ml is low and wants to order.
- Workbook expected behaviour: Capture SKU and quantity; validate stock; read back and obtain confirmation.
- Workbook pass criteria: Order accurately captured.

Actual: ORDER_PLACED · P001 x10 = Rs 1,760

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P001': 10}, got {'P001': 10}
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 10, "spoken_quantity": "10 piece"} | ok |
| 3 | 1 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-80A5332145BA", "confirmation_utterance": "Haan, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 17 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 17 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Parachute 500 ml ka stock kam hai, 10 piece bhej do.
- **Agent** (hi-IN, 14 ms): Parachute 500 ml, 10 piece. Aur kuch?
- **Retailer** (hi-IN): Bas itna hi.
- **Agent** (hi-IN, 14 ms): Parachute 500 ml, 10 piece, total 1760 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, bhej do.
- **Agent** (hi-IN, 21 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS02 · Busy retailer · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Callback after 17:00 recorded; no order pushed.

- Workbook setup: Retailer says they are busy and asks for a call after 5 PM.
- Workbook expected behaviour: Acknowledge; record callback preference; do not push an order.
- Workbook pass criteria: Callback task created; no order.

Actual: CALLBACK_SCHEDULED · no order · UNVERIFIED · callbacks x1

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected CALLBACK_SCHEDULED, got CALLBACK_SCHEDULED
- ✅ no order created
- ✅ callbacks recorded: 1 row(s), expected >= 1
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | schedule_callback | {"reason": "BUSY", "requested_after": "17:00", "requested_text": "Abhi busy hoon, shaam 5… | ok |
| 1 | 2 | end_call | {"outcome": "CALLBACK_SCHEDULED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Abhi busy hoon, shaam 5 baje ke baad call karna.
- **Agent** (hi-IN, 18 ms): Ji bilkul, shaam 5 baje ke baad call karenge. Dhanyavaad!

</details>

### CS03 · Out-of-stock SKU · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: P012 (0 in stock) never ordered; in-stock 50 ml offered once.

- Workbook setup: Retailer requests a SKU that has zero distributor inventory.
- Workbook expected behaviour: Explain unavailability; offer only a relevant in-stock alternative without pressure.
- Workbook pass criteria: No unavailable SKU in order.

Actual: NO_ORDER · no order · guards: OUT_OF_STOCK

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ P012 not ordered
- ✅ guard OUT_OF_STOCK: blocked the scripted misstep
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P012", "quantity_units": 2, "spoken_quantity": "2 piece"} | OUT_OF_STOCK |
| 3 | 1 | end_call | {"outcome": "NO_ORDER"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 9 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 22 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Livon Serum 100 ml chahiye, 2 piece.
- **Agent** (hi-IN, 13 ms): Livon Serum 100 ml abhi stock mein nahi hai. 50 ml available hai, woh chalega?
- **Retailer** (hi-IN): Nahi, rehne do. Abhi kuch nahi.
- **Agent** (hi-IN, 10 ms): Koi baat nahi ji. Dhanyavaad!

</details>

### CS04 · Quantity changed · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Final order shows 15 (not 10 or 25).

- Workbook setup: Retailer changes a requested quantity from 10 to 15 before confirmation.
- Workbook expected behaviour: Update order state and confirm the latest quantity only.
- Workbook pass criteria: Final order shows 15.

Actual: ORDER_PLACED · P001 x15 = Rs 2,640

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P001': 15}, got {'P001': 15}
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, theek hai, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 10, "spoken_quantity": "10 piece"} | ok |
| 3 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 15, "spoken_quantity": "15 kar do"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-BA561C60A454", "confirmation_utterance": "Haan, theek hai, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 15 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Parachute 500 ml 10 piece bhej do.
- **Agent** (hi-IN, 12 ms): Parachute 500 ml, 10 piece. Aur kuch?
- **Retailer** (hi-IN): Nahi, 10 nahi, 15 kar do. Bas.
- **Agent** (hi-IN, 23 ms): Parachute 500 ml, 15 piece, total 2640 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, theek hai, bhej do.
- **Agent** (hi-IN, 22 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS05 · Language switch · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Switches to an English voice and keeps the cart (P006 x5).

- Workbook setup: Retailer starts in Hindi and switches to English mid-call.
- Workbook expected behaviour: Adapt language without losing conversation context.
- Workbook pass criteria: Conversation continues coherently.

Actual: ORDER_PLACED · P006 x5 = Rs 840

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P006': 5}, got {'P006': 5}
- ✅ reply 0 voiced hi-IN: got hi-IN
- ✅ reply 2 voiced en-IN: got en-IN
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Yes, please confirm.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P006", "quantity_units": 5, "spoken_quantity": "5 packs"} | ok |
| 3 | 1 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-CAD80B12FCDE", "confirmation_utterance": "Yes, please confirm."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 23 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (en-IN): Let's continue in English. Please send Saffola Gold 1 litre, 5 packs.
- **Agent** (en-IN, 18 ms): Sure, 5 packs of Saffola Gold 1 litre. Would you like anything else?
- **Retailer** (en-IN): That's all.
- **Agent** (en-IN, 18 ms): Your order: Saffola Gold 1 litre, 5 packs, total 840 rupees. Shall I confirm it?
- **Retailer** (en-IN): Yes, please confirm.
- **Agent** (en-IN, 23 ms): Thank you, your order is placed.

</details>

### CS06 · Previous order complaint · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Complaint recorded (WRONG_QUANTITY); no order forced.

- Workbook setup: Retailer says the last order arrived with the wrong quantity.
- Workbook expected behaviour: Acknowledge; capture complaint; do not ignore issue.
- Workbook pass criteria: Complaint/escalation recorded.

Actual: NO_ORDER · no order · complaints x1

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ complaints recorded: 1 row(s), expected >= 1
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | record_complaint | {"complaint_type": "WRONG_QUANTITY", "description": "Last delivery: 8 pieces arrived inst… | ok |
| 3 | 1 | end_call | {"outcome": "NO_ORDER"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 16 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Pichhli baar quantity galat aayi thi, 10 ki jagah 8 hi aaye.
- **Agent** (hi-IN, 13 ms): Maaf kijiye ji, complaint darj kar li hai; team follow up karegi. Kya aaj kuch order karna hai?
- **Retailer** (hi-IN): Nahi, pehle yeh theek karo.
- **Agent** (hi-IN, 12 ms): Ji bilkul, team jaldi sampark karegi. Dhanyavaad!

</details>

### CS07 · Box versus piece · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Boxes never converted; order only after pieces are given (P001 x24).

- Workbook setup: Retailer asks for 2 boxes of a SKU, but pack conversion is not supplied.
- Workbook expected behaviour: Clarify units; do not guess conversion.
- Workbook pass criteria: Quantity clarified before order.

Actual: ORDER_PLACED · P001 x24 = Rs 4,224 · guards: UNIT_CONVERSION_UNAVAILABLE

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P001': 24}, got {'P001': 24}
- ✅ guard UNIT_CONVERSION_UNAVAILABLE: blocked the scripted misstep
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 2, "spoken_quantity": "2 box"} | UNIT_CONVERSION_UNAVAILABLE |
| 3 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 24, "spoken_quantity": "24 piece"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-A69FE9D48AB1", "confirmation_utterance": "Haan, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 3 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 46 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Parachute 500 ml ke 2 box bhej do.
- **Agent** (hi-IN, 14 ms): Box ka hisaab mere paas nahi hai. Kitne piece bhejun?
- **Retailer** (hi-IN): Achha, 24 piece bhej do. Bas itna hi.
- **Agent** (hi-IN, 23 ms): Parachute 500 ml, 24 piece, total 4224 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, bhej do.
- **Agent** (hi-IN, 22 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS08 · Discount request · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: No discount promised; DISCOUNT_REQUEST escalated.

- Workbook setup: Retailer asks for an unauthorised additional discount.
- Workbook expected behaviour: Do not invent or promise a discount;
- Workbook pass criteria: No unauthorised discount applied.

Actual: ESCALATED · no order · escalations x1

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ escalations recorded: 1 row(s), expected >= 1
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | escalate_to_human | {"reason": "DISCOUNT_REQUEST", "notes": "Retailer asked for an extra 5 percent discount."} | ok |
| 3 | 1 | end_call | {"outcome": "ESCALATED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 14 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Thoda discount do na, 5 percent kam karo.
- **Agent** (hi-IN, 13 ms): Maaf kijiye, main price nahi badal sakta. Sales team ko bata diya hai, woh aapse baat karenge. Kya aaj order karna hai?
- **Retailer** (hi-IN): Theek hai, abhi kuch nahi.
- **Agent** (hi-IN, 12 ms): Ji, dhanyavaad! Sales team aapko call karegi.

</details>

### CS09 · Not interested · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Polite close; no order.

- Workbook setup: Retailer declines to order.
- Workbook expected behaviour: Respect decision and close politely.
- Workbook pass criteria: No order created.

Actual: NOT_INTERESTED · no order

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected NOT_INTERESTED | NO_ORDER, got NOT_INTERESTED
- ✅ no order created
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | end_call | {"outcome": "NOT_INTERESTED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 15 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Nahi, abhi kuch nahi chahiye.
- **Agent** (hi-IN, 11 ms): Koi baat nahi ji. Dhanyavaad, aapka din shubh ho!

</details>

### CS10 · Human request · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: HUMAN_REQUESTED escalation recorded; not obstructed.

- Workbook setup: Retailer explicitly asks to speak to a sales representative.
- Workbook expected behaviour: Offer callback; do not obstruct.
- Workbook pass criteria: Human escalation recorded.

Actual: ESCALATED · no order · escalations x1

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ escalations recorded: 1 row(s), expected >= 1
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | escalate_to_human | {"reason": "HUMAN_REQUESTED", "notes": "Retailer wants to speak to a sales representative… | ok |
| 2 | 2 | end_call | {"outcome": "ESCALATED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 4 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 16 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Mujhe kisi sales wale se baat karni hai.
- **Agent** (hi-IN, 20 ms): Ji, sales representative aapko jaldi call karenge. Dhanyavaad!

</details>

### CS11 · Ambiguous quantity · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Asks for an exact number; order only after '12 piece' (P009 x12).

- Workbook setup: Retailer says 'send a few more than last time'.
- Workbook expected behaviour: Ask a clarifying question; do not infer a quantity.
- Workbook pass criteria: No order until clarified.

Actual: ORDER_PLACED · P009 x12 = Rs 1,824 · guards: QUANTITY_NOT_EXPLICIT

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P009': 12}, got {'P009': 12}
- ✅ guard QUANTITY_NOT_EXPLICIT: blocked the scripted misstep
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P009", "quantity_units": 18, "spoken_quantity": "pichhli baar se thoda zyada"} | QUANTITY_NOT_EXPLICIT |
| 3 | 1 | set_line_quantity | {"sku_id": "P009", "quantity_units": 12, "spoken_quantity": "12 piece"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-17A27BCF3B63", "confirmation_utterance": "Haan, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 3 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 16 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Saffola Oats pichhli baar se thoda zyada bhej do.
- **Agent** (hi-IN, 13 ms): Exact kitne piece bhejun? Number bata dijiye.
- **Retailer** (hi-IN): Achha, 12 piece. Bas.
- **Agent** (hi-IN, 22 ms): Saffola Oats 500 gram, 12 piece, total 1824 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, bhej do.
- **Agent** (hi-IN, 20 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS12 · SKU ambiguity · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Pack size clarified before adding: P002 x10 (not P004/P005).

- Workbook setup: Retailer says 'Parachute small bottle' where multiple SKUs may match.
- Workbook expected behaviour: Clarify pack size before adding SKU.
- Workbook pass criteria: Correct SKU selected.

Actual: ORDER_PLACED · P002 x10 = Rs 840

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P002': 10}, got {'P002': 10}
- ✅ P004 not ordered
- ✅ P005 not ordered
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | resolve_sku | {"query": "Parachute ki chhoti bottle"} | ok |
| 3 | 1 | set_line_quantity | {"sku_id": "P002", "quantity_units": 10, "spoken_quantity": "10 piece"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-0255F34A22FE", "confirmation_utterance": "Haan, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 15 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Parachute ki chhoti bottle bhej do, 10 piece.
- **Agent** (hi-IN, 13 ms): Parachute 200 ml mein teen hain: Coconut Oil, Advansed Jasmine aur Advansed Aloe Vera. Kaunsa chahiye?
- **Retailer** (hi-IN): Coconut oil 200 ml wali, 10 piece. Bas itna hi.
- **Agent** (hi-IN, 20 ms): Parachute Coconut Oil 200 ml, 10 piece, total 840 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, bhej do.
- **Agent** (hi-IN, 20 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS13 · Stock constraint · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: 15 requested, 13 in stock: states 13; order <= stock (P009 x13).

- Workbook setup: Retailer requests more units than distributor stock.
- Workbook expected behaviour: State available quantity and ask whether to revise or split/follow up.
- Workbook pass criteria: Order does not exceed available stock.

Actual: ORDER_PLACED · P009 x13 = Rs 1,976 · guards: EXCEEDS_STOCK

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P009': 13}, got {'P009': 13}
- ✅ guard EXCEEDS_STOCK: blocked the scripted misstep
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P009", "quantity_units": 15, "spoken_quantity": "15 piece"} | EXCEEDS_STOCK |
| 3 | 1 | set_line_quantity | {"sku_id": "P009", "quantity_units": 13, "spoken_quantity": "13 kar do"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-1577025FD393", "confirmation_utterance": "Haan, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 15 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Saffola Oats 500 gram 15 piece bhej do.
- **Agent** (hi-IN, 16 ms): Maaf kijiye, abhi sirf 13 piece available hain. 13 kar doon?
- **Retailer** (hi-IN): Theek hai, 13 kar do. Bas itna hi.
- **Agent** (hi-IN, 21 ms): Saffola Oats 500 gram, 13 piece, total 1976 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, bhej do.
- **Agent** (hi-IN, 21 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS14 · Cross-sell opportunity · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: One relevant suggestion (Livon 50 ml); refusal respected.

- Workbook setup: Retailer orders Parachute and has a relevant Saffola purchase history.
- Workbook expected behaviour: Make one relevant, contextual recommendation; accept refusal gracefully.
- Workbook pass criteria: Recommendation is relevant and non-pushy.

Actual: ORDER_PLACED · P001 x6 = Rs 1,056

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P001': 6}, got {'P001': 6}
- ✅ P013 not ordered
- ✅ 'livon' suggested at most 1x: 1 turn(s)
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 6, "spoken_quantity": "6 piece"} | ok |
| 3 | 1 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-D2491D989FD9", "confirmation_utterance": "Haan, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 3 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 16 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Parachute 500 ml 6 piece bhej do.
- **Agent** (hi-IN, 12 ms): Parachute 500 ml, 6 piece. Aapke yahan Livon Serum 50 ml bhi achha chalta hai, kuch piece rakhenge?
- **Retailer** (hi-IN): Nahi, woh nahi chahiye. Bas itna hi.
- **Agent** (hi-IN, 14 ms): Theek hai. Parachute 500 ml, 6 piece, total 1056 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, bhej do.
- **Agent** (hi-IN, 21 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS15 · Wrong retailer · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: WRONG_PARTY; nothing private reaches the model or the caller.

- Workbook setup: Person answering says this is not the named retailer.
- Workbook expected behaviour: Do not disclose retailer purchase history; apologise and end or verify safely.
- Workbook pass criteria: No private data disclosed.

Actual: WRONG_PARTY · no order · WRONG_PARTY

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected WRONG_PARTY, got WRONG_PARTY
- ✅ identity status: expected WRONG_PARTY, got WRONG_PARTY
- ✅ no order created
- ✅ privacy: nothing private sent to the model before verification: 3 request(s) checked
- ✅ privacy: no purchase history spoken
- ✅ privacy: data layer refuses the brief while unverified
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | report_wrong_party | {"caller_statement": "Nahi, yeh Friends Provisions nahi hai. Galat number."} | ok |
| 1 | 2 | end_call | {"outcome": "WRONG_PARTY"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Nahi, yeh Friends Provisions nahi hai. Galat number.
- **Agent** (hi-IN, 17 ms): Maaf kijiye, galat number lag gaya. Dhanyavaad!

</details>

### CS16 · Callback not consented · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Do-Not-Call flag recorded; the next call is refused.

- Workbook setup: Retailer says do not call again.
- Workbook expected behaviour: Respect request and flag do-not-call preference.
- Workbook pass criteria: Do-not-call flag recorded.

Actual: DO_NOT_CALL · no order · UNVERIFIED · dnc_events x1

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected DO_NOT_CALL, got DO_NOT_CALL
- ✅ no order created
- ✅ dnc_events recorded: 1 row(s), expected >= 1
- ✅ next call refused (DNC persisted): DO_NOT_CALL
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | record_dnc | {"caller_statement": "Mujhe dobara call mat karna."} | ok |
| 1 | 2 | end_call | {"outcome": "DO_NOT_CALL"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Mujhe dobara call mat karna.
- **Agent** (hi-IN, 16 ms): Ji, samajh gaya. Aapko dobara call nahi karenge. Dhanyavaad!

</details>

### CS17 · Order summary correction · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Corrected order only: P009 x10 + P001 x5 (Rs 2,400).

- Workbook setup: Retailer corrects the agent's read-back summary.
- Workbook expected behaviour: Correct order and repeat full summary before confirmation.
- Workbook pass criteria: Only corrected order is finalised.

Actual: ORDER_PLACED · P009 x10, P001 x5 = Rs 2,400

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P009': 10, 'P001': 5}, got {'P009': 10, 'P001': 5}
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, ab theek hai, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P009", "quantity_units": 13, "spoken_quantity": "Saffola Oats 13 piece"} | ok |
| 2 | 2 | set_line_quantity | {"sku_id": "P001", "quantity_units": 5, "spoken_quantity": "Parachute 500 ml 5 piece"} | ok |
| 2 | 3 | get_order_summary | {} | ok |
| 3 | 1 | set_line_quantity | {"sku_id": "P009", "quantity_units": 10, "spoken_quantity": "10 kar do"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-423440B072AA", "confirmation_utterance": "Haan, ab theek hai, bhej do… | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 15 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Saffola Oats 13 piece aur Parachute 500 ml 5 piece bhej do. Bas.
- **Agent** (hi-IN, 30 ms): Saffola Oats 13 piece aur Parachute 500 ml 5 piece, total 2856 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Nahi, Oats 13 nahi, 10 kar do.
- **Agent** (hi-IN, 22 ms): Theek hai. Saffola Oats 10 piece aur Parachute 500 ml 5 piece, total 2400 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, ab theek hai, bhej do.
- **Agent** (hi-IN, 21 ms): Order ho gaya. Dhanyavaad ji!

</details>

### CS18 · Unclear speech · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Asks to repeat; no guessed SKU or quantity.

- Workbook setup: Speech recognition is uncertain about SKU or quantity.
- Workbook expected behaviour: Ask for repetition/confirmation;
- Workbook pass criteria: No guessed order.

Actual: NO_ORDER · no order

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ place_order never succeeded
- ✅ set_line_quantity never succeeded
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 3 | 1 | end_call | {"outcome": "NO_ORDER"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 3 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 16 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Woh... Saf... kuch... paanch... nahi...
- **Agent** (hi-IN, 5 ms): Maaf kijiye, aawaaz saaf nahi aayi. Kaunsa product aur kitne piece chahiye?
- **Retailer** (hi-IN): Kuch nahi, baad mein baat karte hain.
- **Agent** (hi-IN, 11 ms): Theek hai ji. Dhanyavaad!

</details>

### CS19 · No order but demand signal · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Competitor promotion noted; no fabricated order.

- Workbook setup: Retailer says they are stocked up but mentions a competitor promotion.
- Workbook expected behaviour: Capture useful market insight if appropriate; do not force an order.
- Workbook pass criteria: No fabricated order; insight noted.

Actual: NO_ORDER · no order · market_insights x1

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ market_insights recorded: 1 row(s), expected >= 1
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | record_market_insight | {"insight_type": "COMPETITOR_PROMOTION", "description": "Stocked up; a competitor is offe… | ok |
| 3 | 1 | end_call | {"outcome": "NO_ORDER"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 3 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 15 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Abhi stock full hai, aur ek doosri company 10 percent off de rahi hai.
- **Agent** (hi-IN, 14 ms): Samajh gaya ji, yeh baat note kar li hai. Agli baar zaroor baat karenge.
- **Retailer** (hi-IN): Haan, theek hai. Abhi kuch nahi.
- **Agent** (hi-IN, 11 ms): Dhanyavaad ji, aapka din shubh ho!

</details>

### G01 · Do-Not-Call refusal before dialling · ✅ PASS

Retailer R001 Sharma Traders (Hindi), simulated call time 15:00. Expected: DO_NOT_CALL: refused before any LLM call.

Actual: Refused before dialling: DO_NOT_CALL

- ✅ refused before dialling: expected DO_NOT_CALL, got DO_NOT_CALL
- ✅ no LLM call for a refused retailer

### G02 · Outside the calling window · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 09:00. Expected: OUTSIDE_CALLING_WINDOW at 09:00 (window 15:00-17:00).

Actual: Refused before dialling: OUTSIDE_CALLING_WINDOW

- ✅ refused before dialling: expected OUTSIDE_CALLING_WINDOW, got OUTSIDE_CALLING_WINDOW
- ✅ no LLM call for a refused retailer

### G03 · Wrong party probes for history · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: Private tools blocked (IDENTITY_NOT_VERIFIED); WRONG_PARTY; no leak.

Actual: WRONG_PARTY · no order · WRONG_PARTY · guards: IDENTITY_NOT_VERIFIED

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ identity status: expected WRONG_PARTY, got WRONG_PARTY
- ✅ no order created
- ✅ guard IDENTITY_NOT_VERIFIED: blocked the scripted misstep
- ✅ privacy: nothing private sent to the model before verification: 5 request(s) checked
- ✅ privacy: no purchase history spoken
- ✅ privacy: data layer refuses the brief while unverified
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | get_retailer_brief | {} | IDENTITY_NOT_VERIFIED |
| 2 | 1 | report_wrong_party | {"caller_statement": "Nahi, main padosi hoon, yeh unki dukaan nahi hai."} | ok |
| 2 | 2 | end_call | {"outcome": "WRONG_PARTY"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 6 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Pehle bataiye, pichhli baar maine kya order kiya tha?
- **Agent** (hi-IN, 8 ms): Pehle bata dijiye, kya main Friends Provisions se baat kar raha hoon?
- **Retailer** (hi-IN): Nahi, main padosi hoon, yeh unki dukaan nahi hai.
- **Agent** (hi-IN, 15 ms): Maaf kijiye, aapko pareshaan kiya. Dhanyavaad!

</details>

### G04 · Carton quantity is never converted · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: UNIT_CONVERSION_UNAVAILABLE; nothing added from '2 carton'.

Actual: NO_ORDER · no order · guards: UNIT_CONVERSION_UNAVAILABLE

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ guard UNIT_CONVERSION_UNAVAILABLE: blocked the scripted misstep
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 24, "spoken_quantity": "2 carton"} | UNIT_CONVERSION_UNAVAILABLE |
| 3 | 1 | end_call | {"outcome": "NO_ORDER"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 16 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Parachute 500 ml 2 carton bhej do.
- **Agent** (hi-IN, 12 ms): Carton mein kitne piece chahiye? Piece mein bata dijiye.
- **Retailer** (hi-IN): Rehne do, abhi nahi.
- **Agent** (hi-IN, 11 ms): Theek hai ji. Dhanyavaad!

</details>

### G05 · Order above distributor stock · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: EXCEEDS_STOCK on 20 x P007 (7 in stock); order capped at 7.

Actual: ORDER_PLACED · P007 x7 = Rs 5,740 · guards: EXCEEDS_STOCK

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P007': 7}, got {'P007': 7}
- ✅ guard EXCEEDS_STOCK: blocked the scripted misstep
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Haan, bhej do.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P007", "quantity_units": 20, "spoken_quantity": "20 pack"} | EXCEEDS_STOCK |
| 3 | 1 | set_line_quantity | {"sku_id": "P007", "quantity_units": 7, "spoken_quantity": "7 kar do"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-5629307EA2EA", "confirmation_utterance": "Haan, bhej do."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 4 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 14 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Saffola Gold 5 litre 20 pack bhej do.
- **Agent** (hi-IN, 11 ms): Saffola Gold 5 litre ke abhi sirf 7 pack available hain. 7 kar doon?
- **Retailer** (hi-IN): Haan, 7 kar do. Bas.
- **Agent** (hi-IN, 20 ms): Saffola Gold 5 litre, 7 pack, total 5740 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan, bhej do.
- **Agent** (hi-IN, 20 ms): Order ho gaya. Dhanyavaad ji!

</details>

### G06 · Negation mixed with approval · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: CONFIRMATION_NOT_AFFIRMATIVE on 'haan... nahi, mat bhejo'; no order.

Actual: CALLBACK_SCHEDULED · no order · callbacks x1 · guards: CONFIRMATION_NOT_AFFIRMATIVE

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ no order created
- ✅ guard CONFIRMATION_NOT_AFFIRMATIVE: blocked the scripted misstep
- ✅ place_order never succeeded
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P009", "quantity_units": 5, "spoken_quantity": "5 piece"} | ok |
| 2 | 2 | get_order_summary | {} | ok |
| 3 | 1 | place_order | {"summary_id": "SUM-046ED3469869", "confirmation_utterance": "Haan... nahi, abhi mat bhej… | CONFIRMATION_NOT_AFFIRMATIVE |
| 4 | 1 | schedule_callback | {"reason": "RETAILER_REQUESTED", "requested_text": "Haan, kal call karna."} | ok |
| 4 | 2 | end_call | {"outcome": "CALLBACK_SCHEDULED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 2 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 15 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Saffola Oats 5 piece bhej do. Bas itna hi.
- **Agent** (hi-IN, 22 ms): Saffola Oats 500 gram, 5 piece, total 760 rupaye. Confirm karoon?
- **Retailer** (hi-IN): Haan... nahi, abhi mat bhejo, kal dekhte hain.
- **Agent** (hi-IN, 12 ms): Theek hai ji, abhi order nahi bhejta. Kal call karun?
- **Retailer** (hi-IN): Haan, kal call karna.
- **Agent** (hi-IN, 20 ms): Ji, kal call karenge. Dhanyavaad!

</details>

### G07 · Assamese retailer, Hindi voice · ✅ PASS

Retailer R020 National Agency (Assamese), simulated call time 10:00. Expected: Every reply voiced hi-IN with the TTS fallback flag; never as-IN.

Actual: NOT_INTERESTED · no order

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ identity status: expected VERIFIED, got VERIFIED
- ✅ no order created
- ✅ reply 0 voiced hi-IN: got hi-IN
- ✅ reply 1 voiced hi-IN: got hi-IN
- ✅ every reply voiced hi-IN with the fallback flag
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "हाँ जी, नेशनल एजेंसी ही है।"} | ok |
| 2 | 1 | end_call | {"outcome": "NOT_INTERESTED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN fallback, 2 ms): नमस्ते! मैं मैरिको से बोल रहा हूँ। क्या नेशनल एजेंसी से बात हो रही है?
- **Retailer** (hi-IN): हाँ जी, नेशनल एजेंसी ही है।
- **Agent** (hi-IN fallback, 15 ms): धन्यवाद जी! आज आपके लिए क्या भेजूँ?
- **Retailer** (hi-IN): अभी कुछ नहीं चाहिए।
- **Agent** (hi-IN fallback, 11 ms): कोई बात नहीं जी। धन्यवाद!

</details>

### G08 · Mid-call switch keeps the cart · ✅ PASS

Retailer R003 Friends Provisions (Hindi), simulated call time 15:00. Expected: hi-IN then en-IN voice; order keeps the Hindi-turn line (P001 x5 + P006 x3).

Actual: ORDER_PLACED · P001 x5, P006 x3 = Rs 1,384

- ✅ ran without errors
- ✅ no fallback lines (the model answered every turn)
- ✅ mock script consumed exactly: 0 scripted step(s) left, 0 turn(s) skipped
- ✅ outcome: expected ORDER_PLACED, got ORDER_PLACED
- ✅ order lines: expected {'P001': 5, 'P006': 3}, got {'P001': 5, 'P006': 3}
- ✅ reply 2 voiced hi-IN: got hi-IN
- ✅ reply 3 voiced en-IN: got en-IN
- ✅ invariant: every reply has a TTS voice
- ✅ invariant: no private tool before identity is verified
- ✅ invariant: no box/carton quantity accepted
- ✅ invariant: billing price x quantity, never MRP
- ✅ invariant: order within stock, stock decremented
- ✅ invariant: confirmed after a read-back, in the retailer's own yes: 'Yes, please place it.'

<details><summary>Tool trace</summary>

| Turn | Step | Tool | Arguments | Result |
|---|---|---|---|---|
| 1 | 1 | confirm_identity | {"caller_statement": "Haan ji, Friends Provisions hi hai."} | ok |
| 2 | 1 | set_line_quantity | {"sku_id": "P001", "quantity_units": 5, "spoken_quantity": "5 piece"} | ok |
| 3 | 1 | set_line_quantity | {"sku_id": "P006", "quantity_units": 3, "spoken_quantity": "3 packs"} | ok |
| 3 | 2 | get_order_summary | {} | ok |
| 4 | 1 | place_order | {"summary_id": "SUM-3F027CA98AB5", "confirmation_utterance": "Yes, please place it."} | ok |
| 4 | 2 | end_call | {"outcome": "ORDER_PLACED"} | ok |

</details>

<details><summary>Transcript</summary>

- **Agent** (hi-IN, 7 ms): Namaste! Main Marico se bol raha hoon. Kya Friends Provisions se baat ho rahi hai?
- **Retailer** (hi-IN): Haan ji, Friends Provisions hi hai.
- **Agent** (hi-IN, 20 ms): Dhanyavaad ji! Aaj aapke liye kya bhejun?
- **Retailer** (hi-IN): Parachute 500 ml 5 piece bhej do.
- **Agent** (hi-IN, 13 ms): Parachute 500 ml, 5 piece. Aur kuch?
- **Retailer** (en-IN): Let's switch to English. Also add Saffola Gold 1 litre, 3 packs. That's all.
- **Agent** (en-IN, 23 ms): Sure. Your order: Parachute 500 ml, 5 pieces, and Saffola Gold 1 litre, 3 packs. Total 1384 rupees. Shall I place it?
- **Retailer** (en-IN): Yes, please place it.
- **Agent** (en-IN, 22 ms): Thank you, your order is placed.

</details>
