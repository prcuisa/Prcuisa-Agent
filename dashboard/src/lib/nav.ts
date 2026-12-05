import {
  Activity, BarChart3, BookOpen, CheckCircle2, LayoutDashboard, ListTodo, MessagesSquare, Settings,
  Users, Wallet, Workflow, type LucideIcon,
} from "lucide-react";

export type Section = { slug: string; label: string; icon: LucideIcon; description: string };

export const SECTIONS: Section[] = [
  { slug: "", label: "Overview", icon: LayoutDashboard, description: "Organization status at a glance." },
  { slug: "employees", label: "Employees", icon: Users, description: "The ten AI employees: status, model, cost, Telegram connection, prompts and permissions." },
  { slug: "conversations", label: "Conversations", icon: MessagesSquare, description: "Per-agent conversation history from Telegram." },
  { slug: "tasks", label: "Tasks", icon: ListTodo, description: "Kanban board, parent/child tasks, execution history, retry and cancel." },
  { slug: "approvals", label: "Approvals", icon: CheckCircle2, description: "Pending actions awaiting CEO decision, bound to an exact payload hash." },
  { slug: "workflows", label: "Workflows", icon: Workflow, description: "Schedules and n8n automations, editable per agent." },
  { slug: "knowledge", label: "Knowledge Base", icon: BookOpen, description: "Approved company knowledge shared with agents." },
  { slug: "analytics", label: "Analytics", icon: BarChart3, description: "Productivity, success rate and execution time from real task records." },
  { slug: "costs", label: "Cost Center", icon: Wallet, description: "Token usage and spend per agent, model and day against budgets." },
  { slug: "health", label: "System Health", icon: Activity, description: "API, Redis, Supabase, Hermes, Telegram, workers, n8n and VPS resources." },
  { slug: "settings", label: "Settings", icon: Settings, description: "Organization, members, roles, MFA, budgets and model tiers." },
];
