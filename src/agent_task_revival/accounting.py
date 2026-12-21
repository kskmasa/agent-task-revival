import math
from dataclasses import dataclass

from .protocol import Refusal


@dataclass(frozen=True)
class Outcome:
    provider_limited: bool
    did_work: bool
    same_lineage: bool
    last_progress_at: float
    finished_at: float


class LaunchBudget:
    """Charge at admission; refund only the active launch after a measured wait."""

    def __init__(self, cap: int = 12, *, wait_seconds: float = 72 * 3600, spent: int = 0):
        if (type(cap) is not int or type(spent) is not int or not 0 <= spent <= cap
                or cap < 1 or not math.isfinite(wait_seconds) or wait_seconds <= 0):
            raise ValueError("invalid launch budget")
        self._cap = cap
        self._wait_seconds = wait_seconds
        self._spent = spent
        self._active: object | None = None

    @property
    def spent(self) -> int:
        return self._spent

    def launch(self) -> object:
        if self._active is not None:
            raise Refusal("launch-active")
        if self._spent >= self._cap:
            raise Refusal("launch-cap")
        self._spent += 1
        self._active = object()
        return self._active

    def settle(self, launch: object, outcome: Outcome | None = None) -> bool:
        if self._active is None or launch is not self._active:
            raise Refusal("unknown-launch")
        self._active = None
        if (outcome is not None and outcome.provider_limited is True
                and outcome.did_work is False and outcome.same_lineage is True
                and math.isfinite(outcome.last_progress_at) and math.isfinite(outcome.finished_at)
                and 0 <= outcome.finished_at - outcome.last_progress_at <= self._wait_seconds):
            self._spent -= 1
            return True
        return False
