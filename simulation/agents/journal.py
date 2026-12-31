"""Bounded private choice evidence shared by both runs."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from simulation.actions import ActionAttempt, ActionResult
from simulation.agents import (
    PRIVATE_DECISION_RECORD_RESOLUTION_BASE_BYTES,
    PolicyDecisionRecord,
    private_decision_records_size_bytes,
    validate_private_decision_record_retention,
)
from simulation.events import to_plain_data


@dataclass
class DecisionJournal:
    """Retain private evidence independently from public attempts and results."""

    resolution_terms: tuple[str, ...]
    records: tuple[PolicyDecisionRecord, ...] = field(default=(), init=False)
    retained_bytes: int = field(init=False)
    peak_bytes: int = field(init=False)

    def __post_init__(self) -> None:
        self.retained_bytes = self.peak_bytes = private_decision_records_size_bytes(())

    def retain(self, records: tuple[PolicyDecisionRecord, ...]) -> None:
        size = validate_private_decision_record_retention(records)
        self.records = records
        self.retained_bytes = size
        self.peak_bytes = max(self.peak_bytes, size)

    def preflight(self, record: PolicyDecisionRecord, attempt: ActionAttempt) -> None:
        validate_private_decision_record_retention(
            (*self.records, record),
            reserved_bytes=self.resolution_reserve(attempt),
        )

    def resolution_reserve(self, attempt: ActionAttempt) -> int:
        """Reserve for the linked action and its outcome before world mutation."""
        dynamic_material = (
            attempt.actor_id,
            attempt.kind,
            *self.resolution_terms,
            json.dumps(
                to_plain_data(attempt.parameters),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
        )
        return PRIVATE_DECISION_RECORD_RESOLUTION_BASE_BYTES + sum(
            len(value.encode("utf-8")) for value in dynamic_material
        )

    def link_latest(self, record: PolicyDecisionRecord) -> None:
        if not self.records or self.records[-1].decision_id != record.decision_id:
            raise RuntimeError("No matching private decision record to link")
        self.retain((*self.records[:-1], record))

    def resolved_with(self, result: ActionResult) -> tuple[PolicyDecisionRecord, ...]:
        return tuple(
            record.resolved_with(result)
            if record.action_id == result.action_id and record.resolution_status is None
            else record
            for record in self.records
        )

    def resolve(self, result: ActionResult, *, required: bool = False) -> None:
        resolved = self.resolved_with(result)
        if required and resolved == self.records:
            raise RuntimeError("Mara action result has no private decision record")
        self.retain(resolved)
