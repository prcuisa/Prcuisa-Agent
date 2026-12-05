-- Phase 7: monitoring alerts. One OPEN row per (organization, key); it is resolved when the condition clears.
-- Written by the worker's monitor (privileged connection); readable by organization members for the dashboard.
CREATE TABLE public.alerts (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  organization_id  uuid NOT NULL REFERENCES public.organizations (id) ON DELETE CASCADE,
  key              text NOT NULL CHECK (key ~ '^[a-z0-9_.:-]{1,120}$'),
  severity         text NOT NULL CHECK (severity IN ('warning', 'critical')),
  message          text NOT NULL CHECK (length(message) <= 1000),
  detail           jsonb NOT NULL DEFAULT '{}'::jsonb,
  occurrences      integer NOT NULL DEFAULT 1,
  first_seen_at    timestamptz NOT NULL DEFAULT now(),
  last_seen_at     timestamptz NOT NULL DEFAULT now(),
  notified_at      timestamptz,
  resolved_at      timestamptz
);
CREATE UNIQUE INDEX alerts_one_open_per_key ON public.alerts (organization_id, key) WHERE resolved_at IS NULL;
CREATE INDEX alerts_recent ON public.alerts (organization_id, last_seen_at DESC);

ALTER TABLE public.alerts ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.alerts FROM anon, authenticated;
GRANT SELECT ON public.alerts TO authenticated;
CREATE POLICY alerts_member_select ON public.alerts FOR SELECT TO authenticated
  USING (public.is_org_member(organization_id));
