"""Turn one client choice into a validated attempt and private evidence."""

from __future__ import annotations

from collections.abc import Mapping

from policies.mara.context import attempt_data, model_input_from_view
from policies.mara.ports import (
    IncompleteInputReplay,
    ModelDecisionClient,
    ModelUnavailableError,
    RecordedSafeFailure,
    RestrictedInputTooLargeError,
)
from policies.mara.request import (
    DecisionAuthorshipIdentity,
    restricted_decision_input_size_bytes,
)
from policies.mara.schema import (
    _InvalidStructuredAttemptError,
    StructuredChoiceError,
    structured_choice_to_attempt,
)
from simulation.actions import ActionAttempt
from simulation.agents import AgentView, PolicyDecisionRecord
from simulation.events import freeze_mapping


class ModelFocalPolicy:
    """Use a model-compatible client as the focal character's chooser."""

    def __init__(
        self,
        client: ModelDecisionClient,
        *,
        configuration_id: str,
        authorship_identity: DecisionAuthorshipIdentity | None = None,
    ) -> None:
        if not isinstance(configuration_id, str) or not configuration_id.strip():
            raise ValueError("configuration_id must be a non-empty string")
        self._client = client
        self._configuration_id = configuration_id
        self._authorship_identity = (
            freeze_mapping(authorship_identity.to_data())
            if authorship_identity is not None
            else None
        )
        self._decision_record: PolicyDecisionRecord | None = None

    def choose(self, view: AgentView) -> ActionAttempt:
        self._decision_record = None
        model_input = model_input_from_view(view)
        recorded_input = freeze_mapping(model_input)
        model_input_bytes = restricted_decision_input_size_bytes(recorded_input)
        continuity_projection = model_input["continuity_projection"]
        if (
            not continuity_projection["complete"]
            or not model_input["decision_history"]["projection"]["complete"]
        ):
            if isinstance(self._client, IncompleteInputReplay):
                self._client.verify_incomplete_input(model_input)
            return self._safe_failure(
                view,
                recorded_input,
                model_input_bytes,
                "continuity_projection_incomplete",
                "RestrictedContinuityProjectionError",
                provider_call_attempted=False,
            )
        try:
            response = self._client.choose(model_input)
        except RecordedSafeFailure as error:
            return self._safe_failure(
                view,
                recorded_input,
                model_input_bytes,
                error.failure_kind,
                error.failure_type,
                provider_call_attempted=error.provider_call_attempted,
            )
        except RestrictedInputTooLargeError as error:
            return self._safe_failure(
                view,
                recorded_input,
                model_input_bytes,
                "restricted_input_too_large",
                type(error).__name__,
                provider_call_attempted=False,
            )
        except TimeoutError as error:
            return self._safe_failure(
                view,
                recorded_input,
                model_input_bytes,
                "timeout",
                type(error).__name__,
                provider_call_attempted=True,
            )
        except ModelUnavailableError as error:
            return self._safe_failure(
                view,
                recorded_input,
                model_input_bytes,
                "unavailable_model",
                type(error).__name__,
                provider_call_attempted=True,
            )
        try:
            attempt = structured_choice_to_attempt(view, response)
        except _InvalidStructuredAttemptError as error:
            return self._safe_failure(
                view,
                recorded_input,
                model_input_bytes,
                "invalid_attempt",
                type(error).__name__,
                provider_call_attempted=True,
            )
        except StructuredChoiceError as error:
            return self._safe_failure(
                view,
                recorded_input,
                model_input_bytes,
                "malformed_response",
                type(error).__name__,
                provider_call_attempted=True,
            )
        self._decision_record = PolicyDecisionRecord(
            decision_id=f"model-decision-{view.agent_id}-{view.tick:04d}",
            tick=view.tick,
            agent_id=view.agent_id,
            policy_kind="model",
            configuration_id=self._configuration_id,
            status="selected",
            model_input=recorded_input,
            model_input_bytes=model_input_bytes,
            structured_response=response,
            attempted_action=attempt_data(attempt) or {},
            attempted_action_kind=attempt.kind,
            authorship_identity=self._authorship_identity,
            provider_call_attempted=True,
        )
        return attempt

    def _safe_failure(
        self,
        view: AgentView,
        model_input: Mapping[str, object],
        model_input_bytes: int,
        failure_kind: str,
        failure_type: str,
        *,
        provider_call_attempted: bool,
    ) -> ActionAttempt:
        attempt = ActionAttempt(
            actor_id=view.agent_id,
            kind="wait",
            parameters={},
            explanation="wait because no valid model decision is available",
            decision_reason=f"model decision failed safely: {failure_kind}",
        )
        self._decision_record = PolicyDecisionRecord(
            decision_id=f"model-decision-{view.agent_id}-{view.tick:04d}",
            tick=view.tick,
            agent_id=view.agent_id,
            policy_kind="model",
            configuration_id=self._configuration_id,
            status="failed",
            model_input=model_input,
            model_input_bytes=model_input_bytes,
            structured_response=None,
            attempted_action=attempt_data(attempt) or {},
            authorship_identity=self._authorship_identity,
            failure_kind=failure_kind,
            failure_type=failure_type,
            provider_call_attempted=provider_call_attempted,
            attempted_action_kind=attempt.kind,
        )
        return attempt

    def take_decision_record(self) -> PolicyDecisionRecord | None:
        record = self._decision_record
        self._decision_record = None
        return record
