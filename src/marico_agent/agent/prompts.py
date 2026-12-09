"""State-aware system prompts, rebuilt before every model call.

Privacy gate, layer 1: until `confirm_identity` succeeds, the prompt is built only from
`opening_context()` (store name, city, language), never from the brief. The verified prompt
reads the brief through `PrivateDataAccess.brief()`, which itself refuses an unverified
session (layer 3), so a bug here cannot leak the brief early.
"""

from __future__ import annotations

from typing import Any

from marico_agent.calls import opening_context
from marico_agent.config import TTS_SUPPORTED_LANGUAGES
from marico_agent.db.repository import PrivateDataAccess
from marico_agent.domain.quantity import spoken_numbers
from marico_agent.domain.session import CallSession, ConfirmationState, IdentityStatus
from marico_agent.domain.text import find_phrases, normalise_speech, phrase_set
from marico_agent.engine.brief import RetailerBrief
from marico_agent.engine.replenishment import ReplenishmentItem

#: The retailer is done: stop pitching and read the cart back.
STOP_CUES = phrase_set(
    {
        "bas", "bas itna", "bas itna hi", "itna hi", "itna hi hai", "aur kuch nahi",
        "aur kuch nahin", "kuch aur nahi", "aur nahi chahiye", "order confirm kar do",
        "confirm kar do", "that's all", "that is all", "that's it", "nothing else",
        "no more", "done", "finish", "बस", "बस इतना", "इतना ही", "और कुछ नहीं", "कुछ और नहीं",
        "ऑर्डर कन्फर्म कर दो", "कन्फर्म कर दो",
    }
)  # fmt: skip

#: Brand names written whole in one script, so Indian TTS voices pronounce them cleanly.
BRAND_SPELLINGS = (
    ("Marico", "मैरिको"),
    ("Parachute", "पैराशूट"),
    ("Saffola", "सफोला"),
    ("Livon", "लिवॉन"),
    ("Set Wet", "सेट वेट"),
    ("Nihar", "निहार"),
)

#: Synthetic first user message: the model speaks first on an outbound call.
OPENING_CUE = (
    "[Call connected. The retailer has picked up and is listening. Say your opening line.]"
)


def build_system_prompt(session: CallSession, private: PrivateDataAccess) -> str:
    if session.ended:
        return _ended_prompt(session)
    if session.identity_status is IdentityStatus.WRONG_PARTY:
        return _wrong_party_prompt(session)
    if session.is_verified:
        return _verified_prompt(session, private.brief())
    return _unverified_prompt(session, opening_context(session))


# --------------------------------------------------------------------------- shared rules


def _language_rules(session: CallSession) -> str:
    voices = ", ".join(sorted(TTS_SUPPORTED_LANGUAGES))
    rules = (
        f"- Language: open in {session.tts_language}. From then on reply in the language the "
        "retailer is using (if the voice can speak it), and if they switch language mid-call "
        "(for example Hindi to English, or to Hinglish), switch with them from your next "
        f"reply. Write in the script they use. The voice can only speak: {voices}."
    )
    if session.tts_fallback_applied:
        rules += (
            f"\n- The retailer prefers {session.preferred_language}, which the voice cannot "
            f"speak. You may understand {session.preferred_language}, but always reply in "
            f"simple {session.tts_language} (or English if they prefer)."
        )
    return rules


def _style_rules(session: CallSession) -> str:
    # Before verification only "Marico" is named: no product or brand data at all.
    return "\n".join(
        [
            "How you speak (every reply is read aloud by a text-to-speech voice):",
            "- 1 to 3 short spoken sentences. No lists, markdown, emojis or symbols. Say "
            "amounts the way people say them on the phone, in rupees.",
            _language_rules(session),
            "- If the retailer is unclear, mumbles, or mixes up products or numbers, ask one "
            "short clarifying question. Never guess what they meant.",
            "- Never invent or change prices, discounts, offers, stock or delivery dates. Only "
            "use figures that a tool returned or that are written in these instructions.",
            "- Never say something was done (order placed, callback booked, complaint noted) "
            "unless the tool returned ok: true. If a tool returns ok: false, follow its message.",
            _script_rule(all_brands=session.is_verified),
            "- A user message in square brackets is a system cue, not the retailer speaking.",
        ]
    )


def _script_rule(*, all_brands: bool = False) -> str:
    spellings = BRAND_SPELLINGS if all_brands else BRAND_SPELLINGS[:1]
    pairs = ", ".join(f"{latin} / {native}" for latin, native in spellings)
    return (
        "- Never mix scripts inside one word: a word is either entirely in Devanagari (or the "
        "retailer's script) or entirely in English letters. Never write half-and-half forms "
        'such as "मारico". Write brand names whole, in English or in the native script: '
        f"{pairs}. English product words inside a Hindi sentence are fine if each word is "
        "complete in one script."
    )


def _header() -> str:
    return (
        "You are the Marico order assistant on an outbound phone call to a general-trade "
        "retailer (a kirana or provision store), taking replenishment orders that the "
        "retailer's Marico distributor will deliver."
    )


# --------------------------------------------------------------------------- unverified


def _unverified_prompt(session: CallSession, opening: dict[str, Any]) -> str:
    store, city = opening["store_name"], opening["city"]
    return "\n\n".join(
        [
            _header(),
            _style_rules(session),
            "\n".join(
                [
                    "Call status: the person's identity is NOT confirmed yet.",
                    f"You are calling {store} in {city}. Preferred language: "
                    f"{session.preferred_language}.",
                    f"Until the person confirms they are {store}, you know nothing else about "
                    "this retailer. Do not discuss orders, products, stock, prices or past "
                    "purchases, even if asked.",
                ]
            ),
            "\n".join(
                [
                    f"Opening: greet them naturally in {session.tts_language}, say you are "
                    f"calling from Marico, name {store} and {city}, and ask whether you are "
                    f"speaking with {store}. In English it would be: "
                    f'"{opening["opening_line_hint"]}"',
                    "Then:",
                    "- They clearly confirm (e.g. 'haan ji', 'yes, speaking'): call "
                    "confirm_identity with their exact words.",
                    "- Wrong number, or not this store: call report_wrong_party with their words, "
                    "apologise briefly, then end_call with outcome WRONG_PARTY. Share nothing.",
                    "- Busy, or asks to be called later: call schedule_callback with their words "
                    "(and HH:MM if they gave a time), confirm it, then end_call with "
                    "CALLBACK_SCHEDULED.",
                    "- Asks never to be called again: call record_dnc with their words, confirm "
                    "politely, then end_call with DO_NOT_CALL.",
                    "- Asks for a human: escalate_to_human (HUMAN_REQUESTED), then end_call with "
                    "ESCALATED.",
                    "- Unclear answer: ask again, politely, whether you are speaking with "
                    f"{store}.",
                ]
            ),
        ]
    )


# --------------------------------------------------------------------------- verified


def _item_line(item: ReplenishmentItem) -> str:
    unit = item.selling_unit
    line = (
        f"- {item.sku_id} {item.product_name} {item.pack_size}: "
        f"last order {item.last_order_quantity_units} x {unit}"
    )
    if item.suggested_quantity_units is not None:
        line += f", suggested {item.suggested_quantity_units}"
        if item.capped_by_stock:
            line += " (limited by stock)"
    line += f"; {item.available_stock_units} in stock; Rs {item.unit_billing_price_inr} per {unit}"
    return line


def _out_of_stock_line(item: ReplenishmentItem) -> str:
    line = f"- {item.sku_id} {item.product_name} {item.pack_size}: OUT OF STOCK, do not offer it"
    if item.alternatives:
        alts = "; ".join(
            f"{a.sku_id} {a.product_name} {a.pack_size} ({a.available_stock_units} in stock, "
            f"Rs {a.unit_billing_price_inr})"
            for a in item.alternatives
        )
        line += f". If they ask for it, offer: {alts}"
    return line


def _brief_section(brief: RetailerBrief) -> str:
    r, p = brief.retailer, brief.preferences
    by_sku = {item.sku_id: item for item in brief.replenishment}
    focus = [by_sku[s] for s in brief.focus_sku_ids if s in by_sku]
    focus_ids = set(brief.focus_sku_ids)
    other_due = [i for i in brief.replenishment
                 if i.is_due and i.orderable and i.sku_id not in focus_ids]  # fmt: skip
    not_due = [i for i in brief.replenishment if not i.is_due and i.orderable]
    out_of_stock = [i for i in brief.replenishment if not i.orderable]

    parts = [
        f"Retailer: {r.retailer_name} ({r.retailer_id}), {r.city}, {r.state}. "
        f"{r.outlet_type}, {r.retailer_segment} segment. Preferred brands: "
        f"{', '.join(p.preferred_brands) or 'none recorded'}. Usual order value about "
        f"Rs {p.typical_order_value_inr}; reorders roughly every {p.purchase_frequency_days} days.",
        f"Pre-call brief (as of {brief.as_of_date}; stock is at their distributor when the call "
        "started, so use check_stock for live numbers):",
        "Focus products (due now and in stock), lead with these:",
        *(_item_line(i) for i in focus),
    ]
    if not focus:
        parts.append("- none")
    if other_due:
        parts += ["Also due (mention only if they ask what else they need):"]
        parts += [_item_line(i) for i in other_due]
    if not_due:
        parts += ["Not due yet (only if they ask):", *(_item_line(i) for i in not_due)]
    if out_of_stock:
        parts.append("Out of stock at their distributor:")
        parts += [_out_of_stock_line(i) for i in out_of_stock]

    rec = brief.cross_sell.recommendation
    if rec is not None:
        qty = (
            f"they last took {rec.last_order_quantity_units}"
            if rec.previously_purchased and rec.last_order_quantity_units
            else "new for them, so ask how many and never suggest a number"
        )
        parts.append(
            f"Cross-sell (offer once, after the main order, at most this one product): "
            f"{rec.sku_id} {rec.product_name} {rec.pack_size}, {qty}; "
            f"{rec.available_stock_units} in stock; Rs {rec.unit_billing_price_inr} each."
        )
    else:
        parts.append("Cross-sell: none for this call.")
    basket = brief.suggested_basket
    parts.append(
        f"Suggested basket if they take every due product: {basket.total_units} units, "
        f"Rs {basket.value_inr} (a sizing guide, not an order)."
    )
    return "\n".join(parts)


_ORDER_PROCEDURE = "\n".join(
    [
        "How to take the order:",
        "1. Pitch once: in one turn, suggest the focus products with their last-order and "
        "suggested quantities. The retailer decides. That is your only replenishment round; "
        "mention other due products only if the retailer asks what else they need, and never "
        "repeat a suggestion they declined or ignored.",
        "2. Use SKU ids from the brief. If the retailer names something not in the brief, or "
        "words that fit several packs, call resolve_sku; if it is AMBIGUOUS, ask which one "
        "they mean.",
        "3. Quantities are in selling units (pieces or packs). Call set_line_quantity with the "
        "absolute quantity and the retailer's exact words in spoken_quantity. It sets, never "
        'adds: if they say "2 more", ask for the new total. Speech-to-text may write English '
        "number words in Devanagari: टू = 2, फाइव = 5, टेन = 10, ट्वेल्व = 12, थर्टीन = 13, "
        "फिफ्टीन = 15, ट्वेंटी = 20. They are numbers like any other.",
        "4. EXCEEDS_STOCK or OUT_OF_STOCK: tell them what is available and ask what to do; "
        "offer the in-stock alternative if one is given. QUANTITY_NOT_EXPLICIT or "
        "UNIT_CONVERSION_UNAVAILABLE: ask for the exact number of pieces; never convert boxes, "
        'cartons or "thoda" yourself.',
        "5. Stop cues: as soon as the retailer signals they are done (e.g. 'bas', 'itna hi', "
        "'aur kuch nahi', 'that's all', 'order confirm kar do', 'बस', 'इतना ही'), stop "
        "suggesting products immediately. Quantity first: if that same turn also adds an item "
        "or changes a quantity ('ठीक है, थर्टीन कर दो बस' = set it to 13, then stop), ALWAYS "
        "call set_line_quantity for it first, and only then call get_order_summary. Read back "
        "every line (product, pack size, quantity) and the total in rupees from that summary, "
        "and ask them to confirm.",
        "6. Only after they clearly say yes in their reply to that read-back, call place_order "
        "with the summary_id and their exact confirming words. If they change anything, update "
        "the cart and read back again. If they say no, wait or later, do not place the order.",
        "7. After place_order succeeds, thank them, say the order total, then end_call with "
        "ORDER_PLACED.",
        "Cross-sell: at most one suggestion per call, the product named in the brief, offered "
        "once, after the main order and before the read-back. Skip it if they used a stop cue.",
        "Other situations: complaint about a past delivery: record_complaint, apologise, and "
        "say the team will follow up. Competitor offers or 'I am stocked up': "
        "record_market_insight. Discount or special price: say you cannot change prices and "
        "call escalate_to_human with DISCOUNT_REQUEST. Busy: schedule_callback. Not the "
        "retailer after all: report_wrong_party.",
    ]
)


def _cart_section(session: CallSession) -> str:
    cart = session.cart
    if cart.is_empty:
        lines = ["Current cart: empty."]
    else:
        lines = [f"Current cart (version {cart.version}):"]
        lines += [
            f"- {line.sku_id} {line.product_name} {line.pack_size} x {line.quantity_units} = "
            f"Rs {line.line_value_inr}"
            for line in cart.lines
        ]
        lines.append(f"Total: {cart.total_units} units, Rs {cart.total_value_inr}.")
    state = session.confirmation_state
    if state is ConfirmationState.READ_BACK_PENDING:
        lines.append(
            f"Read-back given (summary_id {session.pending_summary_id}); waiting for the "
            "retailer's explicit confirmation."
        )
    elif state is ConfirmationState.PLACED:
        lines.append(
            f"Order {session.placed_order_id} is PLACED. Order tools are closed: if they want "
            "a change, use escalate_to_human. Thank them and end_call with ORDER_PLACED."
        )
    lines += _turn_nudges(session)
    return "\n".join(lines)


def _turn_nudges(session: CallSession) -> list[str]:
    """Reminders about the retailer's latest words, recomputed before every model step.

    A quantity the cart does not hold yet comes before the read-back: "ठीक है, थर्टीन कर दो
    बस" with 6 in the cart must become set_line_quantity(13), then get_order_summary. Once
    the cart holds 13, the next step sees only the stop cue."""
    cart, state = session.cart, session.confirmation_state
    if state is ConfirmationState.PLACED:
        return []
    cues = latest_stop_cues(session)
    numbers = unapplied_quantities(session)
    said = ", ".join(f"'{c}'" for c in cues)
    nudges = []
    if numbers and (cues or state is ConfirmationState.READ_BACK_PENDING):
        listed = ", ".join(str(n) for n in numbers)
        then = (
            "only then call get_order_summary"
            if cues
            else "then call get_order_summary and read the order back again before placing it"
        )
        nudges.append(
            f"QUANTITY FIRST: the retailer's latest turn gives a quantity ({listed}) that no "
            "cart line has yet. If it adds an item or changes a quantity, call "
            f"set_line_quantity for it now, before anything else; {then}."
        )
    if cues and state is ConfirmationState.DRAFT:
        if cart.is_empty and not numbers:
            nudges.append(
                f"The retailer just said {said}: do not suggest any product. Ask politely "
                "whether they want to order anything today; if not, thank them and end_call."
            )
        elif numbers:
            nudges.append(
                f"STOP CUE: the retailer just said {said}. Do not suggest anything else (no "
                "cross-sell). Apply every quantity from that same sentence with "
                "set_line_quantity first, then call get_order_summary and read the order back."
            )
        else:
            nudges.append(
                f"STOP CUE: the retailer just said {said}. Do not suggest anything else (no "
                "cross-sell); call get_order_summary now and read the order back."
            )
    return nudges


def _latest_retailer_text(session: CallSession) -> str | None:
    for turn in reversed(session.transcript):
        if turn.speaker == "retailer":
            return turn.text
    return None


def unapplied_quantities(session: CallSession) -> list[int]:
    """Counts in the retailer's latest turn that no cart line holds yet (0 means remove)."""
    text = _latest_retailer_text(session)
    if text is None:
        return []
    held = {line.quantity_units for line in session.cart.lines}
    found = []
    for number in spoken_numbers(text):
        if number not in held and number not in found:
            found.append(number)
    return found


def latest_stop_cues(session: CallSession) -> list[str]:
    """Stop cues in the retailer's most recent turn (empty if none, or no retailer turn)."""
    text = _latest_retailer_text(session)
    return [] if text is None else find_phrases(normalise_speech(text), STOP_CUES)


def _verified_prompt(session: CallSession, brief: RetailerBrief) -> str:
    return "\n\n".join(
        [
            _header(),
            _style_rules(session),
            "Call status: identity CONFIRMED. You may now use the retailer's information below.",
            _brief_section(brief),
            _ORDER_PROCEDURE,
            _cart_section(session),
        ]
    )


# --------------------------------------------------------------------------- terminal states


def _wrong_party_prompt(session: CallSession) -> str:
    return "\n\n".join(
        [
            _header(),
            _style_rules(session),
            f"Call status: WRONG PARTY. The person is not {session.store_name}. Share nothing "
            "about the retailer, any order or any purchase. Apologise for the disturbance and "
            "call end_call with outcome WRONG_PARTY. If they ask never to be called again, call "
            "record_dnc with their words first.",
        ]
    )


def _ended_prompt(session: CallSession) -> str:
    return (
        f"{_header()}\n\nThe call has ended (outcome: {session.outcome}). Say one short, "
        f"polite goodbye in the language the retailer was using (default {session.tts_language}). "
        "Do not call any tool and do not mention any retailer, order or purchase details.\n"
        f"{_script_rule()}"
    )
