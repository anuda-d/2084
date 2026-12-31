"""Locations, record permissions and durations supplied by the ration scenario."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SimulationRules:
    work_location: str
    allocation_location: str
    resource_id: str
    resource_proposition: str
    official_record_access_location: str
    official_record_artifact_id: str
    public_conformity_threshold: float = 0.7
    travel_duration_ticks: int = 2
    work_duration_ticks: int = 2
    diary_write_duration_ticks: int = 2
    diary_read_duration_ticks: int = 1
