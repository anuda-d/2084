"""World setup, policy wiring and CLI for one accelerated day."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping

from observer.day_inspector import (
    render_autonomous_day_inspector,
)
from observer.day_terminal import render_autonomous_day
from policies.clients.scripted import (
    ScriptedConsequentialChoiceDecisionClient,
    ScriptedSocialDecisionClient,
)
from policies.mara.harness import MaraHarness
from policies.supporting_policy import TransitStatementPolicy
from simulation.actions import PendingAction
from simulation.agents import (
    AgentState,
    KnownObligationDeadline,
    DecisionPolicy,
    DecisionRecordSource,
    RecordedDecisionPolicy,
    TransitStatementDecisionPolicy,
)
from simulation.agents.journal import DecisionJournal
from simulation.daily_life import AutonomousDay, DayDecisions, MaraDecisionCallback
from simulation.day_evidence import DayEvidence
from simulation.events import EventLog, freeze_mapping
from simulation.runtime.dispatcher import AcceleratedDayRuntime
from simulation.runtime.eligibility import DecisionTrigger, DecisionTriggerKind
from simulation.runtime.scheduling import ScheduledWork, TemporalPhase
from simulation.runtime.time import SimulatedTime
from simulation.world import ResourceState, WorldState
from simulation.world.institutions import InstitutionState
from simulation.world.official_record import OfficialRecord
from simulation.world.routine import (
    RoutineActions,
    _CONSEQUENTIAL_CHOICE_TRADEOFF_MARA_OBLIGATIONS,
    _DEADLINE_GOVERNED_MARA_OBLIGATIONS,
    MARA_OBLIGATION_DEADLINE,
)
from simulation.world.transit import (
    INSTITUTIONAL_SERVICE_CHANGE,
    SUPPORTING_WORK_START,
    TransitService,
    INSTITUTIONAL_SERVICE_RECOVERY,
    OFFICIAL_TRANSIT_NOTICE_PUBLICATION,
)

MARA_ID = "mara-vale"
ILAN_ID = "ilan-reed"
TRANSIT_AUTHORITY_ID = "district-transit-authority"

_ILAN_WORK_START_MINUTE = 8 * 60
_MARA_SCHEDULED_WAKE_MINUTE = 7 * 60
_TRANSIT_CHANGE_MINUTE = 8 * 60 + 30
# This coincides with Mara's earliest normal arrival after a safe-retry travel.
# World activity still precedes arrival completion and observation delivery,
# allowing Ilan to receive objective source evidence only when he is at work.
_CONFLICT_OPPORTUNITY_TRANSIT_CHANGE_MINUTE = 8 * 60
_OFFICIAL_TRANSIT_NOTICE_PUBLICATION_MINUTE = 8 * 60
AD12_OLLAMA_MODEL = "qwen3:4b-instruct"
_SCRIPTED_SOCIAL_CONFIGURATION_ID = "scripted:autonomous-day-social-v0"
_SCRIPTED_CONSEQUENTIAL_CHOICE_CONFIGURATION_ID = (
    "scripted:autonomous-day-consequential-choice-v0"
)


def build_autonomous_day(
    *,
    seed: int = 42,
    on_mara_decision: MaraDecisionCallback | None = None,
    mara_harness: DecisionPolicy | None = None,
    ilan_transit_policy: TransitStatementDecisionPolicy | None = None,
    include_conflicting_transit_accounts: bool = False,
    include_ilan_transit_source_delivery: bool = True,
    include_deadline_governed_obligation_outcomes: bool = False,
    include_obligation_outcome_delivery: bool = False,
    include_consequential_choice_tradeoff_timing: bool = False,
    include_conflict_opportunity_timing: bool = False,
    include_service_dependent_travel: bool = False,
    homeward_travel_service_recovery_minute: int | None = None,
) -> AutonomousDay:
    """Build the first concrete world hosted by the successor day runtime."""

    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("seed must be an integer")
    if on_mara_decision is not None and not callable(on_mara_decision):
        raise TypeError("on_mara_decision must be callable")
    if mara_harness is not None and not callable(getattr(mara_harness, "choose", None)):
        raise TypeError("mara_harness must provide choose(view)")
    recording = isinstance(mara_harness, DecisionRecordSource)
    focal_active = on_mara_decision is not None or mara_harness is not None
    if on_mara_decision is not None and mara_harness is not None:
        raise ValueError("choose either on_mara_decision or mara_harness")
    if ilan_transit_policy is not None and not callable(
        getattr(ilan_transit_policy, "choose", None)
    ):
        raise TypeError("ilan_transit_policy must provide choose(view)")
    if not isinstance(include_conflicting_transit_accounts, bool):
        raise TypeError("include_conflicting_transit_accounts must be boolean")
    if not isinstance(include_ilan_transit_source_delivery, bool):
        raise TypeError("include_ilan_transit_source_delivery must be boolean")
    if not isinstance(include_deadline_governed_obligation_outcomes, bool):
        raise TypeError(
            "include_deadline_governed_obligation_outcomes must be boolean"
        )
    if not isinstance(include_obligation_outcome_delivery, bool):
        raise TypeError("include_obligation_outcome_delivery must be boolean")
    if (
        include_obligation_outcome_delivery
        and not include_deadline_governed_obligation_outcomes
    ):
        raise ValueError("obligation outcome delivery requires deadline outcomes")
    if not isinstance(include_consequential_choice_tradeoff_timing, bool):
        raise TypeError("include_consequential_choice_tradeoff_timing must be boolean")
    if (
        include_consequential_choice_tradeoff_timing
        and not include_deadline_governed_obligation_outcomes
    ):
        raise ValueError(
            "consequential-choice tradeoff timing requires deadline outcomes"
        )
    if not isinstance(include_conflict_opportunity_timing, bool):
        raise TypeError("include_conflict_opportunity_timing must be boolean")
    if include_conflict_opportunity_timing and not (
        include_conflicting_transit_accounts
        and include_consequential_choice_tradeoff_timing
    ):
        raise ValueError(
            "conflict opportunity timing requires conflicting transit accounts "
            "and consequential-choice tradeoff timing"
        )
    if not isinstance(include_service_dependent_travel, bool):
        raise TypeError("include_service_dependent_travel must be boolean")
    transit_change_minute = (
        _CONFLICT_OPPORTUNITY_TRANSIT_CHANGE_MINUTE
        if include_conflict_opportunity_timing
        else _TRANSIT_CHANGE_MINUTE
    )
    if homeward_travel_service_recovery_minute is not None and (
        not isinstance(homeward_travel_service_recovery_minute, int)
        or isinstance(homeward_travel_service_recovery_minute, bool)
        or not (
            transit_change_minute
            < homeward_travel_service_recovery_minute
            < 24 * 60
        )
    ):
        raise ValueError(
            "homeward_travel_service_recovery_minute must be a day minute or None"
        )
    if (
        homeward_travel_service_recovery_minute is not None
        and not include_service_dependent_travel
    ):
        raise ValueError(
            "homeward_travel_service_recovery_minute requires service-dependent travel"
        )

    configured_obligation_deadlines = (
        _CONSEQUENTIAL_CHOICE_TRADEOFF_MARA_OBLIGATIONS
        if include_consequential_choice_tradeoff_timing
        else _DEADLINE_GOVERNED_MARA_OBLIGATIONS
    )
    known_mara_obligation_deadlines = (
        tuple(
            KnownObligationDeadline(
                obligation=deadline.obligation,
                required_action_kind=deadline.activity_kind,
                required_location=deadline.required_location,
                deadline_tick=deadline.deadline_minute,
            )
            for deadline in configured_obligation_deadlines
        )
        if include_consequential_choice_tradeoff_timing
        else ()
    )

    world = WorldState(
        tick=0,
        seed=seed,
        travel_graph={
            "home": ("workplace",),
            "workplace": ("home", "transit_stop"),
            "transit_stop": ("workplace",),
        },
        agents={
            MARA_ID: AgentState(
                agent_id=MARA_ID,
                display_name="Mara Vale",
                role="focal",
                location="home",
                aim="live an ordinary day without privileged world knowledge",
                obligations=("workplace shift", "household time"),
                known_obligation_deadlines=known_mara_obligation_deadlines,
            ),
            ILAN_ID: AgentState(
                agent_id=ILAN_ID,
                display_name="Ilan Reed",
                role="co-worker",
                location="workplace",
                aim="complete the morning ledger shift",
                obligations=("morning ledger shift",),
            ),
        },
        resource=ResourceState(total_units=0, committed_units=0),
        institution=InstitutionState(
            institution_id=TRANSIT_AUTHORITY_ID,
            display_name="District Transit Authority",
            official_record=OfficialRecord(artifact_id="district-transit-notices"),
            records={"tram_service": "normal"},
        ),
        diaries={},
    )
    event_log = EventLog()
    pending_actions: dict[str, PendingAction] = {}
    selected_ilan_transit_policy = (
        TransitStatementPolicy(recipient_id=MARA_ID)
        if ilan_transit_policy is None
        else ilan_transit_policy
    )

    obligation_deadlines = {
        deadline.obligation: deadline
        for deadline in configured_obligation_deadlines
    }
    obligation_deadlines_by_item_id = {
        f"mara-obligation-deadline-{deadline.obligation.replace(' ', '-')}": deadline
        for deadline in configured_obligation_deadlines
    }
    journal = DecisionJournal(tuple(world.travel_graph))
    evidence = DayEvidence(world, event_log, journal)
    routine = RoutineActions(
        world,
        event_log,
        pending_actions,
        focal_id=MARA_ID,
        on_validation=evidence.record_validation if recording else None,
        on_result=evidence.record_result if recording else None,
        obligation_deadlines=(
            obligation_deadlines if include_deadline_governed_obligation_outcomes else {}
        ),
        obligation_deadlines_by_item_id=obligation_deadlines_by_item_id,
        include_obligation_outcome_delivery=include_obligation_outcome_delivery,
        include_service_dependent_travel=include_service_dependent_travel,
        focal_active=focal_active,
    )
    transit = TransitService(
        world,
        event_log,
        pending_actions,
        understanding_transitions=evidence.understanding_transitions,
        focal_id=MARA_ID,
        coworker_id=ILAN_ID,
        focal_active=focal_active,
        include_conflicting_transit_accounts=include_conflicting_transit_accounts,
        include_ilan_transit_source_delivery=include_ilan_transit_source_delivery,
    )
    decisions = DayDecisions(
        world=world,
        evidence=evidence,
        routine=routine,
        transit=transit,
        focal_id=MARA_ID,
        coworker_id=ILAN_ID,
        mara_policy=mara_harness,
        ilan_policy=selected_ilan_transit_policy,
        on_mara_decision=on_mara_decision,
    )
    runtime = AcceleratedDayRuntime(
        start=SimulatedTime(0),
        handlers={**routine.handlers(), **transit.handlers()},
        decision_handler=decisions.dispatch_actor_decision,
        model_backed_actor_ids=(
            (MARA_ID,) if recording or mara_harness is None else ()
        ),
        on_time_advanced=lambda current: setattr(
            world,
            "tick",
            current.total_minutes,
        ),
        on_dispatch_started=evidence.checkpoint_objective_history,
        on_dispatch_committed=evidence.record_committed_objective_dispatch,
    )
    runtime.schedule(
        ScheduledWork(
            item_id="ilan-morning-ledger-shift-start",
            due_time=SimulatedTime(_ILAN_WORK_START_MINUTE),
            phase=TemporalPhase.SCHEDULED_WORLD,
            kind=SUPPORTING_WORK_START,
        )
    )
    if homeward_travel_service_recovery_minute is not None:
        runtime.schedule(
            ScheduledWork(
                item_id="district-transit-homeward-service-recovery",
                due_time=SimulatedTime(homeward_travel_service_recovery_minute),
                phase=TemporalPhase.SCHEDULED_WORLD,
                kind=INSTITUTIONAL_SERVICE_RECOVERY,
            )
        )
    if include_conflicting_transit_accounts:
        runtime.schedule(
            ScheduledWork(
                item_id="district-transit-evening-notice-publication",
                due_time=SimulatedTime(_OFFICIAL_TRANSIT_NOTICE_PUBLICATION_MINUTE),
                phase=TemporalPhase.SCHEDULED_WORLD,
                kind=OFFICIAL_TRANSIT_NOTICE_PUBLICATION,
            )
        )
    if include_deadline_governed_obligation_outcomes:
        for item_id, deadline in obligation_deadlines_by_item_id.items():
            runtime.schedule(
                ScheduledWork(
                    item_id=item_id,
                    due_time=SimulatedTime(deadline.deadline_minute),
                    phase=TemporalPhase.SCHEDULED_WORLD,
                    kind=MARA_OBLIGATION_DEADLINE,
                )
            )
    if focal_active:
        runtime.request_decision(
            actor_id=MARA_ID,
            due_time=SimulatedTime(_MARA_SCHEDULED_WAKE_MINUTE),
            trigger=DecisionTrigger(
                kind=DecisionTriggerKind.SCHEDULED_WAKE,
                source_id="autonomous-day-mara-morning-wake",
            ),
        )
    runtime.schedule(
        ScheduledWork(
            item_id="district-transit-morning-service-change",
            due_time=SimulatedTime(transit_change_minute),
            phase=TemporalPhase.SCHEDULED_WORLD,
            kind=INSTITUTIONAL_SERVICE_CHANGE,
        )
    )
    return AutonomousDay(
        world=world,
        runtime=runtime,
        _event_log=event_log,
        _pending_actions=pending_actions,
        evidence=evidence,
        focal_id=MARA_ID,
        _replay_build_options=freeze_mapping(
            {
                "include_conflicting_transit_accounts": (
                    include_conflicting_transit_accounts
                ),
                "include_ilan_transit_source_delivery": (
                    include_ilan_transit_source_delivery
                ),
                "include_deadline_governed_obligation_outcomes": (
                    include_deadline_governed_obligation_outcomes
                ),
                "include_obligation_outcome_delivery": (
                    include_obligation_outcome_delivery
                ),
                "include_consequential_choice_tradeoff_timing": (
                    include_consequential_choice_tradeoff_timing
                ),
                "include_conflict_opportunity_timing": (
                    include_conflict_opportunity_timing
                ),
                "include_service_dependent_travel": include_service_dependent_travel,
                "homeward_travel_service_recovery_minute": (
                    homeward_travel_service_recovery_minute
                ),
            }
        ),
        _mara_harness_configured=recording,
        _mara_provider_kind=(
            mara_harness.provider_kind
            if isinstance(mara_harness, RecordedDecisionPolicy)
            else None
        ),
    )


def _cli_mara_harness(
    *,
    policy_name: str,
    consequential_choice: bool,
    ollama_base_url: str | None,
    ollama_model: str | None,
    mara_harness_factory: Callable[..., MaraHarness],
) -> MaraHarness | None:
    """Construct only the explicitly selected exact-model live harness."""

    if policy_name == "offline":
        return None
    if policy_name == "scripted":
        if consequential_choice:
            return MaraHarness.from_client(
                ScriptedConsequentialChoiceDecisionClient(_MARA_SCHEDULED_WAKE_MINUTE),
                configuration_id=_SCRIPTED_CONSEQUENTIAL_CHOICE_CONFIGURATION_ID,
            )
        return MaraHarness.from_client(
            ScriptedSocialDecisionClient(_MARA_SCHEDULED_WAKE_MINUTE),
            configuration_id=_SCRIPTED_SOCIAL_CONFIGURATION_ID,
        )
    if policy_name != "ollama":
        raise ValueError("unsupported focal policy")
    if ollama_base_url is None or not ollama_base_url.strip():
        raise ValueError("Ollama base URL is required")
    if ollama_model is None or not ollama_model.strip():
        raise ValueError("Ollama model is required")
    if ollama_model.strip() != AD12_OLLAMA_MODEL:
        raise ValueError(
            f"Ollama model must be {AD12_OLLAMA_MODEL} for this integration"
        )
    return mara_harness_factory(
        base_url=ollama_base_url,
        model=ollama_model.strip(),
    )


def main(
    argv: list[str] | None = None,
    *,
    mara_harness_factory: Callable[..., MaraHarness] = MaraHarness.from_ollama,
    ollama_identity_factory: Callable[..., Mapping[str, object]] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description="Run the narrow 2084 autonomous-day successor"
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--focal-policy",
        choices=("offline", "scripted", "ollama"),
        default="offline",
        help=(
            "choose the quiet offline default, the provider-free scripted "
            "social comparison, or the explicit live Ollama policy"
        ),
    )
    parser.add_argument(
        "--consequential-choice",
        action="store_true",
        help=(
            "run the explicit conflict-to-consequence composition; requires "
            "a scripted or Ollama focal policy"
        ),
    )
    parser.add_argument(
        "--conflict-opportunity-timing",
        action="store_true",
        help=(
            "move the consequential-choice service change to 08:00 so "
            "source-backed testimony can reach Mara at her next decision"
        ),
    )
    parser.add_argument(
        "--ollama-base-url",
        help="private Ollama origin, required only with --focal-policy ollama",
    )
    parser.add_argument(
        "--ollama-model",
        help="Ollama model name, required only with --focal-policy ollama",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="show explicitly omniscient successor-day evidence",
    )
    parser.add_argument(
        "--audit-dir",
        help="write one new private live-run audit bundle to this directory",
    )
    args = parser.parse_args(argv)

    if args.focal_policy == "ollama" and (
        args.ollama_base_url is None
        or not args.ollama_base_url.strip()
        or args.ollama_model is None
        or not args.ollama_model.strip()
    ):
        parser.error(
            "--ollama-base-url and --ollama-model are required with "
            "--focal-policy ollama"
        )
    if args.focal_policy != "ollama" and (
        args.ollama_base_url is not None or args.ollama_model is not None
    ):
        parser.error(
            "--ollama-base-url and --ollama-model require --focal-policy ollama"
        )
    if args.audit_dir is not None and args.focal_policy != "ollama":
        parser.error("--audit-dir requires --focal-policy ollama")
    if args.consequential_choice and args.focal_policy == "offline":
        parser.error("--consequential-choice requires --focal-policy scripted or ollama")
    if args.conflict_opportunity_timing and not args.consequential_choice:
        parser.error(
            "--conflict-opportunity-timing requires --consequential-choice"
        )
    try:
        mara_harness = _cli_mara_harness(
            policy_name=args.focal_policy,
            consequential_choice=args.consequential_choice,
            ollama_base_url=args.ollama_base_url,
            ollama_model=args.ollama_model,
            mara_harness_factory=mara_harness_factory,
        )
    except ValueError as error:
        parser.error(str(error))

    audit_reservation = None
    audit_source_before = None
    audit_model_identity = None
    if args.audit_dir is not None:
        from scenarios.autonomous_day_audit import (
            capture_live_audit_source_state,
            fetch_ollama_model_identity,
            reserve_live_audit_directory,
        )

        try:
            audit_reservation = reserve_live_audit_directory(args.audit_dir)
            audit_source_before = capture_live_audit_source_state()
            identity_factory = (
                fetch_ollama_model_identity
                if ollama_identity_factory is None
                else ollama_identity_factory
            )
            audit_model_identity = identity_factory(
                base_url=args.ollama_base_url,
                model=args.ollama_model,
            )
        except (OSError, RuntimeError, ValueError) as error:
            parser.error(str(error))

    day = build_autonomous_day(
        seed=args.seed,
        mara_harness=mara_harness,
        include_conflicting_transit_accounts=args.consequential_choice,
        include_deadline_governed_obligation_outcomes=args.consequential_choice,
        include_obligation_outcome_delivery=args.consequential_choice,
        include_consequential_choice_tradeoff_timing=args.consequential_choice,
        include_conflict_opportunity_timing=args.conflict_opportunity_timing,
        include_service_dependent_travel=args.consequential_choice,
    )
    try:
        summary = day.run()
    except Exception:
        summary = day.runtime.summary()
        if summary.runtime_failure is None:
            raise
    output = render_autonomous_day_inspector(day, summary) if args.inspect else (
        render_autonomous_day(
            day,
            summary,
            policy_disclosure=(
                (
                    "Decision source: deterministic scripted consequential-choice "
                    "comparison (authored, not live or emergent)."
                    if args.consequential_choice
                    else "Decision source: deterministic scripted comparison "
                    "(authored, not live or emergent)."
                )
                if args.focal_policy == "scripted"
                else None
            ),
        )
    )
    print(output, end="")
    audit_passed = True
    if args.audit_dir is not None:
        from scenarios.autonomous_day_audit import write_autonomous_day_live_audit

        try:
            audit = write_autonomous_day_live_audit(
                day=day,
                summary=summary,
                directory=args.audit_dir,
                ollama_base_url=args.ollama_base_url,
                ollama_model=args.ollama_model,
                source_before=audit_source_before,
                model_identity=audit_model_identity,
                reservation=audit_reservation,
            )
            audit_passed = audit.passed
        except (OSError, RuntimeError, ValueError) as error:
            print(
                f"Live audit bundle failed: {type(error).__name__}",
                file=sys.stderr,
            )
            audit_passed = False
    return 0 if summary.reached_end_boundary and audit_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
