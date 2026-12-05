// Mirrors the database enum public.task_status. The engine uses QUEUED, IN_PROGRESS (stage "wait" while
// subtasks run), BLOCKED, COMPLETED, FAILED and CANCELLED; ASSIGNED and REVIEW exist in the enum but are unused.
export const TASK_STATUSES = ["QUEUED", "ASSIGNED", "IN_PROGRESS", "BLOCKED", "REVIEW", "COMPLETED", "FAILED", "CANCELLED"] as const;
export const OPEN_TASK_STATUSES: readonly string[] = ["QUEUED", "ASSIGNED", "IN_PROGRESS", "BLOCKED", "REVIEW"];
export const BOARD_COLUMNS = ["QUEUED", "IN_PROGRESS", "BLOCKED", "COMPLETED", "FAILED", "CANCELLED"] as const;
