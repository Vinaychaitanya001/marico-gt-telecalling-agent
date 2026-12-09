"""Catalogue tools: deterministic SKU resolution (CS12), stock checks (CS03) and product info."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from marico_agent.domain.models import ProductRow
from marico_agent.domain.quantity import parse_measures, parse_pack_size
from marico_agent.domain.text import normalise_speech
from marico_agent.engine.alternatives import find_alternatives
from marico_agent.tools.schemas import ResolveSkuInput, SkuInput, ToolContext

MAX_CANDIDATES = 6

BRAND_WORDS = {
    "parachute": "Parachute",
    "saffola": "Saffola",
    "safola": "Saffola",
    "livon": "Livon",
    "setwet": "Set Wet",
    "nihar": "Nihar",
}
#: Spoken word -> text that must appear in Product_Name.
PRODUCT_WORDS = {
    "gold": "gold", "active": "active", "oats": "oats", "oat": "oats", "masala": "masala",
    "honey": "honey", "shahad": "honey", "shehad": "honey", "peanut": "peanut",
    "butter": "butter", "serum": "serum", "gel": "gel", "deo": "deodorant",
    "deodorant": "deodorant", "cream": "cream", "jasmine": "jasmine", "chameli": "jasmine",
    "aloe": "aloe", "vera": "aloe", "coconut": "coconut", "nariyal": "coconut",
    "naturals": "naturals", "advansed": "advansed", "advanced": "advansed",
}  # fmt: skip
OIL_WORDS = {"oil", "tel", "tail"}
OIL_CATEGORIES = {"Coconut oil", "Edible oil"}
BOTTLE_WORDS = {"bottle", "bottles", "botal", "shishi"}
SMALL_WORDS = {"small", "chhota", "chota", "chhoti", "choti", "chhote", "chote", "mini"}
LARGE_WORDS = {"big", "large", "bada", "badi", "bade", "jumbo"}

# Devanagari aliases: Hindi speech-to-text returns brand and product words in native script.
BRAND_WORDS.update(
    {"पैराशूट": "Parachute", "सफोला": "Saffola", "सफ़ोला": "Saffola", "लिवॉन": "Livon",
     "लिवोन": "Livon", "निहार": "Nihar"}
)  # fmt: skip
PRODUCT_WORDS.update(
    {"गोल्ड": "gold", "एक्टिव": "active", "ओट्स": "oats", "मसाला": "masala", "शहद": "honey",
     "हनी": "honey", "पीनट": "peanut", "बटर": "butter", "सीरम": "serum", "जेल": "gel",
     "डियो": "deodorant", "क्रीम": "cream", "चमेली": "jasmine", "जैस्मिन": "jasmine",
     "एलो": "aloe", "वेरा": "aloe", "नारियल": "coconut", "नेचुरल्स": "naturals"}
)  # fmt: skip
OIL_WORDS |= {"तेल"}
BOTTLE_WORDS |= {"बोतल", "शीशी"}
SMALL_WORDS |= {"छोटा", "छोटी", "छोटे"}
LARGE_WORDS |= {"बड़ा", "बड़ी", "बड़े"}
# Keys must match normalise_speech output (NFC splits nukta letters such as "ड़").
BRAND_WORDS = {normalise_speech(k): v for k, v in BRAND_WORDS.items()}
PRODUCT_WORDS = {normalise_speech(k): v for k, v in PRODUCT_WORDS.items()}
OIL_WORDS, BOTTLE_WORDS, SMALL_WORDS, LARGE_WORDS = (
    {normalise_speech(w) for w in words}
    for words in (OIL_WORDS, BOTTLE_WORDS, SMALL_WORDS, LARGE_WORDS)
)

MatchStatus = Literal["EXACT", "AMBIGUOUS", "NO_MATCH"]


@dataclass
class SkuMatch:
    status: MatchStatus
    sku_ids: list[str]
    notes: list[str] = field(default_factory=list)


def _normalise(text: str) -> str:
    norm = normalise_speech(text, keep_decimal_point=True)
    return norm.replace("set wet", "setwet").replace("सेट वेट", "setwet")


def match_skus(query: str, products: dict[str, ProductRow]) -> SkuMatch:
    """Filter the catalogue by brand, product words, oil/bottle hints, pack size and size words.

    A spoken amount that is not a pack size ("Saffola Gold 10 litre") does not filter: it may
    be a total quantity, so every pack stays a candidate and a note says so.
    """
    tokens = _normalise(query).split()
    brands = {BRAND_WORDS[t] for t in tokens if t in BRAND_WORDS}
    words = {PRODUCT_WORDS[t] for t in tokens if t in PRODUCT_WORDS}
    oil = any(t in OIL_WORDS for t in tokens)
    bottle = any(t in BOTTLE_WORDS for t in tokens)
    small = any(t in SMALL_WORDS for t in tokens)
    large = any(t in LARGE_WORDS for t in tokens)
    measures = parse_measures(query)

    if not (brands or words or oil or measures):
        return SkuMatch("NO_MATCH", [], ["Nothing in the query names a Marico product."])

    notes: list[str] = []
    candidates = sorted(products.values(), key=lambda p: p.sku_id)
    if brands:
        candidates = [p for p in candidates if p.brand in brands]
    for word in sorted(words):
        candidates = [p for p in candidates if word in p.product_name.casefold()]
    if oil:
        candidates = [p for p in candidates if p.category in OIL_CATEGORIES]
    if bottle:
        candidates = [p for p in candidates if parse_pack_size(p.pack_size).dimension == "volume"]

    if measures and candidates:
        sized = [
            p
            for p in candidates
            if any(
                (m.amount, m.dimension)
                == (parse_pack_size(p.pack_size).amount, parse_pack_size(p.pack_size).dimension)
                for m in measures
            )
        ]
        if sized:
            candidates = sized
        else:
            spoken = ", ".join(m.text for m in measures)
            notes.append(
                f"'{spoken}' is not a pack size of these products; it may be a total quantity. "
                "Confirm the pack size, then the number of packs."
            )

    if (small or large) and len(candidates) > 1:
        kept: list[ProductRow] = []
        for dimension in ("volume", "mass"):
            group = [p for p in candidates if parse_pack_size(p.pack_size).dimension == dimension]
            if group:
                amounts = [parse_pack_size(p.pack_size).amount for p in group]
                target = min(amounts) if small else max(amounts)
                kept += [p for p in group if parse_pack_size(p.pack_size).amount == target]
        candidates = sorted(kept, key=lambda p: p.sku_id)

    ids = [p.sku_id for p in candidates]
    status: MatchStatus = "NO_MATCH" if not ids else "EXACT" if len(ids) == 1 else "AMBIGUOUS"
    return SkuMatch(status, ids, notes)


def stock_view(ctx: ToolContext, sku_id: str) -> dict[str, Any]:
    product = ctx.repo.get_product(sku_id)
    stock = ctx.repo.get_stock(ctx.session.distributor_id, sku_id)
    available = stock.available_stock_units
    view: dict[str, Any] = {
        "sku_id": sku_id,
        "product": product.display_name,
        "available_stock_units": available,
        "stock_status": stock.stock_status,
        "orderable": available > 0,
        "max_orderable_units": available,
    }
    if available == 0:
        history = ctx.private.history_by_sku()
        view["alternatives"] = [
            a.model_dump()
            for a in find_alternatives(
                sku_id,
                ctx.products,
                ctx.repo.stock_for_distributor(ctx.session.distributor_id),
                set(history),
            )
        ]
    return view


def resolve_sku(ctx: ToolContext, args: ResolveSkuInput) -> dict[str, Any]:
    history = ctx.private.history_by_sku()
    stock = ctx.repo.stock_for_distributor(ctx.session.distributor_id)
    match = match_skus(args.query, ctx.products)

    def candidate(sku_id: str) -> dict[str, Any]:
        p, h, s = ctx.products[sku_id], history.get(sku_id), stock[sku_id]
        return {
            "sku_id": sku_id,
            "product_name": p.product_name,
            "pack_size": p.pack_size,
            "selling_unit": p.selling_unit,
            "unit_billing_price_inr": p.distributor_billing_price_inr,
            "available_stock_units": s.available_stock_units,
            "stock_status": s.stock_status,
            "previously_purchased": h is not None,
            "last_order_quantity_units": h.last_order_quantity_units if h else None,
        }

    ranked = sorted(
        match.sku_ids,
        key=lambda s: (s not in history, stock[s].available_stock_units == 0, s),
    )
    result: dict[str, Any] = {
        "status": match.status,
        "candidates": [candidate(s) for s in ranked[:MAX_CANDIDATES]],
        "more_candidates": max(0, len(ranked) - MAX_CANDIDATES),
        "notes": match.notes,
    }
    if match.status == "AMBIGUOUS":
        options = " or ".join(ctx.products[s].display_name for s in ranked[:MAX_CANDIDATES])
        result["instruction"] = (
            f"Several SKUs match. Ask which one: {options}. Add nothing until the retailer picks."
        )
    elif match.status == "NO_MATCH":
        result["instruction"] = "No Marico SKU matches. Ask the retailer to name the product again."
    return result


def check_stock(ctx: ToolContext, args: SkuInput) -> dict[str, Any]:
    return stock_view(ctx, args.sku_id)


def get_product_info(ctx: ToolContext, args: SkuInput) -> dict[str, Any]:
    p = ctx.repo.get_product(args.sku_id)
    return {
        "sku_id": p.sku_id,
        "brand": p.brand,
        "product_name": p.product_name,
        "pack_size": p.pack_size,
        "category": p.category,
        "selling_unit": p.selling_unit,
        "moq_units": p.moq_units,
        "unit_billing_price_inr": p.distributor_billing_price_inr,
        "mrp_inr_reference_only": p.mrp_inr,
        "pricing_note": (
            "Order values always use the distributor billing price. MRP is reference only."
        ),
    }
