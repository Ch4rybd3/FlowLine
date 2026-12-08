"""Execution plan construction from configuration only (no engine-specific code).

Planning has two stages (ADR-0017):

1. When a job is created: the pre-tasks of ``pipeline.pre_tasks`` are planned for
   each evidence item, as a chain (each depends on the previous one): integrity
   verification, then identification and extraction (inventory).
2. When the pre-tasks of an evidence item are finished: the profile engines are
   compared with the artifact families found in its inventory. An engine is
   scheduled only if the inventory holds families it accepts (after the profile
   filters), or, for an engine that recognizes its inputs itself
   (``accepts_unrecognized``, e.g. Plaso), files FlowLine did not classify
   (ADR-0019). FlowLine never processes a file with a fallback of its own
   (ADR-0014).

An unavailable engine (planned, disabled) makes the job partial only if the
inventory holds artifacts it would have processed; otherwise it is simply not
applicable.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from flowline.core.config import EngineConfig, FlowLineConfig, ProfileConfig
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
    accepts_secrets: bool = False
    parameters: dict[str, int | bool | str] = field(default_factory=dict)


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


def _task(
    config: FlowLineConfig, engine: EngineConfig, evidence_id: UUID, deps: list[UUID]
) -> PlannedTask:
    return PlannedTask(
        id=uuid4(),
        engine_id=engine.id,
        worker=engine.worker,
        evidence_id=evidence_id,
        depends_on=deps,
        timeout_seconds=engine.timeout_seconds or config.security.process.default_timeout_seconds,
        max_attempts=config.pipeline.retry.default_max_attempts,
        accepts_secrets=engine.accepts_secrets,
        parameters=dict(engine.parameters),
    )


def build_pre_plan(config: FlowLineConfig, profile_id: str, evidence_ids: list[UUID]) -> Plan:
    """Stage 1: the pre-task chain of every evidence item."""
    plan = Plan()
    if config.profiles.get(profile_id) is None:
        plan.error = f"profile {profile_id!r} no longer exists in the configuration"
        return plan
    for evidence_id in evidence_ids:
        previous: list[UUID] = []
        for engine_id in config.pipeline.pre_tasks:
            engine = config.engines.get(engine_id)
            reason = _unavailable_reason(engine)
            if reason or engine is None:
                plan.entries.append(
                    PlanEntry(
                        engine_id=engine_id,
                        status=PlanEntryStatus.UNAVAILABLE,
                        stage="pre_task",
                        evidence_id=evidence_id,
                        reason=reason,
                    )
                )
                continue
            task = _task(config, engine, evidence_id, list(previous))
            plan.tasks.append(task)
            plan.entries.append(
                PlanEntry(
                    engine_id=engine.id,
                    status=PlanEntryStatus.SCHEDULED,
                    stage="pre_task",
                    evidence_id=evidence_id,
                    task_id=task.id,
                )
            )
            previous = [task.id]
    return plan


def selectable_families(profile: ProfileConfig, families: Collection[str]) -> set[str]:
    selected = set(families)
    if profile.include_families:
        selected &= set(profile.include_families)
    return selected - set(profile.exclude_families)


def build_analysis_plan(
    config: FlowLineConfig,
    profile_id: str,
    evidence_id: UUID,
    families: Collection[str],
    no_inventory_reason: str = "",
    unrecognized: int = 0,
) -> Plan:
    """Stage 2: profile engines for one evidence item, from its inventory families.

    ``unrecognized``: analysable files of the inventory that FlowLine did not classify.
    They only matter to engines declaring ``accepts_unrecognized``, and only when the
    profile does not restrict the analysis to some families (``include_families``)."""
    plan = Plan()
    profile = config.profiles.get(profile_id)
    if profile is None:
        plan.error = f"profile {profile_id!r} no longer exists in the configuration"
        return plan
    candidates = selectable_families(profile, families)
    for engine_id in profile.engines:
        engine = config.engines.get(engine_id)
        matched = sorted(candidates & set(engine.accepted_families)) if engine else []
        if (
            engine is not None
            and engine.accepts_unrecognized
            and unrecognized > 0
            and not profile.include_families
        ):
            matched.append(f"{unrecognized} unrecognized files (the engine recognizes them itself)")
        unavailable = _unavailable_reason(engine)
        if not matched:
            reason = no_inventory_reason or "no matching artifacts in the inventory"
            if unavailable:
                reason += f" (also {unavailable})"
            plan.entries.append(
                PlanEntry(
                    engine_id=engine_id,
                    status=PlanEntryStatus.NOT_APPLICABLE,
                    evidence_id=evidence_id,
                    reason=reason[:512],
                )
            )
            continue
        if unavailable or engine is None:
            plan.entries.append(
                PlanEntry(
                    engine_id=engine_id,
                    status=PlanEntryStatus.UNAVAILABLE,
                    evidence_id=evidence_id,
                    reason=f"{unavailable}; matching artifacts not processed: {', '.join(matched)}"[
                        :512
                    ],
                )
            )
            continue
        task = _task(config, engine, evidence_id, [])
        plan.tasks.append(task)
        plan.entries.append(
            PlanEntry(
                engine_id=engine.id,
                status=PlanEntryStatus.SCHEDULED,
                evidence_id=evidence_id,
                task_id=task.id,
                reason=f"families: {', '.join(matched)}"[:512],
            )
        )
    return plan
