"""Task engine (Phase 4): turns a CEO request into work, runs it, and reports back.

Flow for a CEO request (root task assigned to Arthur, stage ``plan``):
  plan        Arthur answers directly (done) or returns a delegation plan (validated: allowed agents, 1-6
              subtasks, unique keys, acyclic dependencies, depth <= 5, tree size). Subtasks are created in the
              same transaction that moves the parent to ``wait``; subtasks without dependencies are enqueued.
  execute     a specialist works on a subtask with its dependencies' results and its memory as DATA.
  settle      when a subtask finishes, dependents become ready (or are cancelled if it failed); when every
              subtask has settled, the parent is re-queued once for ``consolidate``.
  consolidate Arthur merges the results (including failures) into one deliverable, sent back to the origin.

Failure policy: model/provider errors, timeouts and invalid structured output are retried with exponential
backoff up to ``max_retries`` (and never beyond ``max_executions``); budget exhaustion, run limits and paused
agents BLOCK the task for a human; refusals fail it. Every change is a guarded update with a task_events row.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from app.agents.definitions import AgentDefinition
from app.agents.registry import AgentNotFound, AgentUnavailable
from app.core.logging import get_logger
from app.models.budget import BudgetExceeded
from app.repositories.audit import AuditEvent, AuditSink
from app.runtime.runner import RunLimitExceeded, TurnInput
from app.orchestration.approvals import ApprovalDenied, ApprovalService
from app.orchestration.memory import MemoryPermissionDenied, MemoryService, has_grant
from app.orchestration.prompts import consolidate_message, plan_message, work_message
from app.orchestration.queue import WorkQueue
from app.orchestration.schemas import (WORK_SCHEMA, MemoryItem, OutputInvalid, Plan, WorkResult, parse_plan,
                                       parse_work, plan_schema)
from app.orchestration.tasks import NewTask, Task, TaskRepository

log = get_logger("task_engine")

MAX_DEPTH = 5


class Notifier(Protocol):
    async def task_reply(self, task: Task, text: str) -> None: ...
    async def ceo(self, text: str) -> None: ...


class _Blocked(Exception):
    """Needs a human (budget, limits, paused agent). Not retried."""


class _Fatal(Exception):
    """Will not succeed on retry (refusal, permission). Not retried."""


@dataclass(frozen=True)
class EngineConfig:
    tree_cost_limit_usd: Decimal = Decimal("2.00")
    subtask_cost_limit_usd: Decimal = Decimal("0.75")
    max_tree_tasks: int = 20
    retry_base_s: float = 10.0
    plan_max_tokens: int = 4096
    work_max_tokens: int = 8192
    coordinator_slug: str = "arthur"


class TaskEngine:
    def __init__(self, *, repo: TaskRepository, queue: WorkQueue | None, runner, sessions, memory: MemoryService,
                 approvals: ApprovalService, audit: AuditSink, definitions: Mapping[str, AgentDefinition],
                 organization_id: UUID, agent_ids: Mapping[str, UUID], notifier: Notifier | None = None,
                 config: EngineConfig = EngineConfig()):
        self.repo, self.queue, self._runner, self._sessions = repo, queue, runner, sessions
        self.memory, self.approvals, self._audit, self._defs = memory, approvals, audit, definitions
        self.organization_id, self._agent_ids, self.notifier, self.cfg = organization_id, dict(agent_ids), notifier, config
        # Without a model provider the engine still serves reads, cancellation and retries, but runs nothing.
        self.can_run = runner is not None

    # ================================================================ entry points
    async def submit(self, request: str, *, origin: dict | None = None, dedupe_key: str | None = None,
                     agent_slug: str | None = None, title: str | None = None,
                     cost_limit_usd: Decimal | None = None) -> tuple[UUID, bool]:
        """A new request from the CEO. Goes to the coordinator (Arthur) unless an agent is named.
        ``cost_limit_usd`` can only lower the configured tree cost limit, never raise it."""
        slug = agent_slug or self.cfg.coordinator_slug
        d = self._defs[slug]
        task_id, created = await self.repo.create(NewTask(
            organization_id=self.organization_id, agent_id=self._agent_ids[slug],
            title=title or _title_from(request), description=request,
            stage="plan" if d.can_delegate else "execute", origin=origin or {},
            cost_limit_usd=min(self.cfg.tree_cost_limit_usd, cost_limit_usd)
            if cost_limit_usd is not None else self.cfg.tree_cost_limit_usd, dedupe_key=dedupe_key))
        if created:
            await self._audit.write(AuditEvent(organization_id=self.organization_id, actor_type="user",
                                               action="task.create", result="success", target_type="task",
                                               target_id=str(task_id), agent_id=self._agent_ids[slug], task_id=task_id,
                                               detail={"channel": (origin or {}).get("channel")}))
            if origin and origin.get("session_id"):
                await self._sessions.append(self.organization_id, self._agent_ids[slug], UUID(origin["session_id"]),
                                            "user", request, task_id)
            await self._enqueue(task_id)
        return task_id, created

    async def cancel(self, task_id: UUID, *, actor: str = "user", reason: str = "cancelled by the CEO") -> list[UUID]:
        task = await self.repo.get(task_id)
        if task is None:
            return []
        ids = await self.repo.cancel_tree(task_id, actor, reason)
        if ids:
            await self._audit.write(AuditEvent(organization_id=self.organization_id, actor_type=actor, action="task.cancel",
                                               result="success", target_type="task", target_id=str(task_id),
                                               task_id=task_id, detail={"cancelled": len(ids)}))
            if task.parent_task_id and task.id in ids:
                fresh = await self.repo.get(task_id)
                await self._after_settle(fresh)
        return ids

    async def retry(self, task_id: UUID, *, actor: str = "user") -> bool:
        """Manually re-queue a FAILED or BLOCKED task (root, or a subtask whose parent is still waiting)."""
        task = await self.repo.get(task_id)
        if task is None or task.status not in ("FAILED", "BLOCKED"):
            return False
        if task.parent_task_id is not None:
            parent = await self.repo.get(task.parent_task_id)
            if not (parent.status == "IN_PROGRESS" and parent.stage == "wait"):
                return False
        ok = await self.repo.requeue(task, actor_type=actor)
        if ok:
            await self._audit.write(AuditEvent(organization_id=self.organization_id, actor_type=actor, action="task.retry",
                                               result="success", target_type="task", target_id=str(task_id),
                                               task_id=task_id, detail={"from": task.status}))
            await self._enqueue(task_id)
        return ok

    async def run(self, task_id: UUID) -> None:
        """Execute one stage of one task. Safe to call for any id, any number of times."""
        task = await self.repo.claim(task_id)
        if task is None:
            await self._handle_unclaimable(task_id)
            return
        try:
            await self._check_tree_limits(task)
            stage = {"plan": self._plan, "execute": self._execute, "consolidate": self._consolidate}[task.stage]
            await asyncio.wait_for(stage(task), timeout=task.max_runtime_seconds)
        except (BudgetExceeded, RunLimitExceeded, AgentUnavailable, _Blocked) as exc:
            await self._settle(task, "BLOCKED", error=f"{type(exc).__name__}: {exc}")
        except (_Fatal, AgentNotFound) as exc:
            await self._settle(task, "FAILED", error=str(exc))
        except TimeoutError:
            await self._retry_or_fail(task, f"timed out after {task.max_runtime_seconds}s")
        except Exception as exc:   # model errors, invalid output, transient DB/network errors
            log.warning("task_stage_failed", task=str(task.id), stage=task.stage, error=f"{type(exc).__name__}: {str(exc)[:300]}")
            await self._retry_or_fail(task, f"{type(exc).__name__}: {str(exc)[:1000]}")

    async def sweep(self) -> dict:
        """Periodic maintenance (worker): due retries and lost messages, dead workers' leases, expired approvals."""
        due = await self.repo.due_for_enqueue()
        for tid in due:
            await self._enqueue(tid)
        expired = await self.repo.expired_leases()
        for t in expired:
            await self._retry_or_fail(t, "worker lease expired (worker stopped or task hung)")
        n_approvals = await self.approvals.expire_due()
        return {"enqueued": len(due), "expired_leases": len(expired), "expired_approvals": n_approvals}

    # ================================================================ stages
    async def _plan(self, task: Task) -> None:
        coordinator = self._defs[task.agent_slug]
        team_slugs = coordinator.delegate_to
        if not has_grant(coordinator, "tasks.delegate", "write") or not team_slugs:
            raise _Fatal(f"{coordinator.slug} may not delegate")
        memories = await self.memory.retrieve(organization_id=task.organization_id, reader=coordinator,
                                              reader_id=task.assigned_agent_id, query=task.description,
                                              task_ids=[task.root_id])
        session_id = UUID(task.origin["session_id"]) if task.origin.get("session_id") else None
        text = await self._turn(task, plan_message(task.description, {s: self._defs[s] for s in team_slugs}, memories),
                                schema=plan_schema(team_slugs), max_tokens=self.cfg.plan_max_tokens, session_id=session_id)
        plan = parse_plan(text, team_slugs)
        await self._remember(task, coordinator, plan.remember)

        if plan.mode == "answer":
            if await self._settle(task, "COMPLETED", output={"output": plan.reply, "mode": "answer"}):
                await self._session_reply(task, plan.reply)
            return
        await self._delegate(task, plan)

    async def _delegate(self, task: Task, plan: Plan) -> None:
        if task.delegation_depth + 1 > MAX_DEPTH:
            raise _Fatal(f"delegation depth limit ({MAX_DEPTH}) reached")
        n, spent = await self.repo.tree_stats(task.root_id)
        if n + len(plan.subtasks) > self.cfg.max_tree_tasks:
            raise _Fatal(f"task tree would exceed {self.cfg.max_tree_tasks} tasks")
        root = task if task.parent_task_id is None else await self.repo.get(task.root_id)
        remaining = max(Decimal("0.01"), root.cost_limit_usd - spent)
        per_child = min(self.cfg.subtask_cost_limit_usd, remaining).quantize(Decimal("0.0001"))

        ids: dict[str, UUID] = {}
        async with self.repo.pool.acquire() as c, c.transaction():
            moved = await c.fetchval(
                """UPDATE public.tasks SET stage = 'wait', version = version + 1, lease_expires_at = NULL
                   WHERE id = $1 AND status = 'IN_PROGRESS' AND version = $2 RETURNING true""", task.id, task.version)
            if not moved:
                log.info("delegation_discarded", task=str(task.id), reason="task changed while planning")
                return
            for s in _topological(plan):
                ids[s.key], _ = await self.repo.create(NewTask(
                    organization_id=task.organization_id, agent_id=self._agent_ids[s.agent], title=s.title,
                    description=s.instructions, stage="execute", created_by_type="agent",
                    created_by_agent_id=task.assigned_agent_id, parent_task_id=task.id, root_task_id=task.root_id,
                    delegation_depth=task.delegation_depth + 1, priority=s.priority,
                    input_payload={"expected_output": s.expected_output, "key": s.key},
                    depends_on=tuple(ids[k] for k in s.depends_on), cost_limit_usd=per_child), conn=c)
            await self.repo._event(c, task.organization_id, task.id, "delegated", "IN_PROGRESS", "IN_PROGRESS", "agent",
                                   task.assigned_agent_id,
                                   {"subtasks": [{"key": s.key, "agent": s.agent, "task_id": str(ids[s.key])}
                                                 for s in plan.subtasks]})
        await self._audit.write(AuditEvent(organization_id=task.organization_id, actor_type="agent",
                                           actor_id=task.assigned_agent_id, action="task.delegate", result="success",
                                           agent_id=task.assigned_agent_id, task_id=task.id, target_type="task",
                                           target_id=str(task.id),
                                           detail={"subtasks": {s.key: s.agent for s in plan.subtasks}}))
        for s in plan.subtasks:
            if not s.depends_on:
                await self._enqueue(ids[s.key])
        ack = plan.reply.rstrip() + "\n\nTask " + task.short_id + ": " + ", ".join(
            f"{self._defs[s.agent].name} ({s.title})" for s in plan.subtasks)
        await self._session_reply(task, ack)
        if task.origin.get("channel") != "schedule":     # scheduled runs report once, at the end
            await self._notify(task, ack)

    async def _execute(self, task: Task) -> None:
        d = self._defs[task.agent_slug]
        deps = await self.repo.by_ids(task.depends_on)
        memories = await self.memory.retrieve(organization_id=task.organization_id, reader=d,
                                              reader_id=task.assigned_agent_id,
                                              query=f"{task.title} {task.description}",
                                              task_ids=await self.repo.tree_ids(task.root_id))
        text = await self._turn(task, work_message(task, deps, memories), schema=WORK_SCHEMA,
                                max_tokens=self.cfg.work_max_tokens)
        await self._finish_work(task, d, parse_work(text))

    async def _consolidate(self, task: Task) -> None:
        d = self._defs[task.agent_slug]
        children = await self.repo.children(task.id)
        memories = await self.memory.retrieve(organization_id=task.organization_id, reader=d,
                                              reader_id=task.assigned_agent_id, query=task.description,
                                              task_ids=await self.repo.tree_ids(task.root_id))
        text = await self._turn(task, consolidate_message(task.description, children, memories), schema=WORK_SCHEMA,
                                max_tokens=self.cfg.work_max_tokens)
        await self._finish_work(task, d, parse_work(text))

    async def _finish_work(self, task: Task, d: AgentDefinition, work: WorkResult) -> None:
        await self._remember(task, d, work.remember)
        approval_ids = await self._request_approvals(task, d, work)
        output = {"output": work.output, "approvals": approval_ids}
        if work.status == "done":
            ok = await self._settle(task, "COMPLETED", output=output)
        else:
            ok = await self._settle(task, "BLOCKED", output=output, error=f"blocked: {work.blocker or 'no reason given'}")
        if ok and task.parent_task_id is None and task.stage == "consolidate":
            await self._session_reply(task, work.output)

    # ================================================================ helpers
    async def _turn(self, task: Task, message: str, *, schema: dict, max_tokens: int,
                    session_id: UUID | None = None) -> str:
        result = await self._runner.run_turn(TurnInput(
            organization_id=task.organization_id, agent_slug=task.agent_slug, user_message=message,
            session_id=session_id, task_id=task.id, request_id=f"task-{task.short_id}-{task.execution_count}",
            max_tokens=max_tokens, json_schema=schema, persist=False))
        if result.refused:
            raise _Fatal("the model declined this task")
        if not result.completed or not result.text:
            raise OutputInvalid(f"no usable model output ({result.error or 'empty'})")
        return result.text

    async def _remember(self, task: Task, d: AgentDefinition, items: list[MemoryItem]) -> None:
        for m in items:
            try:
                mid = await self.memory.write(organization_id=task.organization_id, author=d,
                                              author_id=task.assigned_agent_id, scope=m.scope, memory_type=m.type,
                                              content=m.content, importance=m.importance, task_id=task.id)
                await self.repo.add_event(task, "memory_written", {"memory_id": str(mid), "scope": m.scope},
                                          "agent", task.assigned_agent_id)
            except MemoryPermissionDenied as exc:
                await self.repo.add_event(task, "memory_denied", {"scope": m.scope, "reason": str(exc)},
                                          "agent", task.assigned_agent_id)

    async def _request_approvals(self, task: Task, d: AgentDefinition, work: WorkResult) -> list[str]:
        ids: list[str] = []
        for r in work.approval_requests:
            try:
                ap = await self.approvals.request(
                    organization_id=task.organization_id, agent=d, agent_id=task.assigned_agent_id, task_id=task.id,
                    action_type=r.action_type, summary=r.summary, payload={"details": r.details},
                    risk_level=r.risk_level, estimated_cost_usd=r.estimated_cost_usd)
            except ApprovalDenied as exc:
                await self.repo.add_event(task, "approval_denied", {"action_type": r.action_type, "reason": str(exc)},
                                          "agent", task.assigned_agent_id)
                await self._audit.write(AuditEvent(organization_id=task.organization_id, actor_type="agent",
                                                   actor_id=task.assigned_agent_id, action="approval.request",
                                                   result="denied", agent_id=task.assigned_agent_id, task_id=task.id,
                                                   detail={"action_type": r.action_type}))
                continue
            ids.append(str(ap.id))
            await self.repo.add_event(task, "approval_requested", {"approval_id": str(ap.id), "action_type": ap.action_type},
                                      "agent", task.assigned_agent_id)
            await self._audit.write(AuditEvent(organization_id=task.organization_id, actor_type="agent",
                                               actor_id=task.assigned_agent_id, action="approval.request",
                                               result="success", agent_id=task.assigned_agent_id, task_id=task.id,
                                               target_type="approval", target_id=str(ap.id),
                                               detail={"action_type": ap.action_type, "risk": ap.risk_level}))
            if self.notifier:
                cost = f", est. ${ap.estimated_cost_usd}" if ap.estimated_cost_usd is not None else ""
                await self._safe(self.notifier.ceo(
                    f"Approval needed ({ap.risk_level} risk{cost}) from {d.name}:\n{ap.summary}\n\n"
                    f"Action: {ap.action_type}\n/approve {ap.short_id}   or   /reject {ap.short_id} <reason>"))
        return ids

    async def _settle(self, task: Task, status: str, *, output: dict | None = None, error: str | None = None) -> bool:
        ok = await self.repo.transition(task, status, output=output, error=error, from_status="IN_PROGRESS")
        if not ok:
            log.info("task_result_discarded", task=str(task.id), reason="cancelled or changed while running")
            return False
        await self._after_settle(await self.repo.get(task.id))
        return True

    async def _after_settle(self, task: Task) -> None:
        if task.status == "COMPLETED":
            for tid in await self.repo.ready_dependents(task):
                await self._enqueue(tid)
        elif task.status in ("FAILED", "CANCELLED", "BLOCKED"):
            await self.repo.cancel_dependents(task, f"dependency {task.short_id} ({task.title[:80]}) {task.status.lower()}")
        if task.parent_task_id:
            if await self.repo.resume_parent(task.parent_task_id):
                await self._enqueue(task.parent_task_id)
        elif task.status != "CANCELLED":
            await self._notify(task, _report(task))

    async def _retry_or_fail(self, task: Task, error: str) -> None:
        if task.retry_count < task.max_retries and task.execution_count < task.max_executions:
            delay = self.cfg.retry_base_s * (2 ** task.retry_count)
            ok = await self.repo.transition(task, "QUEUED", event="retry_scheduled", error=error, not_before_s=delay,
                                            bump_retry=True, from_status="IN_PROGRESS",
                                            detail={"retry": task.retry_count + 1, "delay_s": delay, "error": error[:500]})
            if ok:
                log.info("task_retry_scheduled", task=str(task.id), retry=task.retry_count + 1, delay_s=delay)
            return
        await self._settle(task, "FAILED", error=error)

    async def _handle_unclaimable(self, task_id: UUID) -> None:
        task = await self.repo.get(task_id)
        if task and task.status == "QUEUED" and task.execution_count >= task.max_executions:
            if await self.repo.transition(task, "FAILED", error=f"execution limit ({task.max_executions}) reached"):
                await self._after_settle(await self.repo.get(task_id))

    async def _check_tree_limits(self, task: Task) -> None:
        root = task if task.parent_task_id is None else await self.repo.get(task.root_id)
        _, spent = await self.repo.tree_stats(task.root_id)
        if spent >= root.cost_limit_usd:
            raise _Blocked(f"task tree cost limit ${root.cost_limit_usd} reached (spent ${spent:.4f})")
        if root.status == "CANCELLED":
            raise _Fatal("root task was cancelled")

    async def _session_reply(self, task: Task, text: str) -> None:
        sid = task.origin.get("session_id")
        if sid and task.parent_task_id is None:
            await self._sessions.append(task.organization_id, task.assigned_agent_id, UUID(sid), "assistant", text,
                                        task.id, metadata={"task_id": str(task.id)})

    async def _notify(self, task: Task, text: str) -> None:
        if self.notifier and task.parent_task_id is None and task.origin.get("channel"):
            await self._safe(self.notifier.task_reply(task, text))

    async def _enqueue(self, task_id: UUID) -> None:
        if self.queue is None:
            return
        try:
            await self.queue.enqueue_task(task_id)
        except Exception as exc:   # the sweep re-enqueues QUEUED tasks whose message was lost
            log.warning("enqueue_failed", task=str(task_id), error=type(exc).__name__)

    @staticmethod
    async def _safe(coro) -> None:
        try:
            await coro
        except Exception as exc:
            log.warning("notify_failed", error=f"{type(exc).__name__}: {str(exc)[:200]}")


def _title_from(request: str) -> str:
    first = request.strip().splitlines()[0] if request.strip() else "Request"
    return first[:120] + ("…" if len(first) > 120 else "")


def _topological(plan: Plan):
    done: set[str] = set()
    order = []
    pending = list(plan.subtasks)
    while pending:
        for s in list(pending):
            if set(s.depends_on) <= done:
                order.append(s)
                done.add(s.key)
                pending.remove(s)
    return order


def _report(task: Task) -> str:
    out = (task.output_payload or {}).get("output")
    if task.status == "COMPLETED":
        return out or f"Task {task.short_id} completed."
    if task.status == "BLOCKED":
        return f"Task {task.short_id} is blocked: {task.error}" + (f"\n\n{out}" if out else "")
    return f"Task {task.short_id} failed: {task.error}"


__all__ = ["TaskEngine", "EngineConfig", "Notifier"]
