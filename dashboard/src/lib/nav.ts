import {
  Activity, BarChart3, BookOpen, CheckCircle2, LayoutDashboard, ListTodo, MessagesSquare, Settings,
  Users, Wallet, Workflow, type LucideIcon,
} from "lucide-react";

export type Section = { slug: string; label: string; icon: LucideIcon; phase: string; description: string };

export const SECTIONS: Section[] = [
  { slug: "", label: "Overview", icon: LayoutDashboard, phase: "1", description: "Organization status at a glance." },
  { slug: "employees", label: "Employees", icon: Users, phase: "5", description: "The ten AI employees: status, model, cost, Telegram connection, prompts and permissions." },
  { slug: "conversations", label: "Conversations", icon: MessagesSquare, phase: "5", description: "Per-agent conversation history from Telegram." },
  { slug: "tasks", label: "Tasks", icon: ListTodo, phase: "5", description: "Kanban board, parent/child tasks, execution history, retry and cancel." },
  { slug: "approvals", label: "Approvals", icon: CheckCircle2, phase: "5", description: "Pending actions awaiting CEO decision, bound to an exact payload hash." },
  { slug: "workflows", label: "Workflows", icon: Workflow, phase: "5", description: "Schedules and n8n automations, editable per agent." },
  { slug: "knowledge", label: "Knowledge Base", icon: BookOpen, phase: "5", description: "Approved company knowledge shared with agents." },
  { slug: "analytics", label: "Analytics", icon: BarChart3, phase: "5", description: "Productivity, success rate and execution time from real task records." },
  { slug: "costs", label: "Cost Center", icon: Wallet, phase: "5", description: "Token usage and spend per agent, model and day against budgets." },
  { slug: "health", label: "System Health", icon: Activity, phase: "5", description: "API, Redis, Supabase, Hermes, Telegram, workers, n8n and VPS resources." },
  { slug: "settings", label: "Settings", icon: Settings, phase: "5", description: "Organization, members, roles, MFA, budgets and model tiers." },
];
