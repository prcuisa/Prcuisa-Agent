-- Phase 4: orchestration state for the task engine and worker.
--
-- tasks.stage      what the next execution of this task does:
--                  plan        (Arthur decides: answer directly or delegate)
--                  execute     (a specialist does the work)
--                  wait        (parent waiting for its subtasks; not claimable)
--                  consolidate (Arthur merges subtask results into one deliverable)
-- tasks.origin     where the request came from and where to report back (e.g. a Telegram chat). No secrets.
-- tasks.not_before retry backoff: the worker will not run the task before this time.
-- tasks.lease_expires_at  set when a worker claims the task; an expired lease means the worker died.
-- tasks.dedupe_key idempotent creation (e.g. one root task per Telegram update).

ALTER TABLE public.tasks
  ADD COLUMN stage text NOT NULL DEFAULT 'execute' CHECK (stage IN ('plan', 'execute', 'wait', 'consolidate')),
  ADD COLUMN origin jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN not_before timestamptz,
  ADD COLUMN lease_expires_at timestamptz,
  ADD COLUMN dedupe_key text CHECK (dedupe_key IS NULL OR length(dedupe_key) BETWEEN 1 AND 200);

CREATE UNIQUE INDEX tasks_dedupe_idx ON public.tasks (organization_id, dedupe_key) WHERE dedupe_key IS NOT NULL;
CREATE INDEX tasks_runnable_idx ON public.tasks (not_before) WHERE status = 'QUEUED';
CREATE INDEX tasks_lease_idx ON public.tasks (lease_expires_at) WHERE status = 'IN_PROGRESS';

-- Approvals decided from Telegram have no dashboard user; keep the Telegram identity for traceability, and the
-- outcome of executing the approved action (or why it was not executed).
ALTER TABLE public.approvals
  ADD COLUMN decided_by_telegram_user_id bigint,
  ADD COLUMN execution_result jsonb;

CREATE INDEX approvals_pending_expiry_idx ON public.approvals (expires_at) WHERE status = 'PENDING';
