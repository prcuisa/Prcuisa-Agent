// Shapes returned by the backend /api/v1 endpoints. Numeric money values arrive as strings (Decimal).
export type Money = string | number;

export type Me = { user_id: string; email: string | null; role: "owner" | "admin" | "viewer"; mfa: boolean; can_write: boolean; mfa_required_for_writes: boolean };

export type Overview = {
  agents: Record<string, number>;
  tasks: Record<string, number>;
  spend_today_usd: Money;
  spend_month_usd: Money;
  model_calls_today: number;
  runs_today: number;
  runs_failed_today: number;
  pending_approvals: number;
  org_daily_budget_usd: number;
  org_monthly_budget_usd: number;
  task_engine_running: boolean;
};

export type Agent = {
  id: string; code: string; slug: string; name: string; position: string; status: string; tier: string;
  model_id: string; model_id_override: string | null; daily_budget_usd: Money; monthly_budget_usd: Money;
  daily_run_limit: number; can_delegate: boolean; last_active_at: string | null; telegram_status: string | null; bot_username: string | null;
  spend_today_usd: Money; spend_month_usd: Money; runs_today: number; open_tasks: number;
};

export type AgentDetail = Agent & {
  summary: string; outputs: string[]; delegate_to: string[]; hermes_toolsets: string[]; system_prompt: string;
  prompt_overridden: boolean;
  permissions: { tool: string; access: string; requires_approval: boolean }[];
  recent_runs: { id: string; task_id: string | null; runtime: string; status: string; started_at: string; duration_ms: number | null; error: string | null }[];
  schedules: Schedule[];
};

export type Schedule = {
  id: string; agent_slug: string; agent_name: string; name: string; cron_expression: string; timezone: string;
  prompt_template: string; max_cost_usd: Money | null; enabled: boolean; last_run_at: string | null; next_run_at: string | null;
  last_task_id: string | null; last_error: string | null; run_count: number;
};

export type Session = {
  id: string; agent_slug: string; agent_name: string; channel: string; external_chat_id: string;
  started_at: string; last_message_at: string | null; messages: number;
};
export type Message = { id: string; role: string; content: string; task_id: string | null; created_at: string };

export type Task = {
  id: string; parent_task_id: string | null; root_task_id: string | null; agent_slug: string | null; agent_name: string | null;
  title: string; status: string; stage: string; priority: string; delegation_depth: number; retry_count: number;
  execution_count: number; cost_spent_usd: Money; cost_limit_usd: Money | null; error: string | null; created_at: string;
  started_at: string | null; completed_at: string | null; channel: string | null; subtasks: number;
};
export type TaskDetail = Task & {
  description: string; input_payload: unknown; output_payload: unknown; depends_on: string[]; max_retries: number;
  children: Task[];
  events: { event_type: string; from_status: string | null; to_status: string | null; actor_type: string; detail: unknown; created_at: string }[];
  approvals: { id: string; action_type: string; status: string; summary: string }[];
};

export type Approval = {
  id: string; task_id: string | null; agent_slug: string | null; agent_name: string | null; action_type: string;
  action_payload: unknown; action_hash: string; summary: string; risk_level: string; estimated_cost_usd: Money | null;
  status: string; decided_at: string | null; decision_note: string | null; expires_at: string; created_at: string;
};

export type Workflows = { schedules: Schedule[]; scheduler_running: boolean; n8n_configured: boolean };

export type Knowledge = {
  documents: { id: string; title: string; category: string | null; is_approved: boolean; source_url: string | null; owner_agent: string | null; created_at: string; excerpt: string }[];
  company_memory: { id: string; memory_type: string; content: string; importance: number; source_agent: string | null; created_at: string }[];
};

export type Analytics = {
  per_agent: { slug: string; name: string; completed: number; failed: number; blocked: number; cancelled: number; avg_seconds: number | null; retries: number }[];
  per_day: { day: string; completed: number; failed: number }[];
  runs: { total: number; succeeded: number; p50_ms: number | null; p95_ms: number | null };
};

export type Costs = {
  per_day: { day: string; cost: Money; input_tokens: number; output_tokens: number; calls: number }[];
  per_model: { model_id: string; tier: string; cost: Money; input_tokens: number; output_tokens: number; cache_read_tokens: number; calls: number; failed_calls: number }[];
  per_agent: { slug: string; name: string; cost: Money; calls: number }[];
  spend_today_usd: Money; spend_month_usd: Money; org_daily_budget_usd: number; org_monthly_budget_usd: number;
  agents: { slug: string; name: string; spend_today_usd: Money; spend_month_usd: Money; daily_budget_usd: Money; monthly_budget_usd: Money }[];
};

export type SettingsView = {
  organization: { id: string; slug: string; name: string; timezone: string; created_at: string };
  members: { id: string; email: string | null; display_name: string | null; role: string; telegram_user_id: number | null; created_at: string }[];
  model_tiers: Record<string, string>;
  effort: Record<string, string>;
  budgets: { org_daily_usd: number; org_monthly_usd: number; task_tree_usd: number; subtask_usd: number };
  security: { require_mfa_for_writes: boolean; hermes_workspace_tools: boolean; telegram_ceo_configured: boolean };
};

export type AuditEntry = { created_at: string; actor_type: string; action: string; result: string; target_type: string | null; target_id: string | null; detail: unknown };

export type Alert = {
  id: string;
  key: string;
  severity: "warning" | "critical";
  message: string;
  detail: Record<string, unknown>;
  occurrences: number;
  first_seen_at: string;
  last_seen_at: string;
  notified_at: string | null;
  resolved_at: string | null;
};
export type Alerts = { open: Alert[]; recent: Alert[] };
