/**
 * Complete scheduled task REST values for tests;
 * each test overrides what it checks.
 */
import type { ScheduledTask, ScheduledTaskRun } from "./scheduledTasks";

const AT = "2026-01-01T00:00:00Z";

/** @internal Test fixture. */
export function buildScheduledTask(
  overrides: Partial<ScheduledTask> = {},
): ScheduledTask {
  return {
    id: "task-1",
    name: "Task",
    workspace_id: "workspace-1",
    prompt: "",
    mode: "build",
    harness_id: "native",
    model: "",
    reasoning_effort: "",
    skill_ids: [],
    recurrence: "daily",
    weekdays: [],
    local_time: "09:00",
    run_date: null,
    cron_expression: "",
    timezone_name: "UTC",
    enabled: true,
    is_running: false,
    next_run_at: AT,
    created_at: AT,
    updated_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildScheduledTaskRun(
  overrides: Partial<ScheduledTaskRun> = {},
): ScheduledTaskRun {
  return {
    id: "run-1",
    scheduled_for: AT,
    trigger: "scheduled",
    status: "succeeded",
    session_id: null,
    started_at: null,
    finished_at: null,
    reason: "",
    error: "",
    assistant_error: "",
    assistant_finish: "",
    configuration_snapshot: {},
    ...overrides,
  };
}
