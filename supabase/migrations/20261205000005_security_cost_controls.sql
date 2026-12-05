-- Phase 6: atomic budget reservations, scheduler bookkeeping, privilege hygiene.

-- ---------------------------------------------------------------- budget reservations
-- Worst-case cost of an in-flight model call. Budget checks count recorded spend PLUS live reservations,
-- and reserve under a per-organization advisory lock, so concurrent calls cannot jointly overshoot.
-- A reservation is deleted when its call is accounted; expires_at bounds the damage of a crashed worker.
CREATE TABLE public.budget_reservations (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  agent_id         uuid REFERENCES public.agents (id) ON DELETE CASCADE,
  task_id          uuid REFERENCES public.tasks (id) ON DELETE CASCADE,
  amount_usd       numeric(12, 6) NOT NULL CHECK (amount_usd >= 0),
  created_at       timestamptz NOT NULL DEFAULT now(),
  expires_at       timestamptz NOT NULL
);
CREATE INDEX budget_reservations_org_live ON public.budget_reservations (organization_id, expires_at);
CREATE INDEX budget_reservations_task ON public.budget_reservations (task_id) WHERE task_id IS NOT NULL;

ALTER TABLE public.budget_reservations ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.budget_reservations FROM anon, authenticated;   -- backend-internal

-- ---------------------------------------------------------------- scheduler
ALTER TABLE public.scheduled_jobs
  ADD COLUMN last_task_id   uuid REFERENCES public.tasks (id) ON DELETE SET NULL,
  ADD COLUMN last_error     text CHECK (length(last_error) <= 2000),
  ADD COLUMN run_count      integer NOT NULL DEFAULT 0;
CREATE INDEX scheduled_jobs_due ON public.scheduled_jobs (next_run_at) WHERE enabled;

-- ---------------------------------------------------------------- privilege hygiene
-- No function in public is meant to be called by the API roles except the two RLS helpers.
REVOKE EXECUTE ON FUNCTION public.set_updated_at() FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.audit_logs_immutable() FROM PUBLIC, anon, authenticated;
-- Supabase's default privileges grant EXECUTE to anon on every new function; REVOKE ... FROM PUBLIC in
-- migration 000002 does not remove that explicit grant. The RLS helpers are for signed-in users only.
REVOKE EXECUTE ON FUNCTION public.is_org_member(uuid) FROM anon;
REVOKE EXECUTE ON FUNCTION public.has_org_role(uuid, public.member_role[]) FROM anon;
-- Sequences behind identity columns are backend-internal too.
DO $$
DECLARE s text;
BEGIN
  FOR s IN SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'S' LOOP
    EXECUTE format('REVOKE ALL ON SEQUENCE public.%I FROM anon, authenticated', s);
  END LOOP;
END $$;
