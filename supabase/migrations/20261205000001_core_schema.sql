-- PRCUISA Labs AI Workforce — core schema
-- Conventions: UUID primary keys, organization_id on every tenant table, timestamptz everywhere,
-- RLS enabled on every table (policies in 20261205000002_rls.sql).

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------------------------------------------------------------- enums
CREATE TYPE public.member_role      AS ENUM ('owner', 'admin', 'viewer');
CREATE TYPE public.agent_status     AS ENUM ('active', 'idle', 'busy', 'paused', 'failed', 'disabled');
CREATE TYPE public.model_tier       AS ENUM ('lightweight', 'default', 'strong');
CREATE TYPE public.channel_type     AS ENUM ('telegram');
CREATE TYPE public.channel_status   AS ENUM ('unconfigured', 'configured', 'connected', 'error');
CREATE TYPE public.task_status      AS ENUM ('QUEUED', 'ASSIGNED', 'IN_PROGRESS', 'BLOCKED', 'REVIEW',
                                             'COMPLETED', 'FAILED', 'CANCELLED');
CREATE TYPE public.task_priority    AS ENUM ('low', 'normal', 'high', 'critical');
CREATE TYPE public.execution_mode   AS ENUM ('sequential', 'parallel');
CREATE TYPE public.message_role     AS ENUM ('user', 'assistant', 'system', 'tool');
CREATE TYPE public.memory_scope     AS ENUM ('agent', 'company', 'task');
CREATE TYPE public.approval_status  AS ENUM ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED');
CREATE TYPE public.risk_level       AS ENUM ('low', 'medium', 'high', 'critical');
CREATE TYPE public.run_status       AS ENUM ('running', 'succeeded', 'failed', 'cancelled', 'timeout');
CREATE TYPE public.actor_type       AS ENUM ('user', 'agent', 'system');

-- ---------------------------------------------------------------- helpers
CREATE OR REPLACE FUNCTION public.set_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END $$;

-- ---------------------------------------------------------------- organizations & users
CREATE TABLE public.organizations (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug        text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9-]{2,64}$'),
  name        text NOT NULL,
  timezone    text NOT NULL DEFAULT 'Asia/Jakarta',
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Profile row for a Supabase Auth user.
CREATE TABLE public.users (
  id                uuid PRIMARY KEY REFERENCES auth.users (id) ON DELETE CASCADE,
  display_name      text,
  telegram_user_id  bigint UNIQUE,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.organization_members (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  user_id          uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
  role             public.member_role NOT NULL DEFAULT 'viewer',
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, user_id)
);
CREATE INDEX organization_members_user_idx ON public.organization_members (user_id);

-- ---------------------------------------------------------------- agents
CREATE TABLE public.agents (
  id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id         uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  code                    text NOT NULL CHECK (code ~ '^AG[0-9]{2}$'),
  slug                    text NOT NULL CHECK (slug ~ '^[a-z][a-z0-9_]{1,31}$'),
  name                    text NOT NULL,
  position                text NOT NULL,
  status                  public.agent_status NOT NULL DEFAULT 'idle',
  model_tier              public.model_tier NOT NULL DEFAULT 'default',
  model_id_override       text,                      -- NULL = use tier mapping from settings
  system_prompt_override  text,                      -- NULL = use agents/prompts/<slug>.md
  config_version          integer NOT NULL DEFAULT 1,
  daily_run_limit         integer NOT NULL DEFAULT 100 CHECK (daily_run_limit >= 0),
  daily_budget_usd        numeric(12, 4) NOT NULL DEFAULT 5 CHECK (daily_budget_usd >= 0),
  monthly_budget_usd      numeric(12, 4) NOT NULL DEFAULT 100 CHECK (monthly_budget_usd >= 0),
  can_delegate            boolean NOT NULL DEFAULT false,
  last_active_at          timestamptz,
  created_at              timestamptz NOT NULL DEFAULT now(),
  updated_at              timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, code),
  UNIQUE (organization_id, slug),
  UNIQUE (id, organization_id)               -- target for composite FKs (tenant-safe references)
);

-- Secrets are NOT stored here: token_env_var holds the *name* of the env variable on the backend.
CREATE TABLE public.agent_channels (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id    uuid NOT NULL,
  agent_id           uuid NOT NULL,
  channel            public.channel_type NOT NULL DEFAULT 'telegram',
  bot_username       text,
  token_env_var      text NOT NULL CHECK (token_env_var ~ '^[A-Z][A-Z0-9_]{2,63}$'),
  status             public.channel_status NOT NULL DEFAULT 'unconfigured',
  last_checked_at    timestamptz,
  last_error         text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  UNIQUE (agent_id, channel)
);

-- One conversation session per (agent, channel, external chat). Prevents cross-agent leakage by construction.
CREATE TABLE public.agent_sessions (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id   uuid NOT NULL,
  agent_id          uuid NOT NULL,
  channel           public.channel_type NOT NULL DEFAULT 'telegram',
  external_chat_id  text NOT NULL,
  user_id           uuid REFERENCES public.users (id) ON DELETE SET NULL,
  started_at        timestamptz NOT NULL DEFAULT now(),
  last_message_at   timestamptz,
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  UNIQUE (agent_id, channel, external_chat_id),
  UNIQUE (id, agent_id)
);

-- ---------------------------------------------------------------- tasks
CREATE TABLE public.tasks (
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id      uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  parent_task_id       uuid REFERENCES public.tasks (id) ON DELETE CASCADE,
  root_task_id         uuid REFERENCES public.tasks (id) ON DELETE CASCADE,
  assigned_agent_id    uuid,
  created_by_type      public.actor_type NOT NULL,
  created_by_agent_id  uuid,
  created_by_user_id   uuid REFERENCES public.users (id) ON DELETE SET NULL,
  title                text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
  description          text NOT NULL DEFAULT '' CHECK (length(description) <= 20000),
  priority             public.task_priority NOT NULL DEFAULT 'normal',
  status               public.task_status NOT NULL DEFAULT 'QUEUED',
  execution_mode       public.execution_mode NOT NULL DEFAULT 'sequential',
  input_payload        jsonb NOT NULL DEFAULT '{}'::jsonb,
  output_payload       jsonb,
  error                text,
  deadline_at          timestamptz,
  delegation_depth     smallint NOT NULL DEFAULT 0 CHECK (delegation_depth BETWEEN 0 AND 5),
  retry_count          smallint NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
  max_retries          smallint NOT NULL DEFAULT 2 CHECK (max_retries BETWEEN 0 AND 10),
  execution_count      integer NOT NULL DEFAULT 0 CHECK (execution_count >= 0),
  max_executions       integer NOT NULL DEFAULT 5 CHECK (max_executions BETWEEN 1 AND 50),
  max_runtime_seconds  integer NOT NULL DEFAULT 900 CHECK (max_runtime_seconds BETWEEN 10 AND 86400),
  cost_limit_usd       numeric(12, 4) NOT NULL DEFAULT 1 CHECK (cost_limit_usd >= 0),
  cost_spent_usd       numeric(12, 6) NOT NULL DEFAULT 0 CHECK (cost_spent_usd >= 0),
  depends_on           uuid[] NOT NULL DEFAULT '{}',
  version              integer NOT NULL DEFAULT 1,      -- optimistic concurrency
  started_at           timestamptz,
  completed_at         timestamptz,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (assigned_agent_id, organization_id) REFERENCES public.agents (id, organization_id),
  FOREIGN KEY (created_by_agent_id, organization_id) REFERENCES public.agents (id, organization_id),
  CHECK (parent_task_id IS NULL OR parent_task_id <> id),
  CHECK ((created_by_type = 'agent') = (created_by_agent_id IS NOT NULL)),
  UNIQUE (id, organization_id)
);
CREATE INDEX tasks_org_status_idx   ON public.tasks (organization_id, status);
CREATE INDEX tasks_agent_status_idx ON public.tasks (assigned_agent_id, status);
CREATE INDEX tasks_parent_idx       ON public.tasks (parent_task_id);
CREATE INDEX tasks_root_idx         ON public.tasks (root_task_id);
CREATE INDEX tasks_deadline_idx     ON public.tasks (deadline_at) WHERE status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED');

CREATE TABLE public.task_events (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL,
  task_id          uuid NOT NULL,
  event_type       text NOT NULL,                 -- created, status_changed, delegated, retried, output, ...
  from_status      public.task_status,
  to_status        public.task_status,
  actor_type       public.actor_type NOT NULL,
  actor_id         uuid,
  detail           jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (task_id, organization_id) REFERENCES public.tasks (id, organization_id) ON DELETE CASCADE
);
CREATE INDEX task_events_task_idx ON public.task_events (task_id, created_at);

-- ---------------------------------------------------------------- conversation
CREATE TABLE public.agent_messages (
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id      uuid NOT NULL,
  agent_id             uuid NOT NULL,
  session_id           uuid NOT NULL,
  task_id              uuid,
  role                 public.message_role NOT NULL,
  content              text NOT NULL CHECK (length(content) <= 200000),
  external_message_id  text,
  metadata             jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at           timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  FOREIGN KEY (session_id, agent_id) REFERENCES public.agent_sessions (id, agent_id) ON DELETE CASCADE,
  FOREIGN KEY (task_id, organization_id) REFERENCES public.tasks (id, organization_id) ON DELETE SET NULL (task_id)
);
CREATE INDEX agent_messages_session_idx ON public.agent_messages (session_id, created_at);

-- Telegram webhook idempotency: one row per (agent, update_id).
CREATE TABLE public.telegram_updates (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL,
  agent_id         uuid NOT NULL,
  update_id        bigint NOT NULL,
  received_at      timestamptz NOT NULL DEFAULT now(),
  processed_at     timestamptz,
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  UNIQUE (agent_id, update_id)
);

-- ---------------------------------------------------------------- memory & knowledge
CREATE TABLE public.memories (
  id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id    uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  scope              public.memory_scope NOT NULL,
  agent_id           uuid,                          -- required for scope = agent
  task_id            uuid,                          -- required for scope = task
  memory_type        text NOT NULL CHECK (memory_type ~ '^[a-z_]{2,40}$'),   -- decision, fact, outcome, policy...
  content            text NOT NULL CHECK (length(content) BETWEEN 1 AND 20000),
  importance         smallint NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
  source_type        public.actor_type NOT NULL,    -- traceability: who wrote it
  source_agent_id    uuid,
  source_user_id     uuid REFERENCES public.users (id) ON DELETE SET NULL,
  source_task_id     uuid,
  shared_with_agent_ids uuid[] NOT NULL DEFAULT '{}', -- explicit authorization to read private agent memory
  expires_at         timestamptz,
  search_vector      tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  FOREIGN KEY (task_id, organization_id)  REFERENCES public.tasks (id, organization_id) ON DELETE CASCADE,
  CHECK (scope <> 'agent' OR agent_id IS NOT NULL),
  CHECK (scope <> 'task'  OR task_id  IS NOT NULL),
  CHECK (scope <> 'company' OR (agent_id IS NULL AND task_id IS NULL))
);
CREATE INDEX memories_lookup_idx ON public.memories (organization_id, scope, agent_id, task_id);
CREATE INDEX memories_search_idx ON public.memories USING gin (search_vector);

CREATE TABLE public.knowledge_documents (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id   uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  title             text NOT NULL,
  body              text NOT NULL,
  category          text NOT NULL DEFAULT 'general',
  owner_agent_id    uuid,
  is_approved       boolean NOT NULL DEFAULT false,   -- only approved docs become shared company memory
  source_url        text,
  search_vector     tsvector GENERATED ALWAYS AS (to_tsvector('simple', title || ' ' || body)) STORED,
  created_by_user_id uuid REFERENCES public.users (id) ON DELETE SET NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (owner_agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE SET NULL (owner_agent_id)
);
CREATE INDEX knowledge_documents_search_idx ON public.knowledge_documents USING gin (search_vector);

-- ---------------------------------------------------------------- approvals & permissions
CREATE TABLE public.approvals (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id       uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  task_id               uuid,
  requested_by_agent_id uuid NOT NULL,
  action_type           text NOT NULL CHECK (action_type ~ '^[a-z_.]{3,64}$'),
  action_payload        jsonb NOT NULL,
  action_hash           text NOT NULL CHECK (action_hash ~ '^[0-9a-f]{64}$'),
  summary               text NOT NULL,
  risk_level            public.risk_level NOT NULL,
  estimated_cost_usd    numeric(12, 4),
  status                public.approval_status NOT NULL DEFAULT 'PENDING',
  decided_by_user_id    uuid REFERENCES public.users (id) ON DELETE SET NULL,
  decided_at            timestamptz,
  decision_note         text,
  revision_requested    boolean NOT NULL DEFAULT false,
  expires_at            timestamptz NOT NULL,
  consumed_at           timestamptz,                -- one-time execution
  created_at            timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (requested_by_agent_id, organization_id) REFERENCES public.agents (id, organization_id),
  FOREIGN KEY (task_id, organization_id) REFERENCES public.tasks (id, organization_id) ON DELETE SET NULL (task_id),
  CHECK (consumed_at IS NULL OR status = 'APPROVED'),
  CHECK ((status = 'PENDING') = (decided_at IS NULL) OR status = 'EXPIRED')
);
CREATE INDEX approvals_org_status_idx ON public.approvals (organization_id, status, created_at DESC);

CREATE TABLE public.tool_permissions (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL,
  agent_id         uuid NOT NULL,
  tool             text NOT NULL CHECK (tool ~ '^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$'),   -- e.g. tasks.create, web.search
  access           text NOT NULL CHECK (access IN ('read', 'write', 'execute')),
  requires_approval boolean NOT NULL DEFAULT false,
  constraints      jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  UNIQUE (agent_id, tool, access)
);

-- ---------------------------------------------------------------- runs, usage, audit
CREATE TABLE public.agent_runs (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL,
  agent_id         uuid NOT NULL,
  task_id          uuid,
  session_id       uuid,
  runtime          text NOT NULL CHECK (runtime IN ('hermes', 'direct')),
  status           public.run_status NOT NULL DEFAULT 'running',
  started_at       timestamptz NOT NULL DEFAULT now(),
  finished_at      timestamptz,
  duration_ms      integer,
  error            text,
  request_id       text,
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  FOREIGN KEY (task_id, organization_id) REFERENCES public.tasks (id, organization_id) ON DELETE SET NULL (task_id),
  UNIQUE (id, organization_id)
);
CREATE INDEX agent_runs_agent_idx ON public.agent_runs (agent_id, started_at DESC);

CREATE TABLE public.model_usage (
  id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id      uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  agent_id             uuid,
  task_id              uuid,
  run_id               uuid,
  provider             text NOT NULL,
  model_id             text NOT NULL,
  tier                 public.model_tier,
  input_tokens         integer NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
  output_tokens        integer NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
  cache_read_tokens    integer NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
  cache_write_tokens   integer NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
  estimated_cost_usd   numeric(12, 6) NOT NULL DEFAULT 0 CHECK (estimated_cost_usd >= 0),
  duration_ms          integer NOT NULL DEFAULT 0,
  success              boolean NOT NULL,
  error                text,
  request_id           text,
  created_at           timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE SET NULL (agent_id),
  FOREIGN KEY (task_id, organization_id) REFERENCES public.tasks (id, organization_id) ON DELETE SET NULL (task_id),
  FOREIGN KEY (run_id, organization_id) REFERENCES public.agent_runs (id, organization_id) ON DELETE SET NULL (run_id)
);
CREATE INDEX model_usage_org_time_idx   ON public.model_usage (organization_id, created_at DESC);
CREATE INDEX model_usage_agent_time_idx ON public.model_usage (agent_id, created_at DESC);

-- Append-only audit trail.
CREATE TABLE public.audit_logs (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  organization_id  uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  actor_type       public.actor_type NOT NULL,
  actor_id         uuid,
  action           text NOT NULL,
  target_type      text,
  target_id        text,
  agent_id         uuid,
  task_id          uuid,
  request_id       text,
  result           text NOT NULL CHECK (result IN ('success', 'failure', 'denied')),
  detail           jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_logs_org_time_idx ON public.audit_logs (organization_id, created_at DESC);

CREATE OR REPLACE FUNCTION public.audit_logs_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_logs is append-only';
END $$;
CREATE TRIGGER audit_logs_no_update BEFORE UPDATE OR DELETE ON public.audit_logs
  FOR EACH ROW EXECUTE FUNCTION public.audit_logs_immutable();

-- ---------------------------------------------------------------- scheduling & settings
CREATE TABLE public.scheduled_jobs (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL,
  agent_id         uuid NOT NULL,
  name             text NOT NULL,
  cron_expression  text NOT NULL CHECK (cron_expression ~ '^[0-9*/,\- ]+$'),
  timezone         text NOT NULL DEFAULT 'Asia/Jakarta',
  prompt_template  text NOT NULL,
  max_cost_usd     numeric(12, 4) NOT NULL DEFAULT 0.50 CHECK (max_cost_usd >= 0),
  enabled          boolean NOT NULL DEFAULT false,   -- off until budgets are confirmed
  last_run_at      timestamptz,
  next_run_at      timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (agent_id, organization_id) REFERENCES public.agents (id, organization_id) ON DELETE CASCADE,
  UNIQUE (organization_id, name)
);

-- Non-secret settings only. Secrets live in backend environment variables.
CREATE TABLE public.system_settings (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  key              text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_.]{2,80}$'),
  value            jsonb NOT NULL,
  updated_by_user_id uuid REFERENCES public.users (id) ON DELETE SET NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (organization_id, key)
);

-- ---------------------------------------------------------------- updated_at triggers
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['organizations','users','agents','agent_channels','tasks','memories',
                           'knowledge_documents','scheduled_jobs','system_settings'] LOOP
    EXECUTE format('CREATE TRIGGER %I_updated_at BEFORE UPDATE ON public.%I
                    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at()', t, t);
  END LOOP;
END $$;
