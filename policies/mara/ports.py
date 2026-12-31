"""Restricted decision client contracts and provider failure signals."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, runtime_checkable


class ModelUnavailableError(RuntimeError):
    """A configured model client explicitly reports that it is unavailable."""


class RestrictedInputTooLargeError(RuntimeError):
    """A provider adapter refused a restricted input above its approved ceiling."""


class ModelDecisionClient(Protocol):
    """Narrow source of one choice from detached restricted model input."""

    def choose(self, model_input: Mapping[str, object]) -> object: ...


@runtime_checkable
class IncompleteInputReplay(Protocol):
    """A replay client can verify a local failure before any provider call."""

    def verify_incomplete_input(self, model_input: Mapping[str, object]) -> None: ...


class RecordedSafeFailure(RuntimeError):
    """A replayed record preserves one prior explicit model failure."""

    def __init__(
        self,
        *,
        failure_kind: str,
        failure_type: str,
        provider_call_attempted: bool,
    ) -> None:
        self.failure_kind = failure_kind
        self.failure_type = failure_type
        self.provider_call_attempted = provider_call_attempted
