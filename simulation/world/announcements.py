"""Office publications, rewrites and claims."""

from __future__ import annotations

from dataclasses import dataclass

from simulation.delivery import deliver
from simulation.events import EventLog, Observation
from simulation.world import WorldState
from simulation.world.institutions import (
    InstitutionDecisionPolicy,
    InstitutionView,
    OfficialRecordRewrite,
)


@dataclass
class OfficeAnnouncements:
    """Validate office publications and broadcast authorized public claims."""

    world: WorldState
    log: EventLog
    policy: InstitutionDecisionPolicy

    def rewrite(self, rewrite: OfficialRecordRewrite) -> None:
        institution = self.world.institution
        attempted = self.log.record(
            tick=self.world.tick,
            kind="official_record_rewrite_attempted",
            actor_id=rewrite.actor_id,
            details={
                "reason": rewrite.reason,
                "artifact_id": rewrite.artifact_id,
                "expected_current_version_id": rewrite.expected_current_version_id,
                "version_id": rewrite.version_id,
                "period_id": rewrite.period_id,
                "entitlement_packets": rewrite.entitlement_packets,
            },
        )
        if (
            rewrite.actor_id
            not in institution.official_record_rewrite_authorized_actor_ids
        ):
            self.log.record(
                tick=self.world.tick,
                kind="official_record_rewrite_rejected",
                actor_id=rewrite.actor_id,
                caused_by=(attempted.event_id,),
                details={"reason": "actor is not authorized to rewrite this record"},
            )
            return

        prior_publication = next(
            (
                event
                for event in reversed(self.log.events)
                if event.kind
                in {"official_record_published", "official_record_rewritten"}
                and event.details.get("artifact_id") == rewrite.artifact_id
                and event.details.get("version_id")
                == rewrite.expected_current_version_id
            ),
            None,
        )
        try:
            version = institution.official_record.rewrite(
                artifact_id=rewrite.artifact_id,
                expected_current_version_id=rewrite.expected_current_version_id,
                version_id=rewrite.version_id,
                period_id=rewrite.period_id,
                entitlement_packets=rewrite.entitlement_packets,
            )
        except ValueError:
            self.log.record(
                tick=self.world.tick,
                kind="official_record_rewrite_rejected",
                actor_id=rewrite.actor_id,
                caused_by=(attempted.event_id,),
                details={"reason": "official record rejected the requested rewrite"},
            )
            return

        self.log.record(
            tick=self.world.tick,
            kind="official_record_rewritten",
            actor_id=rewrite.actor_id,
            caused_by=(
                (attempted.event_id, prior_publication.event_id)
                if prior_publication is not None
                else (attempted.event_id,)
            ),
            details={
                "reason": rewrite.reason,
                "artifact_id": version.artifact_id,
                "version_id": version.version_id,
                "period_id": version.period_id,
                "entitlement_packets": version.entitlement_packets,
                "previous_version_id": version.previous_version_id,
            },
        )

    def apply(self) -> tuple[Observation, ...]:
        institution = self.world.institution
        view = InstitutionView(
            tick=self.world.tick,
            records=dict(institution.records),
            reports=tuple(institution.reports),
        )
        publication = self.policy.choose_initial_publication(view)
        if publication is not None:
            version = institution.official_record.publish_initial(
                artifact_id=publication.artifact_id,
                version_id=publication.version_id,
                period_id=publication.period_id,
                entitlement_packets=publication.entitlement_packets,
            )
            self.log.record(
                tick=self.world.tick,
                kind="official_record_published",
                actor_id=institution.institution_id,
                details={
                    "artifact_id": version.artifact_id,
                    "version_id": version.version_id,
                    "period_id": version.period_id,
                    "entitlement_packets": version.entitlement_packets,
                    "previous_version_id": version.previous_version_id,
                },
            )

        rewrite = self.policy.choose_official_record_rewrite(view)
        if rewrite is not None:
            self.rewrite(rewrite)

        claim = self.policy.choose_claim(view)
        if claim is None:
            return ()
        prior_claim = institution.last_public_claim_event_id
        event = self.log.record(
            tick=self.world.tick,
            kind="official_claim_issued",
            actor_id=institution.institution_id,
            caused_by=(prior_claim,) if prior_claim is not None else (),
            details={
                "proposition": claim.proposition,
                "asserted_value": claim.asserted_value,
                "revises_event_id": prior_claim,
            },
        )
        institution.records["current_public_claim"] = claim.asserted_value
        institution.last_public_claim_event_id = event.event_id
        delivered: list[Observation] = []
        for agent_id in self.world.agents:
            observation = deliver(
                self.log,
                self.world.agents[agent_id],
                event_id=event.event_id,
                source=institution.display_name + " broadcast",
                delivery_tick=self.world.tick,
                details={
                    "evidence_kind": "official_resource_claim",
                    "proposition": claim.proposition,
                    "asserted_value": claim.asserted_value,
                    "revises_event_id": prior_claim,
                },
            )
            delivered.append(observation)
        return tuple(delivered)
