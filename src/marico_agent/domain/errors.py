"""Typed domain errors. Each carries a stable `code` that tools return to the LLM."""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    code = "DOMAIN_ERROR"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class IngestError(Exception):
    """Raised when the workbook fails validation. Not a tool error."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        preview = "\n  - ".join(problems[:25])
        more = f"\n  ... and {len(problems) - 25} more" if len(problems) > 25 else ""
        super().__init__(f"{len(problems)} ingestion problem(s):\n  - {preview}{more}")


# --- call lifecycle ---------------------------------------------------------


class UnknownRetailerError(DomainError):
    code = "UNKNOWN_RETAILER"


class DoNotCallError(DomainError):
    code = "DO_NOT_CALL"


class OutsideCallingWindowError(DomainError):
    code = "OUTSIDE_CALLING_WINDOW"


class CallEndedError(DomainError):
    code = "CALL_ENDED"


# --- privacy gate -------------------------------------------------------------


class IdentityNotVerifiedError(DomainError):
    code = "IDENTITY_NOT_VERIFIED"


class IdentityTransitionError(DomainError):
    code = "IDENTITY_TRANSITION_NOT_ALLOWED"


class StatementNotHeardError(DomainError):
    """The quoted caller words are not in any retailer turn (the LLM cannot self-verify)."""

    code = "STATEMENT_NOT_HEARD"


# --- tools ------------------------------------------------------------------------


class UnknownToolError(DomainError):
    code = "UNKNOWN_TOOL"


class ToolNotAvailableError(DomainError):
    code = "TOOL_NOT_AVAILABLE"


class InvalidToolInputError(DomainError):
    code = "INVALID_INPUT"


# --- catalogue, quantity and stock ------------------------------------------------------


class UnknownSkuError(DomainError):
    code = "UNKNOWN_SKU"


class OutOfStockError(DomainError):
    code = "OUT_OF_STOCK"


class ExceedsStockError(DomainError):
    code = "EXCEEDS_STOCK"


class BelowMoqError(DomainError):
    code = "BELOW_MOQ"


class UnitConversionUnavailableError(DomainError):
    code = "UNIT_CONVERSION_UNAVAILABLE"


class QuantityNotExplicitError(DomainError):
    code = "QUANTITY_NOT_EXPLICIT"


class QuantityUnitMismatchError(DomainError):
    code = "QUANTITY_UNIT_MISMATCH"


# --- order confirmation --------------------------------------------------------------------


class EmptyCartError(DomainError):
    code = "EMPTY_CART"


class SkuNotInCartError(DomainError):
    code = "SKU_NOT_IN_CART"


class NoPendingSummaryError(DomainError):
    code = "NO_PENDING_SUMMARY"


class StaleSummaryError(DomainError):
    code = "STALE_SUMMARY"


class ConfirmationNotReceivedError(DomainError):
    code = "CONFIRMATION_NOT_RECEIVED"


class ConfirmationNotAffirmativeError(DomainError):
    """The quoted confirmation is a refusal or a deferral."""

    code = "CONFIRMATION_NOT_AFFIRMATIVE"


class OrderAlreadyPlacedError(DomainError):
    code = "ORDER_ALREADY_PLACED"
