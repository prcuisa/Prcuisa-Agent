"""Telegram gateway (ADR-005): ten bots, one service.

Webhook request (fast path, before Telegram's delivery timeout):
  bot configured? -> secret header matches THIS bot (constant time) -> body size -> parse -> claim update_id
  (dedupe) -> 200, and processing continues in the background.
Processing:
  private chat + human sender only -> allowlist -> rate limit -> command or agent turn -> reply (split, plain
  text) -> mark processed.

Turns for the same chat on the same bot are serialised with a lock, so a fast second message cannot interleave
with the first reply.

Phase 4: when a work queue is configured, accepted updates go to the Redis Streams worker (durable, at-least-
once; an already-processed update is skipped). Without Redis they are processed in-process as before. Messages to
the coordinator (Arthur) become tasks in the task engine when it is available.
"""
from __future__ import annotations

import asyncio
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from app.agents.definitions import AgentDefinition
from app.agents.registry import AgentNotFound, AgentUnavailable
from app.core.logging import get_logger
from app.models.budget import BudgetExceeded, period_starts
from app.models.router import ModelCallFailed
from app.repositories.audit import AuditEvent, AuditSink
from app.runtime.runner import RunLimitExceeded, TurnInput
from app.telegram.bots import BotConfig
from app.telegram.client import TelegramAPIError, TelegramClient
from app.telegram.models import TgMessage, TgUpdate
from app.telegram.ratelimit import TokenBucketLimiter
from app.telegram.repository import TelegramRepository
from app.telegram.text import split_message

log = get_logger("telegram_gateway")

SECRET_HEADER = "x-telegram-bot-api-secret-token"
COMMANDS: list[tuple[str, str]] = [
    ("start", "Introduce this agent"),
    ("help", "List commands"),
    ("status", "Agent status and today's model spend"),
    ("reset", "Start a new conversation"),
    ("whoami", "Show your Telegram user ID"),
    ("pause", "Pause this agent (CEO only)"),
    ("resume", "Resume this agent (CEO only)"),
]
COORDINATOR_COMMANDS: list[tuple[str, str]] = [
    ("tasks", "Recent tasks and their status (CEO only)"),
    ("task", "Details of one task: /task <id> (CEO only)"),
    ("cancel", "Cancel a task and its subtasks: /cancel <id> (CEO only)"),
    ("approvals", "Pending approvals (CEO only)"),
    ("approve", "Approve: /approve <id> (CEO only)"),
    ("reject", "Reject: /reject <id> <reason> (CEO only)"),
]
ADMIN_COMMANDS = frozenset({"pause", "resume", "tasks", "task", "cancel", "approvals", "approve", "reject"})
COORDINATOR_ONLY = frozenset(c for c, _ in COORDINATOR_COMMANDS)


@dataclass(frozen=True)
class AccessPolicy:
    ceo_user_id: int | None
    allowed_user_ids: frozenset[int]

    def is_allowed(self, user_id: int) -> bool:
        return user_id in self.allowed_user_ids

    def is_admin(self, user_id: int) -> bool:
        return self.ceo_user_id is not None and user_id == self.ceo_user_id


def parse_command(text: str, bot_username: str | None = None) -> tuple[str, str] | None:
    """'/cmd@bot args' -> ('cmd', 'args'). A command addressed to a different bot is not ours."""
    if not text.startswith("/"):
        return None
    head, _, args = text[1:].partition(" ")
    name, _, target = head.partition("@")
    if target and bot_username and target.lower() != bot_username.lower():
        return None
    if not name or not name.replace("_", "").isalnum():
        return None
    return name.lower(), args.strip()


class TelegramGateway:
    def __init__(self, *, bots: Mapping[str, BotConfig], clients: Mapping[str, TelegramClient],
                 definitions: Mapping[str, AgentDefinition], repo: TelegramRepository, audit: AuditSink,
                 policy: AccessPolicy, limiter: TokenBucketLimiter, organization_id: UUID,
                 agent_ids: Mapping[str, UUID], services=None, tz: str = "Asia/Jakarta",
                 max_body_bytes: int = 1_000_000, reply_max_chunks: int = 8, queue=None, engine=None,
                 coordinator_slug: str = "arthur"):
        self.bots, self._clients, self._defs = dict(bots), dict(clients), definitions
        self.on_send_error = None     # async callable(slug): failure counter for monitoring (set by bootstrap)
        self._repo, self._audit, self._policy, self._limiter = repo, audit, policy, limiter
        self.organization_id, self._agent_ids, self._services, self._tz = organization_id, dict(agent_ids), services, tz
        self.max_body_bytes, self._max_chunks = max_body_bytes, reply_max_chunks
        self.queue, self.engine, self._coordinator = queue, engine, coordinator_slug
        self._locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()

    # ---------------------------------------------------------------- webhook fast path
    def verify_secret(self, slug: str, header_value: str | None) -> bool:
        bot = self.bots.get(slug)
        if bot is None or not header_value:
            return False
        return hmac.compare_digest(header_value.encode(), bot.secret.encode())

    async def accept(self, slug: str, update: TgUpdate) -> bool:
        """Record the update. False if it was already seen (Telegram redelivery)."""
        return await self._repo.claim_update(self.organization_id, self._agent_ids[slug], update.update_id)

    async def dispatch(self, slug: str, update: TgUpdate, raw: dict) -> None:
        """Hand an accepted update to the worker queue, or process it in-process if there is no queue."""
        if self.queue is not None:
            try:
                await self.queue.enqueue_telegram(slug, raw)
                return
            except Exception as exc:
                log.warning("telegram_enqueue_failed", agent=slug, error=type(exc).__name__)
        self.schedule(slug, update)

    def schedule(self, slug: str, update: TgUpdate) -> None:
        task = asyncio.create_task(self.process(slug, update))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self, timeout: float = 30.0) -> None:
        """Wait for in-flight background turns (shutdown and tests)."""
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=timeout)

    async def aclose(self) -> None:
        await self.drain()
        for c in self._clients.values():
            await c.aclose()

    # ---------------------------------------------------------------- processing
    async def process(self, slug: str, update: TgUpdate) -> None:
        agent_id = self._agent_ids[slug]
        try:
            if await self._repo.is_processed(agent_id, update.update_id):
                log.info("telegram_update_skipped", agent=slug, update_id=update.update_id, reason="already processed")
                return
            msg = update.message
            if msg is None or msg.text is None:
                log.info("telegram_update_ignored", agent=slug, update_id=update.update_id, reason="not a text message")
            elif msg.chat.type != "private" or msg.from_ is None or msg.from_.is_bot or msg.from_.id != msg.chat.id:
                log.info("telegram_update_ignored", agent=slug, update_id=update.update_id, reason="not a private chat")
            elif not self._policy.is_allowed(msg.from_.id):
                # Silent: an unknown user learns nothing, not even that the bot is wired to anything.
                await self._audit.write(AuditEvent(
                    organization_id=self.organization_id, actor_type="system", action="telegram.message",
                    result="denied", agent_id=agent_id, target_type="agent", target_id=slug,
                    detail={"telegram_user_id": msg.from_.id, "reason": "not allowlisted"}))
            else:
                async with self._locks.setdefault((slug, msg.chat.id), asyncio.Lock()):
                    await self._handle_allowed(slug, agent_id, update, msg)
            await self._repo.mark_processed(agent_id, update.update_id)
        except Exception as exc:  # background task: log, never raise; processed_at stays NULL for inspection
            log.error("telegram_processing_failed", agent=slug, update_id=update.update_id,
                      error=f"{type(exc).__name__}: {str(exc)[:300]}")

    async def _handle_allowed(self, slug: str, agent_id: UUID, update: TgUpdate, msg: TgMessage) -> None:
        user_id = msg.from_.id
        decision = await self._limiter.hit(slug, user_id)
        if not decision.allowed:
            await self._reply(slug, msg, f"Too many messages. Please wait {decision.retry_after_s}s and try again.")
            return
        cmd = parse_command(msg.text)
        if cmd is not None:
            await self._command(slug, agent_id, msg, *cmd)
            return
        await self._agent_turn(slug, update, msg)

    async def _agent_turn(self, slug: str, update: TgUpdate, msg: TgMessage) -> None:
        if slug == self._coordinator and self.engine is not None:
            await self._submit_task(slug, update, msg)
            return
        if self._services is None:
            await self._reply(slug, msg, "I can't answer yet: the AI model provider is not configured on the server.")
            return
        request_id = f"tg-{slug}-{update.update_id}"
        client = self._clients[slug]
        await client.send_chat_action(msg.chat.id)
        session_id = await self._services.sessions.get_or_create(self.organization_id, self._agent_ids[slug],
                                                                 str(msg.chat.id))
        try:
            result = await self._services.runner.run_turn(TurnInput(
                organization_id=self.organization_id, agent_slug=slug, user_message=msg.text,
                session_id=session_id, request_id=request_id))
        except AgentUnavailable:
            text = "I'm paused right now. The CEO can send /resume."
        except RunLimitExceeded:
            text = "I've reached my daily run limit. I'll be available again tomorrow (Asia/Jakarta)."
        except BudgetExceeded as exc:
            text = f"The AI budget is used up ({exc.scope}). No further model calls until it resets or is raised."
        except (ModelCallFailed, AgentNotFound) as exc:
            log.warning("telegram_turn_failed", agent=slug, error=str(exc)[:300])
            text = f"Something went wrong while answering. Reference: {request_id}"
        else:
            if result.refused:
                text = "I can't help with that request."
            elif not result.text:
                text = f"I couldn't produce an answer. Reference: {request_id}"
            else:
                text = result.text
        await self._reply(slug, msg, text)

    async def _submit_task(self, slug: str, update: TgUpdate, msg: TgMessage) -> None:
        session_id = await self._services.sessions.get_or_create(self.organization_id, self._agent_ids[slug],
                                                                 str(msg.chat.id))
        await self._clients[slug].send_chat_action(msg.chat.id)
        await self.engine.submit(msg.text, dedupe_key=f"tg:{slug}:{update.update_id}", origin={
            "channel": "telegram", "bot": slug, "chat_id": msg.chat.id, "message_id": msg.message_id,
            "session_id": str(session_id), "telegram_user_id": msg.from_.id})

    async def _command(self, slug: str, agent_id: UUID, msg: TgMessage, name: str, args: str) -> None:
        d = self._defs[slug]
        user_id = msg.from_.id
        if name in ADMIN_COMMANDS and not self._policy.is_admin(user_id):
            await self._audit_admin(slug, agent_id, user_id, name, "denied")
            await self._reply(slug, msg, "Only the CEO can do that.")
            return
        if name in COORDINATOR_ONLY:
            if slug != self._coordinator:
                text = f"Use {self._defs[self._coordinator].name}'s bot for /{name}."
            elif self.engine is None:
                text = "The task engine is not running on the server (AI model provider or database not configured)."
            else:
                text = await self._coordinator_command(slug, agent_id, user_id, name, args)
            await self._reply(slug, msg, text)
            return
        if name == "start":
            text = f"Hi, I'm {d.name}, {d.position} at PRCUISA Labs.\n\n{d.summary}\n\nSend me a message, or /help."
        elif name == "help":
            cmds = COMMANDS + (COORDINATOR_COMMANDS if slug == self._coordinator else [])
            text = "Commands:\n" + "\n".join(f"/{c} - {desc}" for c, desc in cmds)
        elif name == "whoami":
            text = f"Your Telegram user ID is {user_id}."
        elif name == "reset":
            archived = await self._repo.archive_session(agent_id, str(msg.chat.id))
            text = "Started a new conversation." if archived else "There was no conversation to reset."
        elif name == "status":
            text = await self._status_text(slug, agent_id)
        elif name in ("pause", "resume"):
            status = "paused" if name == "pause" else "idle"
            await self._repo.set_agent_status(agent_id, status)
            await self._audit_admin(slug, agent_id, user_id, name, "success")
            text = f"{d.name} is now {'paused' if name == 'pause' else 'active again'}."
        else:
            text = "Unknown command. Send /help for the list."
        await self._reply(slug, msg, text)

    async def _coordinator_command(self, slug: str, agent_id: UUID, user_id: int, name: str, args: str) -> str:
        eng = self.engine
        if name == "tasks":
            roots = await eng.repo.recent_roots(self.organization_id, 10)
            if not roots:
                return "No tasks yet."
            return "Recent tasks:\n" + "\n".join(f"{t.short_id}  {t.status:<11} {t.title[:60]}" for t in roots)
        if name == "approvals":
            pending = await eng.approvals.pending(self.organization_id)
            if not pending:
                return "No pending approvals."
            return "Pending approvals:\n" + "\n".join(
                f"{a.short_id}  {a.risk_level:<8} {a.agent_slug}: {a.action_type} - {a.summary[:80]}" for a in pending)
        ident, _, rest = args.partition(" ")
        if not ident:
            return f"Usage: /{name} <id>" + (" <reason>" if name == "reject" else "")
        if name in ("task", "cancel"):
            matches = await eng.repo.resolve_prefix(self.organization_id, ident)
            if len(matches) != 1:
                return "No task with that id." if not matches else "That id is ambiguous; use more characters."
            if name == "task":
                return await self._task_detail(matches[0])
            cancelled = await eng.cancel(matches[0], actor="user")
            await self._audit_admin(slug, agent_id, user_id, name, "success")
            return f"Cancelled {len(cancelled)} task(s)." if cancelled else "That task has already finished."
        matches = await eng.approvals.resolve_prefix(self.organization_id, ident)
        if len(matches) != 1:
            return "No approval with that id." if not matches else "That id is ambiguous; use more characters."
        decided = await eng.approvals.decide(approval_id=matches[0], approve=name == "approve",
                                             telegram_user_id=user_id, note=rest.strip() or None)
        await self._audit.write(AuditEvent(
            organization_id=self.organization_id, actor_type="user", action=f"approval.{name}",
            result="success" if decided else "failure", agent_id=agent_id, target_type="approval",
            target_id=str(matches[0]), detail={"telegram_user_id": user_id}))
        if decided is None:
            return "That approval is no longer pending (already decided or expired)."
        if name == "reject":
            return f"Rejected {decided.short_id}: {decided.action_type}."
        return (f"Approved {decided.short_id}: {decided.action_type}.\nNote: no executor is connected for this action "
                "yet, so nothing was performed automatically.")

    async def _task_detail(self, task_id: UUID) -> str:
        t = await self.engine.repo.get(task_id)
        lines = [f"{t.short_id} {t.status} ({t.stage}) - {t.title}", f"Cost: ${t.cost_spent_usd:.4f} of ${t.cost_limit_usd}"]
        if t.error:
            lines.append(f"Error: {t.error[:300]}")
        for c in await self.engine.repo.children(task_id):
            lines.append(f"  {c.short_id} {c.status:<11} {c.agent_slug}: {c.title[:60]}")
        return "\n".join(lines)

    async def _status_text(self, slug: str, agent_id: UUID) -> str:
        d = self._defs[slug]
        lines = [f"{d.name} ({d.position})"]
        if self._services is not None:
            agent = await self._services.registry.get(self.organization_id, slug)
            lines.append(f"Status: {agent.status}")
            lines.append(f"Model tier: {agent.tier}")
            lines.append(f"Daily budget: ${agent.budget.daily_usd}")
        else:
            lines.append("Model provider: not configured")
        day, _ = period_starts(self._tz)
        calls, cost = await self._repo.spend_today(agent_id, day)
        lines.append(f"Today: {calls} model calls, ${cost} estimated")
        return "\n".join(lines)

    async def _audit_admin(self, slug: str, agent_id: UUID, user_id: int, command: str, result: str) -> None:
        await self._audit.write(AuditEvent(
            organization_id=self.organization_id, actor_type="user", action=f"telegram.command.{command}",
            result=result, agent_id=agent_id, target_type="agent", target_id=slug,
            detail={"telegram_user_id": user_id}))

    async def _reply(self, slug: str, msg: TgMessage, text: str) -> None:
        await self.send_text(slug, msg.chat.id, text, reply_to=msg.message_id)

    async def send_text(self, slug: str, chat_id: int, text: str, *, reply_to: int | None = None) -> None:
        client = self._clients[slug]
        for i, chunk in enumerate(split_message(text, max_chunks=self._max_chunks)):
            try:
                await client.send_message(chat_id, chunk, reply_to_message_id=reply_to if i == 0 else None)
            except TelegramAPIError as exc:
                log.error("telegram_send_failed", agent=slug, error=exc.description, code=exc.error_code)
                if self.on_send_error is not None:
                    try:
                        await self.on_send_error(slug)
                    except Exception as cexc:
                        log.warning("telegram_failure_count_failed", error=str(cexc)[:200])
                raise
