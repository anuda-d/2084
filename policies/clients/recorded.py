"""Sealed decision archives and offline replay of one restricted choice at a time."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass

from policies.mara.ports import RecordedSafeFailure
from policies.mara.schema import CHOICE_FIELDS, validate_parameter_value
from simulation.actions import action_parameter_shape_error
from simulation.agents import PolicyDecisionRecord
from simulation.events import freeze_mapping, to_plain_data


class RecordedDecisionError(RuntimeError):
    """Recorded decision data cannot be applied to the current restricted input."""


@dataclass(frozen=True)
class RecordedDecisionArchive:
    """Private, integrity-sealed evidence for one recorded decision replay.

    The caller retains the verification key separately from this archive. That
    lets replay reject a changed record before it can become an attempted
    action, without placing key material or the seal in objective history.
    This detects modification only while the key remains trusted; it is not a
    provenance claim about a party that controls that key.
    """

    records: tuple[PolicyDecisionRecord, ...]
    integrity_digest: str

    @classmethod
    def seal(
        cls,
        records: tuple[PolicyDecisionRecord, ...],
        *,
        integrity_key: bytes,
    ) -> RecordedDecisionArchive:
        """Create detached replay evidence authenticated by a caller-held key."""
        frozen_records = tuple(records)
        return cls(
            records=frozen_records,
            integrity_digest=_recorded_archive_digest(frozen_records, integrity_key),
        )

    def verify(self, *, integrity_key: bytes) -> None:
        """Fail closed when private replay evidence no longer matches its seal."""
        expected_digest = _recorded_archive_digest(self.records, integrity_key)
        if not hmac.compare_digest(self.integrity_digest, expected_digest):
            raise RecordedDecisionError("recorded decision archive integrity mismatch")


def _recorded_archive_digest(
    records: tuple[PolicyDecisionRecord, ...], integrity_key: bytes
) -> str:
    if not isinstance(integrity_key, bytes) or not integrity_key:
        raise RecordedDecisionError(
            "recorded decision archive requires a non-empty verification key"
        )
    serialized_records = (
        "[" + ",".join(_canonical_record_data(record) for record in records) + "]"
    )
    return hmac.new(
        integrity_key,
        serialized_records.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _canonical_record_data(record: PolicyDecisionRecord) -> str:
    return json.dumps(
        record.to_data(),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


class RecordedDecisionClient:
    """Replay detached decision records without calling a model provider."""

    def __init__(self, records: tuple[Mapping[str, object], ...]) -> None:
        frozen_records = []
        for index, record in enumerate(records):
            if not isinstance(record, Mapping):
                raise RecordedDecisionError(
                    f"recorded decision {index} must be an object"
                )
            model_input = record.get("model_input")
            status = record.get("status")
            if not isinstance(model_input, Mapping):
                raise RecordedDecisionError(
                    f"recorded decision {index} has no restricted input"
                )
            if status == "selected":
                if not isinstance(record.get("structured_response"), Mapping):
                    raise RecordedDecisionError(
                        f"recorded decision {index} has no structured response"
                    )
            elif status == "failed":
                if not isinstance(record.get("attempted_action"), Mapping):
                    raise RecordedDecisionError(
                        f"recorded decision {index} has no safe attempted action"
                    )
            else:
                raise RecordedDecisionError(
                    f"recorded decision {index} has unsupported status"
                )
            try:
                frozen_record = freeze_mapping(record)
                _validate_recorded_choice(frozen_record, index)
            except (KeyError, TypeError, ValueError, RecursionError) as error:
                raise RecordedDecisionError(
                    f"recorded decision {index} is invalid: {error}"
                ) from error
            frozen_records.append(frozen_record)
        self._records = tuple(frozen_records)
        self._index = 0

    @classmethod
    def from_records(
        cls, records: tuple[PolicyDecisionRecord, ...]
    ) -> RecordedDecisionClient:
        return cls(tuple(record.to_data() for record in records))

    @classmethod
    def from_archive(
        cls,
        archive: RecordedDecisionArchive,
        *,
        integrity_key: bytes,
    ) -> RecordedDecisionClient:
        """Construct replay only after its caller-held integrity seal verifies."""
        archive.verify(integrity_key=integrity_key)
        return cls.from_records(archive.records)

    @property
    def consumed_count(self) -> int:
        return self._index

    @property
    def remaining_count(self) -> int:
        return len(self._records) - self._index

    def verify_incomplete_input(self, model_input: Mapping[str, object]) -> None:
        """Consume the matching failure when a view exceeded its context limits."""
        try:
            self.choose(model_input)
        except RecordedSafeFailure as error:
            if (
                error.failure_kind != "continuity_projection_incomplete"
                or error.failure_type != "RestrictedContinuityProjectionError"
            ):
                raise RecordedDecisionError(
                    "recorded incomplete continuity failure does not match"
                ) from error
        else:
            raise RecordedDecisionError(
                "recorded selected decision has incomplete continuity"
            )

    def choose(self, model_input: Mapping[str, object]) -> object:
        if self._index >= len(self._records):
            raise RecordedDecisionError("recorded decisions are exhausted")
        record = self._records[self._index]
        expected_input = to_plain_data(record["model_input"])
        if to_plain_data(freeze_mapping(model_input)) != expected_input:
            raise RecordedDecisionError(
                f"recorded decision input mismatch at index {self._index}"
            )
        if record["status"] == "failed":
            failure_kind = record["failure_kind"]
            failure_type = record["failure_type"]
            if not isinstance(failure_kind, str) or not isinstance(failure_type, str):
                raise RecordedDecisionError(
                    "recorded safe failure is missing failure evidence"
                )
            self._index += 1
            raise RecordedSafeFailure(
                failure_kind=failure_kind,
                failure_type=failure_type,
                provider_call_attempted=bool(
                    record.get("provider_call_attempted", False)
                ),
            )
        response = _recorded_choice(record)
        self._index += 1
        return to_plain_data(response)


def _recorded_choice(record: Mapping[str, object]) -> Mapping[str, object]:
    if record["status"] == "selected":
        response = record["structured_response"]
        if not isinstance(response, Mapping):
            raise RecordedDecisionError("selected record has no response")
        return response
    attempt = record["attempted_action"]
    if not isinstance(attempt, Mapping):
        raise RecordedDecisionError("failed record has no safe attempt")
    return {
        "kind": attempt["kind"],
        "parameters": attempt["parameters"],
        "explanation": attempt["explanation"],
        "decision_reason": attempt["decision_reason"],
    }


def _validate_recorded_choice(record: Mapping[str, object], index: int) -> None:
    response = _recorded_choice(record)
    if frozenset(response) != CHOICE_FIELDS:
        raise RecordedDecisionError("recorded response fields are not exact")
    kind = response["kind"]
    model_input = record["model_input"]
    if not isinstance(kind, str) or not isinstance(model_input, Mapping):
        raise RecordedDecisionError("recorded response kind is invalid")
    action_contract = model_input.get("action_contract")
    if not isinstance(action_contract, Mapping):
        raise RecordedDecisionError("recorded input has no action contract")
    character = model_input.get("character")
    attempt = record.get("attempted_action")
    if not isinstance(character, Mapping) or not isinstance(attempt, Mapping):
        raise RecordedDecisionError("recorded action identity is incomplete")
    if frozenset(attempt) != {
        "actor_id",
        "kind",
        "parameters",
        "explanation",
        "decision_reason",
    }:
        raise RecordedDecisionError("recorded attempted action fields are not exact")
    if attempt["actor_id"] != character.get("agent_id"):
        raise RecordedDecisionError("recorded attempted action actor does not match")
    projected_attempt = {
        "kind": attempt["kind"],
        "parameters": attempt["parameters"],
        "explanation": attempt["explanation"],
        "decision_reason": attempt["decision_reason"],
    }
    if to_plain_data(projected_attempt) != to_plain_data(response):
        raise RecordedDecisionError("recorded response and attempted action disagree")
    if record.get("attempted_action_kind") != kind:
        raise RecordedDecisionError("recorded attempted action kind does not match")
    if record["status"] == "failed":
        failure_kind = record.get("failure_kind")
        failure_type = record.get("failure_type")
        if (
            kind != "wait"
            or to_plain_data(response["parameters"]) != {}
            or response["explanation"]
            != "wait because no valid model decision is available"
            or not isinstance(failure_kind, str)
            or not failure_kind
            or not isinstance(failure_type, str)
            or not failure_type
            or response["decision_reason"]
            != f"model decision failed safely: {failure_kind}"
        ):
            raise RecordedDecisionError("failed record is not the generated safe wait")
    supported = action_contract.get("supported_kinds")
    if not isinstance(supported, (list, tuple)) or kind not in supported:
        raise RecordedDecisionError("recorded response kind is not supported")
    parameters = response["parameters"]
    if not isinstance(parameters, Mapping):
        raise RecordedDecisionError("recorded response parameters are invalid")
    validate_parameter_value(parameters, set())
    if parameter_error := action_parameter_shape_error(kind, parameters):
        raise RecordedDecisionError(parameter_error)
    for field in ("explanation", "decision_reason"):
        value = response[field]
        if not isinstance(value, str) or not value.strip():
            raise RecordedDecisionError(f"recorded response {field} is empty")
