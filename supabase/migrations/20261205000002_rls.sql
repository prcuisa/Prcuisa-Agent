-- Row Level Security.
-- Model: dashboard users (role `authenticated`) may READ rows of organizations they belong to.
-- All writes go through the FastAPI backend, which authenticates the user, re-checks role + MFA,
-- writes with its privileged connection and records an audit event. `anon` gets nothing.

-- Helper functions are SECURITY DEFINER so policies can consult organization_members without
-- recursive RLS evaluation. search_path is pinned to prevent hijacking.
CREATE OR REPLACE FUNCTION public.is_org_member(org uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.organization_members m
    WHERE m.organization_id = org AND m.user_id = auth.uid()
  )
$$;

CREATE OR REPLACE FUNCTION public.has_org_role(org uuid, roles public.member_role[])
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.organization_members m
    WHERE m.organization_id = org AND m.user_id = auth.uid() AND m.role = ANY (roles)
  )
$$;

REVOKE ALL ON FUNCTION public.is_org_member(uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.has_org_role(uuid, public.member_role[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.is_org_member(uuid) TO authenticated;
GRANT EXECUTE ON FUNCTION public.has_org_role(uuid, public.member_role[]) TO authenticated;

-- Enable RLS on every table and strip default privileges from anon/authenticated.
DO $$
DECLARE t text;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('REVOKE ALL ON public.%I FROM anon, authenticated', t);
  END LOOP;
END $$;

-- Read-only grants for authenticated; RLS then filters rows.
GRANT SELECT ON
  public.organizations, public.users, public.organization_members, public.agents, public.agent_channels,
  public.agent_sessions, public.tasks, public.task_events, public.agent_messages, public.memories,
  public.knowledge_documents, public.approvals, public.tool_permissions, public.agent_runs,
  public.model_usage, public.audit_logs, public.scheduled_jobs, public.system_settings
TO authenticated;
-- telegram_updates is backend-internal: no grant at all.

-- organizations / users / membership
CREATE POLICY organizations_select ON public.organizations FOR SELECT TO authenticated
  USING (public.is_org_member(id));

CREATE POLICY users_select_self_or_colleague ON public.users FOR SELECT TO authenticated
  USING (
    id = auth.uid()
    OR EXISTS (
      SELECT 1 FROM public.organization_members mine
      JOIN public.organization_members theirs ON theirs.organization_id = mine.organization_id
      WHERE mine.user_id = auth.uid() AND theirs.user_id = public.users.id
    )
  );

CREATE POLICY organization_members_select ON public.organization_members FOR SELECT TO authenticated
  USING (public.is_org_member(organization_id));

-- Tenant tables readable by any member of the organization.
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['agents','agent_channels','agent_sessions','tasks','task_events','agent_messages',
                           'memories','knowledge_documents','approvals','tool_permissions','agent_runs',
                           'model_usage','scheduled_jobs'] LOOP
    EXECUTE format(
      'CREATE POLICY %I ON public.%I FOR SELECT TO authenticated USING (public.is_org_member(organization_id))',
      t || '_member_select', t);
  END LOOP;
END $$;

-- Sensitive tables: owner/admin only.
CREATE POLICY audit_logs_admin_select ON public.audit_logs FOR SELECT TO authenticated
  USING (public.has_org_role(organization_id, ARRAY['owner','admin']::public.member_role[]));

CREATE POLICY system_settings_admin_select ON public.system_settings FOR SELECT TO authenticated
  USING (public.has_org_role(organization_id, ARRAY['owner','admin']::public.member_role[]));

-- Realtime (Supabase): publish the tables the dashboard subscribes to, if the publication exists.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'supabase_realtime') THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.tasks, public.task_events, public.approvals,
      public.agents, public.agent_runs;
  END IF;
END $$;
