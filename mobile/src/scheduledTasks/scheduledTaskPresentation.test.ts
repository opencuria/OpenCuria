import { describe, expect, it } from "vitest";
import type {
  ScheduledTask,
  ScheduledTaskRun,
} from "@opencuria/chat-core/scheduledTasks";
import {
  activeTaskCount,
  formatRunClock,
  relativeRunTime,
  runPresentation,
  scheduleAgenda,
  taskState,
  taskStatus,
  taskStatusLine,
  type AgendaGroup,
} from "./scheduledTaskPresentation";
import {
  buildScheduledTask,
  buildScheduledTaskRun,
} from "@opencuria/chat-core/scheduledTasks.fixtures";

/** Tuesday, 3 November 2026, 11:00 on the test machine's clock. */
const NOW = new Date(2026, 10, 3, 11, 0);
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, 10, day, hour, minute).toISOString();

function task(overrides: Partial<ScheduledTask>): ScheduledTask {
  return buildScheduledTask({
    id: "task",
    workspace_id: "ws-1",
    prompt: "Do it",
    next_run_at: at(4, 9),
    created_at: at(1, 9),
    updated_at: at(1, 9),
    ...overrides,
  });
}

function run(overrides: Partial<ScheduledTaskRun>): ScheduledTaskRun {
  return buildScheduledTaskRun({
    id: "run",
    scheduled_for: at(2, 9),
    session_id: "session",
    started_at: at(2, 9),
    finished_at: at(2, 9, 6),
    ...overrides,
  });
}

/** The agenda title of the day a task next runs at `nextRunAt`. */
function dayTitle(nextRunAt: string): string | undefined {
  return scheduleAgenda([task({ next_run_at: nextRunAt })], { now: NOW })[0]
    ?.title;
}

/** A group's title and the ids of its tasks. */
function groupSummary(group: AgendaGroup): [string, string[]] {
  return [group.title, group.tasks.map((item) => item.id)];
}

describe("scheduled task agenda", () => {
  it("orders running tasks, each day's runs by time, then paused and ended tasks", () => {
    const tasks = [
      task({ id: "later", name: "Later", next_run_at: at(9, 9) }),
      task({ id: "evening", name: "Evening", next_run_at: at(3, 17) }),
      task({ id: "paused", name: "Paused", enabled: false }),
      task({ id: "running", name: "Running", is_running: true }),
      task({ id: "overdue", name: "Overdue", next_run_at: at(3, 10, 59) }),
      task({ id: "tomorrow", name: "Tomorrow", next_run_at: at(4, 9) }),
      task({
        id: "ended",
        name: "Ended",
        recurrence: "once",
        run_date: "2026-11-01",
        enabled: false,
      }),
    ];
    const groups = scheduleAgenda(tasks, { now: NOW });
    expect(groups.map(groupSummary)).toEqual([
      ["Running now", ["running"]],
      ["Today", ["overdue", "evening"]],
      ["Tomorrow", ["tomorrow"]],
      [expect.stringMatching(/Monday/), ["later"]],
      ["Paused", ["paused"]],
    ]);
    expect(
      scheduleAgenda(tasks, { now: NOW, showEnded: true }).at(-1),
    ).toMatchObject({ title: "Ended", tasks: [{ id: "ended" }] });
    expect(activeTaskCount(tasks, NOW)).toBe(6);
  });

  it("names days relative to today and runs by their clock time", () => {
    expect(dayTitle(at(3, 23))).toBe("Today");
    expect(dayTitle(at(4, 1))).toBe("Tomorrow");
    expect(dayTitle(at(6, 9))).toMatch(/Friday/);
    expect(dayTitle(at(6, 9))).not.toMatch(/2026/);
    expect(dayTitle(new Date(2027, 0, 5, 9).toISOString())).toMatch(/2027/);
    const clock = formatRunClock(new Date(at(4, 9)));
    expect(relativeRunTime(new Date(at(3, 14)), NOW)).toBe(
      `today at ${formatRunClock(new Date(at(3, 14)))}`,
    );
    expect(relativeRunTime(new Date(at(4, 9)), NOW)).toBe(
      `tomorrow at ${clock}`,
    );
    expect(relativeRunTime(new Date(at(6, 9)), NOW)).toMatch(/^Friday at /);
    expect(relativeRunTime(new Date(at(20, 9)), NOW)).toMatch(/Nov 20/);
  });

  it("puts run state before the enabled flag and an ended one-time run", () => {
    expect(taskState(task({ is_running: true, enabled: false }), NOW)).toBe(
      "running",
    );
    expect(
      taskState(
        task({
          recurrence: "once",
          run_date: "2026-11-03",
          local_time: "10:00",
        }),
        NOW,
      ),
    ).toBe("ended");
    expect(taskState(task({ enabled: false }), NOW)).toBe("paused");
    expect(taskStatusLine(task({ next_run_at: at(4, 9) }), NOW)).toEqual({
      text: `Next run tomorrow at ${formatRunClock(new Date(at(4, 9)))}`,
      tone: "muted",
    });
    expect(taskStatusLine(task({ enabled: false }), NOW).text).toBe("Paused");
    // The green status dot carries the color; the text stays muted.
    expect(taskStatusLine(task({ is_running: true }), NOW)).toEqual({
      text: "Running now",
      tone: "muted",
    });
  });
});

describe("scheduled task runs", () => {
  it("shows a previous failure until the next run starts", () => {
    expect(taskStatus("scheduled", true)).toBe("critical");
    expect(taskStatus("running", true)).toBe("positive");
    expect(taskStatus("scheduled", false)).toBeUndefined();
  });

  it("shows why a run failed or was skipped and marks manual runs", () => {
    const failed = runPresentation(
      run({ status: "error", error: "Workspace did not start." }),
      NOW,
    );
    expect(failed).toMatchObject({
      title: "Failed",
      subtitleTone: "danger",
      symbol: "xmark.circle.fill",
      symbolStatus: "critical",
      busy: false,
    });
    expect(failed.subtitle).toMatch(/· Workspace did not start\.$/);
    expect(
      runPresentation(
        run({ status: "skipped", reason: "workspace_busy", session_id: null }),
        NOW,
      ).subtitle,
    ).toMatch(/· workspace busy$/);
    expect(runPresentation(run({ trigger: "manual" }), NOW).subtitle).toMatch(
      /· Run now$/,
    );
    const today = runPresentation(
      run({ status: "running", started_at: at(3, 10) }),
      NOW,
    );
    expect(today).toMatchObject({ title: "Running", busy: true });
    expect(today.symbolStatus).toBeUndefined();
    expect(today.subtitle).toBe(
      `Today, ${formatRunClock(new Date(at(3, 10)))}`,
    );
  });
});
