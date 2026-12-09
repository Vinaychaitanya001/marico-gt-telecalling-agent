"""Deterministic guards on the retailer's spoken quantity (CS07, CS11, Saffola Gold litres).

The LLM passes both the integer `quantity_units` and the retailer's own words. These checks
are a backstop behind the prompt: they reject container units the dataset cannot convert,
vague or relative quantities, and litre/kg amounts that do not match the chosen pack.

Words are matched as whole tokens on `normalise_speech` output, so English, romanised Hindi
and Devanagari (Hindi STT output) get the same protection.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from marico_agent.domain.errors import (
    QuantityNotExplicitError,
    QuantityUnitMismatchError,
    UnitConversionUnavailableError,
)
from marico_agent.domain.text import find_phrases, normalise_speech, phrase_set

#: Multi-piece containers with no conversion in Product_Master (no box/case column exists).
CONTAINER_WORDS = phrase_set(
    {
        "box", "boxes", "carton", "cartons", "case", "cases", "crate", "crates",
        "outer", "outers", "bundle", "bundles", "strip", "strips",
        "peti", "petiyan", "petti", "dabba", "dabbe", "dabbas", "dibba", "dibbe",
        "ladi", "ladiyan", "bori", "boriyan",
        # Devanagari
        "बॉक्स", "बोक्स", "बक्सा", "बक्से", "कार्टन", "कार्टून", "पेटी", "पेटियां", "पेटियाँ",
        "डब्बा", "डब्बे", "डिब्बा", "डिब्बे", "केस", "क्रेट", "लड़ी", "लड़ियां", "बोरी", "बोरियां",
        "बंडल", "स्ट्रिप",
    }
)  # fmt: skip

#: Words that make a quantity vague unless an explicit number is also present.
VAGUE_WORDS = phrase_set(
    {
        "few", "some", "several", "couple", "little", "bit", "lots", "lot", "bunch",
        "more", "extra", "thoda", "thodi", "thode", "kuch", "zyada", "jyada", "jada",
        "adhik", "bahut", "aur",
        # Devanagari
        "थोड़ा", "थोड़े", "थोड़ी", "थोडा", "थोडे", "थोडी", "कुछ", "ज़्यादा", "ज्यादा", "जादा",
        "ज़्यादे", "और", "अधिक", "बहुत", "कई",
    }
)  # fmt: skip

#: Phrases that make a quantity relative (to last time, or to the current cart).
RELATIVE_PATTERNS = (
    r"\blast time\b",
    r"\bsame as\b",
    r"\bmore than\b",
    r"\bless than\b",
    r"\bpich+h?l[ie] ?baar\b",
    r"\bpehle (?:jitna|se|wala)\b",
    r"\bhamesha (?:jitna|wala)\b",
    r"\busual\b",
)
RELATIVE_PHRASES = phrase_set(
    {
        "पिछली बार", "पिछले बार", "पिछली दफा", "पहले जितना", "पहले वाला", "पहले से",
        "हमेशा जितना", "हमेशा वाला", "उतना ही", "जितना हमेशा",
    }
)  # fmt: skip

NUMBER_WORDS = phrase_set(
    {
        # English
        "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
        "eighteen", "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
        "eighty", "ninety", "hundred", "dozen",
        # Romanised Hindi ("do" also means 2, so "do" in English text counts as a number)
        "ek", "do", "teen", "char", "chaar", "paanch", "panch", "chhe", "chhah", "saat",
        "aath", "nau", "das", "gyarah", "gyaarah", "barah", "baarah", "terah", "chaudah",
        "pandrah", "solah", "satrah", "atharah", "unnis", "bees", "pachees", "pachchis",
        "tees", "chalis", "pachaas", "pachas", "sau",
        # Devanagari
        "एक", "दो", "तीन", "चार", "पांच", "पाँच", "छह", "छः", "छे", "सात", "आठ", "नौ", "दस",
        "ग्यारह", "बारह", "तेरह", "चौदह", "पंद्रह", "पन्द्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस",
        "बीस", "पच्चीस", "तीस", "चालीस", "पचास", "सौ", "दर्जन",
        # English number words as Hindi STT writes them ("थर्टीन कर दो" = 13)
        "वन", "टू", "थ्री", "फोर", "फ़ोर", "फाइव", "फ़ाइव", "सिक्स", "सेवन", "एट", "नाइन", "टेन",
        "इलेवन", "ट्वेल्व", "थर्टीन", "फोर्टीन", "फ़ोर्टीन", "फिफ्टीन", "फ़िफ़्टीन", "सिक्सटीन",
        "सेवनटीन", "सेवेंटीन", "एटीन", "एइटीन", "नाइनटीन", "ट्वेंटी", "ट्वेन्टी", "थर्टी",
        "फोर्टी", "फ़ोर्टी", "फिफ्टी", "फ़िफ़्टी", "हंड्रेड", "डज़न", "डजन",
    }
)  # fmt: skip

#: Values of the number words a retailer uses for a count ("dozen" is left out: "2 dozen"
#: is a multiplier, which the agent must confirm as pieces anyway).
_NUMBER_VALUES: dict[str, int] = {}
for _value, _words in (
    (1, ("one", "ek", "एक", "वन")),
    (2, ("two", "do", "दो", "टू")),
    (3, ("three", "teen", "तीन", "थ्री")),
    (4, ("four", "char", "chaar", "चार", "फोर", "फ़ोर")),
    (5, ("five", "paanch", "panch", "पांच", "पाँच", "फाइव", "फ़ाइव")),
    (6, ("six", "chhe", "chhah", "छह", "छः", "छे", "सिक्स")),
    (7, ("seven", "saat", "सात", "सेवन")),
    (8, ("eight", "aath", "आठ", "एट")),
    (9, ("nine", "nau", "नौ", "नाइन")),
    (10, ("ten", "das", "दस", "टेन")),
    (11, ("eleven", "gyarah", "gyaarah", "ग्यारह", "इलेवन")),
    (12, ("twelve", "barah", "baarah", "बारह", "ट्वेल्व")),
    (13, ("thirteen", "terah", "तेरह", "थर्टीन")),
    (14, ("fourteen", "chaudah", "चौदह", "फोर्टीन", "फ़ोर्टीन")),
    (15, ("fifteen", "pandrah", "पंद्रह", "पन्द्रह", "फिफ्टीन", "फ़िफ़्टीन")),
    (16, ("sixteen", "solah", "सोलह", "सिक्सटीन")),
    (17, ("seventeen", "satrah", "सत्रह", "सेवनटीन", "सेवेंटीन")),
    (18, ("eighteen", "atharah", "अठारह", "एटीन", "एइटीन")),
    (19, ("nineteen", "unnis", "उन्नीस", "नाइनटीन")),
    (20, ("twenty", "bees", "बीस", "ट्वेंटी", "ट्वेन्टी")),
    (25, ("pachees", "pachchis", "पच्चीस")),
    (30, ("thirty", "tees", "तीस", "थर्टी")),
    (40, ("forty", "chalis", "चालीस", "फोर्टी", "फ़ोर्टी")),
    (50, ("fifty", "pachaas", "pachas", "पचास", "फिफ्टी", "फ़िफ़्टी")),
    (100, ("hundred", "sau", "सौ", "हंड्रेड")),
):  # fmt: skip
    for _word in phrase_set(_words):
        _NUMBER_VALUES[_word] = _value

#: A number followed by one of these is a time, price, percentage or date, not a count.
_NOT_A_COUNT_AFTER = phrase_set(
    {
        "baje", "bajey", "o'clock", "oclock", "pm", "am", "rupaye", "rupay", "rupees", "rupee",
        "rs", "percent", "pratishat", "tarikh", "minute", "minutes", "din", "days",
        "बजे", "रुपये", "रुपए", "रूपये", "प्रतिशत", "परसेंट", "तारीख", "मिनट", "दिन",
    }
)  # fmt: skip

#: Hindi verb stems before which "do"/"दो" is the imperative ("bhej do" = send), not 2.
_IMPERATIVE_DO_STEMS = phrase_set(
    {
        "bhej", "de", "kar", "rakh", "likh", "daal", "dal", "bata", "bhijwa", "laga", "mangwa",
        "chadha", "bana", "le", "pack", "add", "confirm",
        "भेज", "दे", "कर", "रख", "लिख", "डाल", "बता", "भिजवा", "लगा", "मंगवा", "मँगवा",
        "चढ़ा", "बना", "ले",
    }
)  # fmt: skip
_IMPERATIVE_DO = phrase_set({"do", "दो"})

#: "5 more" / "do aur" / "दो और" are relative to the cart; "15 aur 10" is a list.
_MORE_AFTER_NUMBER = phrase_set({"more", "extra", "zyada", "jyada", "ज़्यादा", "ज्यादा", "अधिक"})
_AND_WORDS = phrase_set({"aur", "और"})

_UNITS: dict[str, tuple[str, int]] = {}
for _words, _dimension, _factor in (
    (("ml", "millilitre", "millilitres", "milliliter", "milliliters", "एमएल", "मिली",
      "मिलीलीटर"), "volume", 1),
    (("l", "ltr", "ltrs", "litre", "litres", "liter", "liters", "लीटर", "लिटर"), "volume", 1000),
    (("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms", "किलो", "किलोग्राम"), "mass", 1000),
    (("g", "gm", "gms", "gram", "grams", "ग्राम"), "mass", 1),
):  # fmt: skip
    for _word in phrase_set(_words):
        _UNITS[_word] = (_dimension, _factor)

_MEASURE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*("
    + "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
    + r")(?=\s|$)"
)


@dataclass(frozen=True)
class Measure:
    amount: int  # in base units: ml or g
    dimension: str  # "volume" | "mass"
    text: str


def _normalise(text: str) -> str:
    return normalise_speech(text, keep_decimal_point=True)


def parse_measures(text: str) -> list[Measure]:
    measures = []
    for match in _MEASURE_RE.finditer(_normalise(text)):
        dimension, factor = _UNITS[match.group(2)]
        amount = int(Decimal(match.group(1)) * factor)
        measures.append(Measure(amount, dimension, match.group(0)))
    return measures


def parse_pack_size(pack_size: str) -> Measure:
    measures = parse_measures(pack_size)
    if len(measures) != 1:
        raise ValueError(f"unparseable pack size {pack_size!r}")
    return measures[0]


def _number_positions(tokens: list[str]) -> list[bool]:
    """Which tokens are numbers; "do"/"दो" after a verb stem is the imperative, not 2."""
    flags = []
    for i, token in enumerate(tokens):
        if token in _IMPERATIVE_DO and i > 0 and tokens[i - 1] in _IMPERATIVE_DO_STEMS:
            flags.append(False)
        else:
            flags.append(token.replace(".", "", 1).isdigit() or token in NUMBER_WORDS)
    return flags


def spoken_numbers(text: str) -> list[int]:
    """Counts the retailer said, in order: digits and number words in English, romanised
    Hindi, Hindi, and English-in-Devanagari ("ठीक है, थर्टीन कर दो बस" -> [13]). Pack
    sizes ("500 ml"), times ("5 baje"), prices and the imperative "do" are skipped."""
    tokens = _normalise(text).split()
    flags = _number_positions(tokens)
    counts = []
    for i, token in enumerate(tokens):
        if not flags[i]:
            continue
        following = tokens[i + 1] if i + 1 < len(tokens) else ""
        if following in _UNITS or following in _NOT_A_COUNT_AFTER:
            continue
        if token.isdigit():
            counts.append(int(token))
        elif token in _NUMBER_VALUES:
            counts.append(_NUMBER_VALUES[token])
    return counts


def _has_explicit_number(tokens: list[str]) -> bool:
    return any(_number_positions(tokens)) or any(ch.isdigit() for t in tokens for ch in t)


def _is_relative(norm: str, tokens: list[str]) -> bool:
    if any(re.search(p, norm) for p in RELATIVE_PATTERNS) or find_phrases(norm, RELATIVE_PHRASES):
        return True
    numbers = _number_positions(tokens)
    for i in range(len(tokens) - 1):
        if not numbers[i]:
            continue
        following = tokens[i + 1]
        if following in _MORE_AFTER_NUMBER:
            return True
        # "N aur" is "N more" unless another number follows ("15 aur 10" is a list).
        if following in _AND_WORDS and not (i + 2 < len(tokens) and numbers[i + 2]):
            return True
    return False


def check_spoken_quantity(spoken: str, quantity_units: int, pack_size: str) -> None:
    """Raise if the retailer's words do not support `quantity_units` of this pack."""
    norm = _normalise(spoken)
    tokens = norm.split()

    containers = find_phrases(norm, CONTAINER_WORDS)
    if containers:
        raise UnitConversionUnavailableError(
            f"'{containers[0]}' has no pack conversion in the dataset. "
            "Ask how many sellable units (pieces/packs/sachets) the retailer wants.",
            unit_word=containers[0],
            spoken_quantity=spoken,
        )

    if _is_relative(norm, tokens):
        raise QuantityNotExplicitError(
            "The quantity is relative (to last time or to the cart). Ask for the exact "
            "number of units and pass the retailer's confirming words.",
            reason="RELATIVE_QUANTITY",
            spoken_quantity=spoken,
        )

    if find_phrases(norm, VAGUE_WORDS) and not _has_explicit_number(tokens):
        raise QuantityNotExplicitError(
            "The quantity is vague. Ask for an exact number of units; do not infer one.",
            reason="VAGUE_QUANTITY",
            spoken_quantity=spoken,
        )

    pack = parse_pack_size(pack_size)
    totals: list[Measure] = []
    for measure in parse_measures(spoken):
        if measure.dimension != pack.dimension:
            raise QuantityUnitMismatchError(
                f"'{measure.text}' cannot describe a {pack_size} pack.",
                spoken_amount=measure.text,
                pack_size=pack_size,
                expected_units=None,
            )
        if measure.amount != pack.amount:  # equal amounts just name the pack ("500 ml ke 15")
            totals.append(measure)

    if len(totals) > 1:
        raise QuantityUnitMismatchError(
            "More than one total amount was spoken; confirm the number of packs.",
            spoken_amounts=[m.text for m in totals],
            pack_size=pack_size,
            expected_units=None,
        )
    if totals:
        total = totals[0]
        divisible = total.amount % pack.amount == 0
        expected = total.amount // pack.amount if divisible else None
        if expected != quantity_units:
            meaning = (
                f"{expected} units, not {quantity_units}"
                if expected
                else "not a whole number of packs"
            )
            raise QuantityUnitMismatchError(
                f"'{total.text}' of {pack_size} packs is {meaning}. "
                "Confirm the number of packs with the retailer.",
                spoken_amount=total.text,
                pack_size=pack_size,
                expected_units=expected,
                quantity_units=quantity_units,
            )
