"""Lightweight guard against placing an order on a refusal or a deferral.

`place_order` already requires the quoted words to appear in a retailer turn after the
latest read-back. This adds a word-level check on those words (and on the whole turn they
came from):

* a clear refusal/deferral ("nahi", "ruko", "baad mein", "नहीं", "रुको") with no approval
  word ("haan", "theek hai", "bhej do", "हाँ") is rejected;
* a negated instruction to send/place ("mat bhejo", "abhi nahi", "cancel", "मत भेजो") is
  rejected even next to an approval word: "theek hai, abhi mat bhejo" is still a no.

It fails closed: a mixed or unclear answer costs one more question, never a wrong order.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from marico_agent.domain.text import find_phrases, normalise_speech, phrase_set

#: Refusal or deferral words. Rejected unless an approval word is also present.
REFUSAL_WORDS = phrase_set(
    {
        "no", "nope", "nah", "na", "nahi", "nahin", "nai", "wait", "hold", "hold on", "stop",
        "later", "ruko", "ruk", "ruk jao", "rukiye", "baad mein", "baad me",
        "baad main", "ek minute", "ek min", "sochta", "sochti", "soch ke", "let me think",
        "नहीं", "नही", "ना", "मत", "रुको", "रुकिए", "रुकिये", "रुक", "बाद में", "एक मिनट",
        "सोचता", "सोचती", "सोच के", "वेट",
    }
)  # fmt: skip

#: Negated instructions about this order. Rejected even when an approval word is present.
STRONG_REFUSAL_PHRASES = phrase_set(
    {
        "mat bhejo", "mat bhejna", "mat bhejiye", "mat karo", "mat karna", "mat kijiye",
        "abhi nahi", "abhi nahin", "not now", "don't send", "dont send", "do not send",
        "don't place", "dont place", "do not place", "don't confirm", "do not confirm",
        "cancel", "cancel karo", "cancel kar do",
        "मत भेजो", "मत भेजना", "मत भेजिए", "मत करो", "मत करना", "मत कीजिए", "अभी नहीं",
        "कैंसल", "रद्द",
    }
)  # fmt: skip

#: Explicit approval. Bare "ji"/"जी" is excluded: "ji nahi" means "no".
APPROVAL_WORDS = phrase_set(
    {
        "haan", "han", "haa", "ha", "haanji", "hanji", "haan ji", "ji haan", "yes", "yeah",
        "yep", "ok", "okay", "okk", "theek", "thik", "theek hai", "thik hai", "confirm",
        "confirmed", "kar do", "kardo", "kar dijiye", "bhej do", "bhejdo", "bhejo",
        "bhej dijiye", "done", "sure", "bilkul", "chalega", "sahi hai", "perfect", "go ahead",
        "proceed", "place it", "no problem", "koi baat nahi", "koi dikkat nahi",
        "koi problem nahi",
        "हाँ", "हां", "हा", "जी हाँ", "जी हां", "हाँ जी", "हां जी", "ठीक", "ठीक है", "कन्फर्म",
        "भेज दो", "भेजो", "भेज दीजिए", "कर दो", "कर दीजिए", "बिल्कुल", "चलेगा", "सही है",
        "कोई बात नहीं",
    }
)  # fmt: skip


@dataclass(frozen=True)
class ConfirmationCheck:
    affirmative: bool
    refusal_words: list[str] = field(default_factory=list)
    approval_words: list[str] = field(default_factory=list)
    strong_refusal: bool = False


def assess_confirmation(text: str) -> ConfirmationCheck:
    """Whether `text` may stand as the retailer's approval of the read-back."""
    norm = normalise_speech(text)
    strong = find_phrases(norm, STRONG_REFUSAL_PHRASES)
    refusals = find_phrases(norm, REFUSAL_WORDS)
    approvals = find_phrases(norm, APPROVAL_WORDS)
    affirmative = not strong and not (refusals and not approvals)
    return ConfirmationCheck(
        affirmative=affirmative,
        refusal_words=strong or refusals,
        approval_words=approvals,
        strong_refusal=bool(strong),
    )
