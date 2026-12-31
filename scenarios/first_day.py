"""Ration board memory experiment and terminal command."""

from __future__ import annotations

import argparse
from collections.abc import Callable

from observer.ration import render_counter
from policies.counter import CounterPolicy
from policies.institution_policy import InstitutionPolicy
from policies.mara.harness import MaraHarness
from simulation.agents import AgentState, DecisionPolicy
from simulation.ration_scene import LAST_TICK, RationScene
from simulation.world import ResourceState, WorldState
from simulation.world.institutions import (
    InstitutionState,
    OfficialRecordPublication,
    OfficialRecordRewrite,
)
from simulation.world.official_record import OfficialRecord

FOCAL_AGENT_ID = "mara-vale"
CLERK_ID = "sena-orr"
_MF10_OLLAMA_MODEL = "qwen3:4b-instruct"


def build_first_day(
    seed: int = 42, *, focal_policy: DecisionPolicy | None = None, cues: bool = True
) -> RationScene:
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("seed must be an integer")
    mara = AgentState(
        FOCAL_AGENT_ID,
        "Mara Vale",
        "focal",
        "ration office",
        "Visit the ration office. The clerk is nearby.",
    )
    clerk = AgentState(
        CLERK_ID,
        "Sena Orr",
        "clerk",
        "ration office",
        "Staff the counter.",
    )
    board = OfficialRecord(artifact_id="ration-board")
    office = InstitutionState(
        institution_id="ration-office",
        display_name="Ration Office",
        official_record=board,
        official_record_rewrite_authorized_actor_ids=("ration-office",),
    )
    world = WorldState(
        tick=0,
        seed=seed,
        travel_graph={},
        agents={mara.agent_id: mara, clerk.agent_id: clerk},
        resource=ResourceState(0, 0),
        institution=office,
        diaries={},
    )
    schedule = InstitutionPolicy(
        {},
        initial_publication_schedule={
            1: OfficialRecordPublication(board.artifact_id, "v1", "this-week", 4)
        },
        official_record_rewrite_schedule={
            2: OfficialRecordRewrite(
                actor_id=office.institution_id,
                reason="office revises the weekly schedule",
                artifact_id=board.artifact_id,
                expected_current_version_id="v1",
                version_id="v2",
                period_id="this-week",
                entitlement_packets=2,
            )
        },
    )
    return RationScene(
        world,
        schedule,
        mara,
        clerk,
        focal_policy if focal_policy is not None else CounterPolicy(),
        cues=cues,
    )


def _positive_ticks(value: str) -> int:
    ticks = int(value)
    if ticks <= 0:
        raise argparse.ArgumentTypeError("ticks must be positive")
    return ticks


def _cli_focal_policy(
    *,
    policy_name: str,
    ollama_base_url: str | None,
    ollama_model: str | None,
    mara_harness_factory: Callable[..., MaraHarness],
) -> DecisionPolicy | None:
    if policy_name == "scripted":
        return None
    if policy_name != "ollama":
        raise ValueError("unsupported focal policy")
    if ollama_base_url is None or not ollama_base_url.strip():
        raise ValueError("Ollama base URL is required")
    if ollama_model is None or not ollama_model.strip():
        raise ValueError("Ollama model is required")
    if ollama_model.strip() != _MF10_OLLAMA_MODEL:
        raise ValueError(f"Ollama model must be {_MF10_OLLAMA_MODEL} for this integration")
    return mara_harness_factory(
        base_url=ollama_base_url,
        model=ollama_model.strip(),
    )


def main(
    argv: list[str] | None = None,
    *,
    mara_harness_factory: Callable[..., MaraHarness] = MaraHarness.from_ollama,
) -> int:
    parser = argparse.ArgumentParser(
        description="Compare private recall with speech at the ration office"
    )
    parser.add_argument(
        "--no-cues",
        action="store_true",
        help="disable automatic object and location recall while allowing private searches",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--ticks", type=_positive_ticks, default=LAST_TICK)
    parser.add_argument(
        "--focal-policy",
        choices=("scripted", "ollama"),
        default="scripted",
        help="choose the scripted default or the explicit live Ollama policy",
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
        help="show explicitly omniscient development records",
    )
    args = parser.parse_args(argv)

    if args.focal_policy == "ollama" and (
        args.ollama_base_url is None
        or not args.ollama_base_url.strip()
        or args.ollama_model is None
        or not args.ollama_model.strip()
    ):
        parser.error(
            "--ollama-base-url and --ollama-model are required with --focal-policy ollama"
        )
    if args.focal_policy == "scripted" and (
        args.ollama_base_url is not None or args.ollama_model is not None
    ):
        parser.error("--ollama-base-url and --ollama-model require --focal-policy ollama")

    try:
        focal_policy = _cli_focal_policy(
            policy_name=args.focal_policy,
            ollama_base_url=args.ollama_base_url,
            ollama_model=args.ollama_model,
            mara_harness_factory=mara_harness_factory,
        )
    except ValueError as error:
        parser.error(str(error))
    simulation = build_first_day(
        seed=args.seed, focal_policy=focal_policy, cues=not args.no_cues
    )
    simulation.run(max_ticks=args.ticks)

    output = render_counter(simulation, inspect=args.inspect, policy_name=args.focal_policy)
    print(output, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
