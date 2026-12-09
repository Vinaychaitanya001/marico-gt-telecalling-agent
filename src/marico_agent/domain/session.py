"""Call session state: identity gate, confirmation state machine and transcript."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from enum import StrEnum
from typing import Any, Literal

from marico_agent.domain.cart import Cart
from marico_agent.domain.errors import IdentityTransitionError, StatementNotHeardError
from marico_agent.domain.text import contains_phrase, normalise_speech


class IdentityStatus(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    WRONG_PARTY = "WRONG_PARTY"


class ConfirmationState(StrEnum):
    DRAFT = "DRAFT"
    READ_BACK_PENDING = "READ_BACK_PENDING"
    PLACED = "PLACED"


#: WRONG_PARTY is terminal. VERIFIED may still be downgraded (revokes access), never upgraded back.
IDENTITY_TRANSITIONS: dict[IdentityStatus, frozenset[IdentityStatus]] = {
    IdentityStatus.UNVERIFIED: frozenset({IdentityStatus.VERIFIED, IdentityStatus.WRONG_PARTY}),
    IdentityStatus.VERIFIED: frozenset({IdentityStatus.WRONG_PARTY}),
    IdentityStatus.WRONG_PARTY: frozenset(),
}


def utc_now() -> datetime:
    return datetime.now(UTC)


def quotes_turn(quote: str, turn_text: str) -> bool:
    """True if `quote` appears in `turn_text` as whole words (not a fragment of a word).

    Case-, punctuation- and script-safe: Devanagari matras are kept (see domain.text).
    """
    return contains_phrase(normalise_speech(turn_text), normalise_speech(quote))


@dataclass(frozen=True)
class Turn:
    index: int
    speaker: Literal["agent", "retailer"]
    text: str
    at: datetime


@dataclass
class CallSession:
    call_id: str
    retailer_id: str
    distributor_id: str  # resolved server-side from Retailer_Master; never supplied by the LLM
    store_name: str
    city: str
    preferred_language: str
    tts_language: str
    tts_language_code: str
    tts_fallback_applied: bool
    simulated_time: time
    started_at: datetime
    clock: Callable[[], datetime] = field(default=utc_now, repr=False)
    identity_status: IdentityStatus = IdentityStatus.UNVERIFIED
    confirmation_state: ConfirmationState = ConfirmationState.DRAFT
    cart: Cart = field(default_factory=Cart, repr=False)
    transcript: list[Turn] = field(default_factory=list, repr=False)
    pending_summary_id: str | None = None
    summary_turn_index: int | None = None
    placed_order_id: str | None = None
    ended: bool = False
    outcome: str | None = None
    # Held server-side; only PrivateDataAccess hands it out, and only once VERIFIED.
    _brief: Any = field(default=None, repr=False)

    # --- identity ---------------------------------------------------------------------

    @property
    def is_verified(self) -> bool:
        return self.identity_status is IdentityStatus.VERIFIED

    def transition_identity(self, new_status: IdentityStatus) -> None:
        allowed = IDENTITY_TRANSITIONS[self.identity_status]
        if new_status not in allowed:
            raise IdentityTransitionError(
                f"Identity cannot move from {self.identity_status} to {new_status}.",
                current=str(self.identity_status),
                requested=str(new_status),
            )
        self.identity_status = new_status
        if new_status is IdentityStatus.WRONG_PARTY:
            self.cart.clear()
            self.invalidate_confirmation()

    # --- confirmation -----------------------------------------------------------------------

    def invalidate_confirmation(self) -> None:
        """Any cart change after a read-back requires a fresh read-back."""
        if self.confirmation_state is ConfirmationState.READ_BACK_PENDING:
            self.confirmation_state = ConfirmationState.DRAFT
        self.pending_summary_id = None
        self.summary_turn_index = None

    # --- transcript ---------------------------------------------------------------------------

    def add_turn(self, speaker: Literal["agent", "retailer"], text: str) -> Turn:
        turn = Turn(index=len(self.transcript), speaker=speaker, text=text, at=self.clock())
        self.transcript.append(turn)
        return turn

    def retailer_turns_from(self, index: int) -> list[Turn]:
        return [t for t in self.transcript if t.speaker == "retailer" and t.index >= index]

    def require_heard(self, statement: str, *, purpose: str) -> Turn:
        """The latest retailer turn quoting `statement`; raises if the caller never said it."""
        for turn in reversed(self.retailer_turns_from(0)):
            if quotes_turn(statement, turn.text):
                return turn
        raise StatementNotHeardError(
            f"The caller has not said these words, so {purpose} cannot be recorded. Wait for "
            "the caller and quote their own words exactly.",
            caller_statement=statement,
        )

    # --- reporting ----------------------------------------------------------------------

    def metadata(self) -> dict[str, Any]:
        """Session facts for the audit log and the live UI. Contains no purchase history."""
        return {
            "call_id": self.call_id,
            "retailer_id": self.retailer_id,
            "simulated_time": self.simulated_time.strftime("%H:%M"),
            "preferred_language": self.preferred_language,
            "tts_language": self.tts_language,
            "tts_language_code": self.tts_language_code,
            "tts_fallback_applied": self.tts_fallback_applied,
            "identity_status": str(self.identity_status),
            "confirmation_state": str(self.confirmation_state),
            "cart_version": self.cart.version,
            "ended": self.ended,
        }
