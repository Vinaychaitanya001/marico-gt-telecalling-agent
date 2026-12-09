"""Cart and order tools (CS01, CS03, CS04, CS13, CS17).

* Set, never add: `set_line_quantity` overwrites; every change voids any pending read-back.
* Prices come from Product_Master's billing price at the moment the line is set.
* Stock is checked against the retailer's mapped distributor, again at read-back, and finally
  by a conditional decrement inside the same SQLite transaction that writes the order.
* `place_order` needs a current read-back (`summary_id` = cart content hash), a retailer
  turn after that read-back containing the quoted confirmation, and words that are not a
  refusal or deferral (domain.confirmation).
"""

from __future__ import annotations

import uuid
from typing import Any

from marico_agent.config import AS_OF_DATE
from marico_agent.domain.cart import CartLine
from marico_agent.domain.confirmation import assess_confirmation
from marico_agent.domain.errors import (
    BelowMoqError,
    ConfirmationNotAffirmativeError,
    ConfirmationNotReceivedError,
    EmptyCartError,
    ExceedsStockError,
    NoPendingSummaryError,
    OrderAlreadyPlacedError,
    OutOfStockError,
    QuantityNotExplicitError,
    SkuNotInCartError,
    StaleSummaryError,
)
from marico_agent.domain.quantity import check_spoken_quantity
from marico_agent.domain.session import ConfirmationState, quotes_turn
from marico_agent.tools.catalog import stock_view
from marico_agent.tools.schemas import (
    NoInput,
    OmsConfirmation,
    OmsLine,
    OmsOrder,
    OmsRetailer,
    PlaceOrderInput,
    SetLineQuantityInput,
    SkuInput,
    ToolContext,
)


def _require_open_order(ctx: ToolContext, purpose: str) -> None:
    ctx.private.require_verified(purpose)
    if ctx.session.confirmation_state is ConfirmationState.PLACED:
        raise OrderAlreadyPlacedError(
            f"Order {ctx.session.placed_order_id} is already placed for this call.",
            order_id=ctx.session.placed_order_id,
        )


def _cart_result(ctx: ToolContext, **extra: Any) -> dict[str, Any]:
    return {
        **extra,
        "cart": ctx.session.cart.snapshot(),
        "confirmation_state": str(ctx.session.confirmation_state),
    }


def _check_stock(ctx: ToolContext, sku_id: str, quantity: int) -> None:
    view = stock_view(ctx, sku_id)
    if not view["orderable"]:
        raise OutOfStockError(
            f"{view['product']} is out of stock at the retailer's distributor.",
            sku_id=sku_id,
            alternatives=view.get("alternatives", []),
        )
    if quantity > view["available_stock_units"]:
        raise ExceedsStockError(
            f"Only {view['available_stock_units']} units of {view['product']} are available. "
            "Tell the retailer and ask whether to revise the quantity or follow up later.",
            sku_id=sku_id,
            requested=quantity,
            available=view["available_stock_units"],
            stock_status=view["stock_status"],
        )


def set_line_quantity(ctx: ToolContext, args: SetLineQuantityInput) -> dict[str, Any]:
    _require_open_order(ctx, "set_line_quantity")
    cart = ctx.session.cart
    product = ctx.repo.get_product(args.sku_id)
    previous = cart.get(args.sku_id)

    if args.quantity_units == 0:
        if previous is None:
            raise SkuNotInCartError(f"{args.sku_id} is not in the cart.", sku_id=args.sku_id)
        cart.remove_line(args.sku_id)
        ctx.session.invalidate_confirmation()
        return _cart_result(ctx, removed_sku_id=args.sku_id)

    try:
        check_spoken_quantity(args.spoken_quantity, args.quantity_units, product.pack_size)
    except QuantityNotExplicitError as exc:
        last = ctx.private.history_by_sku().get(args.sku_id)
        exc.details["last_order_quantity_units"] = last.last_order_quantity_units if last else None
        raise

    if args.quantity_units < product.moq_units:
        raise BelowMoqError(
            f"Minimum order is {product.moq_units} units.", moq_units=product.moq_units
        )
    _check_stock(ctx, args.sku_id, args.quantity_units)

    cart.set_line(
        CartLine(
            sku_id=product.sku_id,
            product_name=product.product_name,
            pack_size=product.pack_size,
            selling_unit=product.selling_unit,
            quantity_units=args.quantity_units,
            unit_billing_price_inr=product.distributor_billing_price_inr,
        )
    )
    ctx.session.invalidate_confirmation()
    return _cart_result(
        ctx,
        updated_sku_id=args.sku_id,
        previous_quantity_units=previous.quantity_units if previous else None,
        quantity_units=args.quantity_units,
    )


def remove_line(ctx: ToolContext, args: SkuInput) -> dict[str, Any]:
    _require_open_order(ctx, "remove_line")
    if not ctx.session.cart.remove_line(args.sku_id):
        raise SkuNotInCartError(f"{args.sku_id} is not in the cart.", sku_id=args.sku_id)
    ctx.session.invalidate_confirmation()
    return _cart_result(ctx, removed_sku_id=args.sku_id)


def get_cart(ctx: ToolContext, args: NoInput) -> dict[str, Any]:
    ctx.private.require_verified("get_cart")
    return _cart_result(ctx)


def get_order_summary(ctx: ToolContext, args: NoInput) -> dict[str, Any]:
    _require_open_order(ctx, "get_order_summary")
    session, cart = ctx.session, ctx.session.cart
    if cart.is_empty:
        raise EmptyCartError("The cart is empty; there is nothing to read back.")
    for line in cart.lines:
        _check_stock(ctx, line.sku_id, line.quantity_units)

    summary_id = cart.content_id()
    session.confirmation_state = ConfirmationState.READ_BACK_PENDING
    session.pending_summary_id = summary_id
    session.summary_turn_index = len(session.transcript)
    ctx.repo.audit("READ_BACK_ISSUED", session=session, payload={"summary_id": summary_id})
    return {
        "summary_id": summary_id,
        **cart.snapshot(),
        "instruction": (
            "Read every line (product, pack size, quantity) and the total value back to the "
            "retailer and ask for explicit confirmation. If they change anything, update the "
            "cart and read back again. Then call place_order with this summary_id and their "
            "exact confirming words."
        ),
    }


def place_order(ctx: ToolContext, args: PlaceOrderInput) -> dict[str, Any]:
    _require_open_order(ctx, "place_order")
    session, cart, repo = ctx.session, ctx.session.cart, ctx.repo

    if session.confirmation_state is not ConfirmationState.READ_BACK_PENDING:
        raise NoPendingSummaryError(
            "No current read-back: the cart changed or was never read back. "
            "Call get_order_summary and read it to the retailer first."
        )
    current_id = cart.content_id()
    if args.summary_id != session.pending_summary_id or args.summary_id != current_id:
        raise StaleSummaryError(
            "This summary_id does not match the current cart. Read back the current order.",
            given=args.summary_id,
            current=current_id,
        )
    assert session.summary_turn_index is not None
    confirmations = [
        turn
        for turn in session.retailer_turns_from(session.summary_turn_index)
        if quotes_turn(args.confirmation_utterance, turn.text)
    ]
    if not confirmations:
        raise ConfirmationNotReceivedError(
            "The retailer has not said these words since the read-back. Wait for their "
            "explicit confirmation and quote it exactly.",
            confirmation_utterance=args.confirmation_utterance,
        )
    confirming_turn = confirmations[-1]
    for text in (args.confirmation_utterance, confirming_turn.text):
        check = assess_confirmation(text)
        if not check.affirmative:
            raise ConfirmationNotAffirmativeError(
                "The retailer's words are a refusal or a deferral, not an approval. Do not "
                "place the order: ask whether they want to change something or order later.",
                confirmation_utterance=args.confirmation_utterance,
                retailer_turn=confirming_turn.text,
                refusal_words=check.refusal_words,
                approval_words=check.approval_words,
            )

    retailer = repo.get_retailer(session.retailer_id)
    confirmed_at = session.clock().isoformat(timespec="seconds")
    order_id = f"ORD-{AS_OF_DATE:%Y%m%d}-{session.retailer_id}-{uuid.uuid4().hex[:6].upper()}"
    order = OmsOrder(
        order_id=order_id,
        call_id=session.call_id,
        business_date=AS_OF_DATE,
        retailer=OmsRetailer(
            retailer_id=retailer.retailer_id,
            retailer_name=retailer.retailer_name,
            city=retailer.city,
            state=retailer.state,
        ),
        distributor_id=session.distributor_id,
        lines=[
            OmsLine(line_no=n, **line.model_dump()) for n, line in enumerate(cart.lines, start=1)
        ],
        total_units=cart.total_units,
        order_value_inr=cart.total_value_inr,
        confirmation=OmsConfirmation(
            summary_id=current_id,
            confirmation_utterance=confirming_turn.text,
            read_back_turn_index=session.summary_turn_index,
            confirmation_turn_index=confirming_turn.index,
            confirmed_at=confirmed_at,
        ),
        call_metadata={
            "simulated_call_time": session.simulated_time.strftime("%H:%M"),
            "preferred_language": session.preferred_language,
            "tts_language": session.tts_language,
            "tts_fallback_applied": session.tts_fallback_applied,
        },
    )
    payload = order.model_dump(mode="json")

    with repo.transaction():
        inventory_after = [
            repo.decrement_stock(session.distributor_id, line.sku_id, line.quantity_units)
            for line in cart.lines
        ]
        repo.insert_order(
            {
                "order_id": order_id,
                "call_id": session.call_id,
                "retailer_id": session.retailer_id,
                "distributor_id": session.distributor_id,
                "status": "CONFIRMED",
                "total_units": order.total_units,
                "order_value_inr": order.order_value_inr,
                "summary_id": current_id,
                "confirmation_utterance": confirming_turn.text,
                "confirmed_at": confirmed_at,
            },
            payload,
        )

    session.confirmation_state = ConfirmationState.PLACED
    session.placed_order_id = order_id
    repo.audit("ORDER_PLACED", session=session, payload={"order_id": order_id})
    return {
        "order": payload,
        "inventory_after": [
            {
                "sku_id": row.sku_id,
                "available_stock_units": row.available_stock_units,
                "stock_status": row.stock_status,
            }
            for row in inventory_after
        ],
    }
