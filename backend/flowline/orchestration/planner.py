"""Execution plan construction from configuration only (no engine-specific code).

Phase 1 scope: no inventory exists yet, so profile engines are scheduled per
evidence item. From Phase 2 on, selection uses the inventory (artifact
families) and ``accepted_families``; files no engine handles are reported, never
processed by a fallback (ADR-0014).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID, uuid4

from flowline.core.config import EngineConfig, FlowLineConfig
from flowline.core.models import PlanEntry, PlanEntryStatus


@dataclass
class PlannedTask:
    id: UUID
    engine_id: str
    worker: str
    evidence_id: UUID
    depends_on: list[UUID]
    timeout_seconds: int
    max_attempts: int


@dataclass
class Plan:
    tasks: list[PlannedTask] = field(default_factory=list)
    entries: list[PlanEntry] = field(default_factory=list)
    error: str | None = None


def _unavailable_reason(engine: EngineConfig | None) -> str:
    if engine is None:
        return "engine not declared in engines.yaml"
    if not engine.enabled:
        return f"engine disabled (integration_status: {engine.integration_status.value})"
    return ""


def build_plan(config: FlowLineConfig, profile_id: str, evidence_ids: list[UUID]) -> Plan:
    plan = Plan()
    profile = config.profiles.get(profile_id)
    if profile is None:
        plan.error = f"profile {profile_id!r} no longer exists in the configuration"
        return plan
    default_timeout = config.security.process.default_timeout_seconds
    max_attempts = config.pipeline.retry.default_max_attempts

    def make_task(engine: EngineConfig, evidence_id: UUID, deps: list[UUID]) -> PlannedTask:
        task = PlannedTask(
            id=uuid4(),
            engine_id=engine.id,
            worker=engine.worker,
            evidence_id=evidence_id,
            depends_on=deps,
            timeout_seconds=engine.timeout_seconds or default_timeout,
            max_attempts=max_attempts,
        )
        plan.tasks.append(task)
        plan.entries.append(
            PlanEntry(
                engine_id=engine.id,
                status=PlanEntryStatus.SCHEDULED,
                evidence_id=evidence_id,
                task_id=task.id,
            )
        )
        return task

    unavailable_reported: set[str] = set()
    for evidence_id in evidence_ids:
        pre_ids: list[UUID] = []
        for engine_id in config.pipeline.pre_tasks:
            engine = config.engines.get(engine_id)
            reason = _unavailable_reason(engine)
            if reason or engine is None:
                if engine_id not in unavailable_reported:
                    plan.entries.append(
                        PlanEntry(
                            engine_id=engine_id, status=PlanEntryStatus.UNAVAILABLE, reason=reason
                        )
                    )
                    unavailable_reported.add(engine_id)
                continue
            pre_ids.append(make_task(engine, evidence_id, []).id)
        for engine_id in profile.engines:
            engine = config.engines.get(engine_id)
            reason = _unavailable_reason(engine)
            if reason or engine is None:
                if engine_id not in unavailable_reported:
                    plan.entries.append(
                        PlanEntry(
                            engine_id=engine_id, status=PlanEntryStatus.UNAVAILABLE, reason=reason
                        )
                    )
                    unavailable_reported.add(engine_id)
                continue
            make_task(engine, evidence_id, list(pre_ids))
    if not plan.tasks:
        plan.error = "no engine available for this profile"
    return plan
