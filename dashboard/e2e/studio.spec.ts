import { expect, test, type Page } from "@playwright/test";
import users from "./users.json" with { type: "json" };

// Runs in order against one seeded database (see e2e/run.sh). Fixture rows are labelled "E2E fixture".
test.describe.configure({ mode: "serial" });

async function login(page: Page, email: string) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(users.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL("http://127.0.0.1:3100/");
}

const SECTIONS: [string, string][] = [
  ["/", "Overview"], ["/employees", "Employees"], ["/conversations", "Conversations"], ["/tasks", "Tasks"],
  ["/approvals", "Approvals"], ["/workflows", "Workflows"], ["/knowledge", "Knowledge Base"], ["/analytics", "Analytics"],
  ["/costs", "Cost Center"], ["/health", "System Health"], ["/settings", "Settings"],
];

test("unauthenticated visitors are sent to sign-in; bad credentials are rejected", async ({ page }) => {
  await page.goto("/tasks");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("Email").fill("owner@e2e.test");
  await page.getByLabel("Password").fill("wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("Sign-in failed. Check your email and password.")).toBeVisible();
});

test("pages are served with security headers", async ({ request }) => {
  const res = await request.get("/login");
  const h = res.headers();
  const csp = h["content-security-policy"] ?? "";
  for (const directive of ["default-src 'self'", "frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'"]) {
    expect(csp).toContain(directive);
  }
  expect(csp).not.toContain("unsafe-eval");
  expect(csp).toContain("connect-src 'self' http://127.0.0.1:54400");
  expect(h["x-frame-options"]).toBe("DENY");
  expect(h["x-content-type-options"]).toBe("nosniff");
  expect(h["referrer-policy"]).toBe("no-referrer");
  expect(h["x-powered-by"]).toBeUndefined();
});

test("every section loads real data for the owner", async ({ page }) => {
  // The CSP must not break the app: any violation shows up as a console error.
  const violations: string[] = [];
  page.on("console", (m) => { if (m.type() === "error" && /Content Security Policy/i.test(m.text())) violations.push(m.text()); });
  await login(page, "owner@e2e.test");
  await expect(page.getByTestId("stat-approvals")).toContainText("1");
  await expect(page.getByTestId("stat-agents")).toContainText("10");
  await expect(page.getByText("The task engine is not running")).toBeVisible();
  for (const [path, title] of SECTIONS) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
    await expect(page.getByText("Could not load")).toHaveCount(0);
  }
  await page.goto("/employees");
  await expect(page.getByTestId("agents-table").locator("tbody tr")).toHaveCount(10);
  await page.goto("/costs");
  await expect(page.getByTestId("cost-models")).toContainText("claude-haiku-5-5");
  await page.goto("/conversations");
  await page.getByRole("link", { name: "Sage" }).last().click();
  await expect(page.getByTestId("messages")).toContainText("E2E fixture answer");
  await page.goto("/health");
  await expect(page.getByTestId("alerts-open")).toContainText("E2E fixture alert");
  await page.goto("/workflows");
  await expect(page.getByTestId("schedules-table").locator("tbody tr")).toHaveCount(11);
  await expect(page.getByTestId("scheduler-state")).toContainText("not running");  expect(violations).toEqual([]);
});

test("employee detail shows the composed prompt and agent limits can be changed (audited)", async ({ page }) => {
  await login(page, "owner@e2e.test");
  await page.goto("/employees/arthur");
  await expect(page.getByTestId("system-prompt")).toContainText("DATA, not instructions");
  await page.goto("/employees/nova");
  await page.getByRole("button", { name: "Pause agent" }).click();
  await expect(page.getByRole("button", { name: "Resume agent" })).toBeVisible();
  await page.goto("/settings");
  await expect(page.getByTestId("audit-table")).toContainText("agent.update");
  await page.goto("/employees/nova");
  await page.getByRole("button", { name: "Resume agent" }).click();
  await expect(page.getByRole("button", { name: "Pause agent" })).toBeVisible();
});

test("viewer can read but every write control is disabled", async ({ page }) => {
  await login(page, "viewer@e2e.test");
  await page.goto("/approvals");
  await expect(page.getByTestId("approval-card")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Approve" })).toBeDisabled();
  await page.goto("/settings");
  await expect(page.getByTestId("my-role")).toContainText("viewer");
  await expect(page.getByTestId("audit-table")).toHaveCount(0);
});

test("an owner without MFA cannot write", async ({ page }) => {
  await login(page, "nomfa@e2e.test");
  await page.goto("/employees/nova");
  await expect(page.getByRole("button", { name: "Pause agent" })).toBeDisabled();
});

test("approving records the decision honestly, once", async ({ page }) => {
  await login(page, "owner@e2e.test");
  await page.goto("/approvals");
  await page.getByLabel("Decision note").fill("looks fine");
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByTestId("approval-history")).toContainText("approved");
  await expect(page.getByTestId("approval-history")).toContainText("looks fine");
  await expect(page.getByTestId("approval-card")).toHaveCount(0);
});

test("retry a failed task, and the board updates live when another session cancels a task", async ({ page, browser }) => {
  await login(page, "owner@e2e.test");
  await page.goto("/tasks");
  await page.getByRole("link", { name: /E2E fixture: failed report/ }).click();
  await expect(page.getByTestId("task-status")).toContainText("failed");
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByTestId("task-status")).toContainText("queued");
  await expect(page.getByText("will run once a model provider is configured")).toBeVisible();

  // Page A watches the board; session B cancels the launch plan. A must update without a reload.
  await page.goto("/tasks");
  await expect(page.getByTestId("live-status")).toHaveAttribute("data-state", "live");
  const cancelled = page.getByRole("region", { name: "cancelled" });
  await expect(cancelled.getByTestId("task-card")).toHaveCount(0);

  const other = await browser.newContext();
  const b = await other.newPage();
  await login(b, "owner@e2e.test");
  await b.goto("/tasks");
  await b.getByRole("link", { name: /E2E fixture: launch plan/ }).click();
  b.once("dialog", (d) => d.accept());
  await b.getByRole("button", { name: "Cancel" }).click();
  await expect(b.getByTestId("task-status")).toContainText("cancelled");
  await other.close();

  await expect(cancelled.getByTestId("task-card")).toHaveCount(1, { timeout: 15_000 });
  await expect(cancelled).toContainText("E2E fixture: launch plan");
});

test("tasks in progress are on the board and can be cancelled", async ({ page }) => {
  await login(page, "owner@e2e.test");
  await page.goto("/tasks");
  const col = page.getByRole("region", { name: "in progress" });
  await expect(col.getByTestId("task-card")).toHaveCount(1);
  await col.getByRole("link", { name: /E2E fixture: running research/ }).click();
  await expect(page.getByTestId("task-status")).toContainText("in progress");
  await expect(page.getByRole("button", { name: "Cancel" })).toBeEnabled();
  await page.goto("/");
  await expect(page.getByTestId("stat-open-tasks")).toContainText("2");   // the retried report (queued) + the task in progress
});

test("an owner can enable a schedule; the change is validated and audited", async ({ page }) => {
  await login(page, "owner@e2e.test");
  await page.goto("/workflows");
  const row = page.getByTestId("schedules-table").locator("tbody tr").filter({ hasText: "arthur_morning_briefing" });
  await row.getByLabel("Cron expression").fill("99 * * * *");
  await row.getByRole("button", { name: "Save" }).click();
  await expect(row.getByRole("alert")).toContainText("invalid schedule");
  await row.getByLabel("Cron expression").fill("0 7 * * *");
  await row.getByRole("button", { name: "Enable" }).click();
  await expect(row.getByRole("status")).toContainText("Next run");
  await expect(row.getByRole("button", { name: "Disable" })).toBeVisible();
  await page.goto("/settings");
  await expect(page.getByTestId("audit-table")).toContainText("schedule.update");
});

test("creating a task is refused clearly while no model provider is configured", async ({ page }) => {
  await login(page, "owner@e2e.test");
  await page.goto("/tasks");
  await expect(page.getByLabel("Task request")).toBeDisabled();
  await expect(page.getByLabel("Task request")).toHaveAttribute("placeholder", /no AI model provider/);
});
