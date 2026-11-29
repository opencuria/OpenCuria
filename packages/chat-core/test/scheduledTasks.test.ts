import { describe, expect, it } from "vitest";
import { scheduleRunWorkspaceId } from "../src/scheduledTasks";
import {
  defaultScheduleDraft,
  onceScheduleError,
  scheduleDraftWithMode,
  upcomingScheduleRuns,
  type ScheduleDraft,
} from "../src/scheduleDrafts";

const ZONE = "Europe/Berlin";
/** Tuesday, 3 November 2026, 11:00 in Berlin. */
const NOW = new Date("2026-11-03T10:00:00Z");

function draft(overrides: Partial<ScheduleDraft>): ScheduleDraft {
  return { ...defaultScheduleDraft(ZONE), ...overrides };
}

const iso = (dates: Date[]): string[] =>
  dates.map((date) => date.toISOString());

describe("schedule editor transitions", () => {

  it("moves a one-time run that has passed to the next occurrence of its time", () => {
    const past = draft({ mode: "times", date: "2026-01-01", times: ["09:00"] });
    expect(scheduleDraftWithMode(past, "once", ZONE, NOW)).toMatchObject({
      mode: "once",
      date: "2026-11-04",
    });
    const ahead = draft({ mode: "cron", date: "2026-12-24", times: ["18:00"] });
    expect(scheduleDraftWithMode(ahead, "once", ZONE, NOW).date).toBe(
      "2026-12-24",
    );
  });
});

describe("schedule timing", () => {
  it("rejects one-time runs inside a DST gap or, while enabled, in the past", () => {
    const gap = draft({ date: "2027-03-28", times: ["02:30"] });
    expect(onceScheduleError(gap, ZONE, true, NOW)).toBe(
      "This time does not exist on that date.",
    );
    const past = draft({ date: "2026-11-03", times: ["10:59"] });
    expect(onceScheduleError(past, ZONE, true, NOW)).toBe(
      "Choose a future date and time.",
    );
    // A paused or ended task may keep its past run.
    expect(onceScheduleError(past, ZONE, false, NOW)).toBe("");
    expect(
      onceScheduleError({ ...past, times: ["11:01"] }, ZONE, true, NOW),
    ).toBe("");
    expect(onceScheduleError({ ...past, mode: "times" }, ZONE, true, NOW)).toBe(
      "",
    );
  });

  it("previews upcoming runs and lets the saved next run lead", () => {
    const once = draft({ date: "2026-11-04", times: ["09:00"] });
    expect(iso(upcomingScheduleRuns(once, ZONE, { now: NOW }))).toEqual([
      "2026-11-04T08:00:00.000Z",
    ]);
    expect(
      upcomingScheduleRuns({ ...once, date: "2026-11-02" }, ZONE, { now: NOW }),
    ).toEqual([]);

    const weekdays = draft({
      mode: "times",
      weekdays: [0, 1, 2, 3, 4],
      times: ["09:00"],
    });
    expect(
      iso(upcomingScheduleRuns(weekdays, ZONE, { now: NOW, count: 3 })),
    ).toEqual([
      "2026-11-04T08:00:00.000Z",
      "2026-11-05T08:00:00.000Z",
      "2026-11-06T08:00:00.000Z",
    ]);
    expect(
      iso(
        upcomingScheduleRuns(weekdays, ZONE, {
          now: NOW,
          count: 2,
          nextRunAt: "2026-11-05T08:00:00Z",
        }),
      ),
    ).toEqual(["2026-11-05T08:00:00.000Z", "2026-11-06T08:00:00.000Z"]);
    expect(
      upcomingScheduleRuns(weekdays, "Mars/Olympus", { now: NOW }),
    ).toEqual([]);
    expect(
      upcomingScheduleRuns({ ...weekdays, weekdays: [] }, ZONE, { now: NOW }),
    ).toEqual([]);
  });
});

describe("schedule labels", () => {

  it("opens a run's chat in the workspace it ran in", () => {
    const task = { workspace_id: "ws-now" };
    expect(
      scheduleRunWorkspaceId(
        { configuration_snapshot: { workspace_id: "ws-then" } },
        task,
      ),
    ).toBe("ws-then");
    expect(scheduleRunWorkspaceId({ configuration_snapshot: {} }, task)).toBe(
      "ws-now",
    );
    expect(scheduleRunWorkspaceId({}, task)).toBe("ws-now");
  });
});
