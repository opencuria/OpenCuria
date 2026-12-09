import { describe, expect, it } from "vitest";
import { isValidDate, nextDateAt, onceOccurrence } from "../src/scheduledTasks";
import {
  defaultScheduleDraft,
  describeSchedule,
  describeScheduleDraft,
  maxRunsPerDay,
  scheduleDraftFromTask,
  scheduleDraftToCron,
  schedulePayload,
  validateScheduleDraft,
} from "../src/scheduleDrafts";
import type { ScheduleDraft } from "../src/scheduleDrafts";
import { present } from "./testUtils";

describe("schedule drafts", () => {
  const draft = (overrides: Partial<ScheduleDraft>): ScheduleDraft => ({
    ...defaultScheduleDraft(),
    mode: "times",
    ...overrides,
  });

  it("defaults new drafts to a one-time run at the next 09:00", () => {
    const fresh = defaultScheduleDraft("UTC");
    expect(fresh).toMatchObject({ mode: "once", times: ["09:00"] });
    expect(
      present(onceOccurrence(fresh.date, "09:00", "UTC")).getTime(),
    ).toBeGreaterThan(Date.now());
    const now = new Date("2026-10-24T10:00:00Z");
    expect(nextDateAt("09:00", "UTC", now)).toBe("2026-10-25");
    expect(nextDateAt("11:00", "UTC", now)).toBe("2026-10-24");
    expect(nextDateAt("09:00", "Pacific/Kiritimati", now)).toBe("2026-10-25");
  });

  it("stores a one-time run as its local date and time", () => {
    const once = draft({ mode: "once", date: "2026-11-03", times: ["14:30"] });
    expect(schedulePayload(once)).toEqual({
      recurrence: "once",
      weekdays: [],
      local_time: "14:30",
      cron_expression: "",
      run_date: "2026-11-03",
    });
    const task = {
      recurrence: "once" as const,
      weekdays: [],
      local_time: "14:30",
      cron_expression: "",
      run_date: "2026-11-03",
    };
    expect(scheduleDraftFromTask(task)).toMatchObject({
      mode: "once",
      date: "2026-11-03",
      times: ["14:30"],
    });
    expect(describeSchedule(task)).toMatch(/^Once · .*2026 · 14:30$/);
    expect(scheduleDraftToCron(once)).toBe("30 14 3 11 *");
    expect(validateScheduleDraft(once)).toEqual({});
    expect(validateScheduleDraft({ ...once, date: "2026-02-30" })).toEqual({
      date: "Choose a date.",
    });
    expect(validateScheduleDraft({ ...once, times: [""] })).toEqual({
      times: "Enter a valid time.",
    });
    expect([
      isValidDate("2028-02-29"),
      isValidDate("2026-02-29"),
      isValidDate(""),
    ]).toEqual([true, false, false]);
  });

  it("resolves one-time runs in their zone with the backend DST policy", () => {
    // Berlin falls back on 25 Oct 2026; 09:00 is already CET.
    expect(
      onceOccurrence("2026-10-25", "09:00", "Europe/Berlin")?.toISOString(),
    ).toBe("2026-10-25T08:00:00.000Z");
    // Ambiguous 02:30 runs at the first (CEST) instant.
    expect(
      onceOccurrence("2026-10-25", "02:30", "Europe/Berlin")?.toISOString(),
    ).toBe("2026-10-25T00:30:00.000Z");
    // 02:30 does not exist when Berlin springs forward.
    expect(onceOccurrence("2026-03-29", "02:30", "Europe/Berlin")).toBeNull();
    expect(onceOccurrence("2026-10-25", "09:00", "Not/AZone")).toBeNull();
  });

  it("keeps a single time as the classic daily/weekly payload", () => {
    expect(schedulePayload(draft({ times: ["07:30"] }))).toEqual({
      recurrence: "daily",
      weekdays: [],
      local_time: "07:30",
      cron_expression: "",
      run_date: null,
    });
    expect(
      schedulePayload(draft({ weekdays: [0, 2], times: ["07:30"] })),
    ).toMatchObject({
      recurrence: "weekly",
      weekdays: [0, 2],
    });
  });

  it("compiles several times per day into compact cron expressions", () => {
    const multi = draft({
      weekdays: [0, 1, 2, 3, 4],
      times: ["18:00", "09:00", "14:30"],
    });
    expect(schedulePayload(multi)).toEqual({
      recurrence: "cron",
      weekdays: [],
      local_time: "09:00",
      cron_expression: "0 9,18 * * 1-5; 30 14 * * 1-5",
      run_date: null,
    });
    expect(
      scheduleDraftFromTask({
        recurrence: "cron",
        weekdays: [],
        local_time: "09:00",
        cron_expression: "0 9,18 * * 1-5; 30 14 * * 1-5",
        run_date: null,
      }),
    ).toMatchObject({
      mode: "times",
      weekdays: [0, 1, 2, 3, 4],
      times: ["09:00", "14:30", "18:00"],
    });
    // Saturday and Sunday (UI 5, 6) are cron 6 and 0, listed in cron order.
    expect(
      scheduleDraftToCron(draft({ weekdays: [5, 6], times: ["09:00"] })),
    ).toBe("0 9 * * 0,6");
  });

  it("round-trips repeating intervals with optional active hours", () => {
    const minutes = draft({
      mode: "interval",
      interval: "15m",
      window_enabled: true,
      window_start: 8,
      window_end: 18,
    });
    expect(scheduleDraftToCron(minutes)).toBe("*/15 8-17 * * *");
    const hours = draft({
      mode: "interval",
      interval: "2h",
      weekdays: [0, 1, 2, 3, 4],
    });
    expect(scheduleDraftToCron(hours)).toBe("0 */2 * * 1-5");
    for (const value of [minutes, hours]) {
      expect(
        scheduleDraftFromTask({
          recurrence: "cron",
          weekdays: [],
          local_time: "09:00",
          cron_expression: scheduleDraftToCron(value),
          run_date: null,
        }),
      ).toEqual(value);
    }
    expect(describeScheduleDraft(minutes)).toBe(
      "Daily · Every 15 min, 08:00–18:00",
    );
    expect(validateScheduleDraft({ ...minutes, window_end: 8 }).window).toBe(
      "End must be after start.",
    );
  });

  it("falls back to the cron editor for anything else", () => {
    const task = {
      recurrence: "cron" as const,
      weekdays: [],
      local_time: "09:00",
      cron_expression: "0  9 1 * *",
      run_date: null,
    };
    expect(scheduleDraftFromTask(task)).toMatchObject({
      mode: "cron",
      cron_expression: "0 9 1 * *",
    });
    expect(describeSchedule(task)).toBe("Day 1 of month · 09:00");
    expect(
      describeSchedule({
        recurrence: "weekly",
        weekdays: [0, 1, 2, 3, 4],
        local_time: "09:00",
        cron_expression: "",
        run_date: null,
      }),
    ).toBe("Weekdays · 09:00");
    expect(
      validateScheduleDraft(
        draft({ mode: "cron", cron_expression: "61 * * * *" }),
      ).cron_expression,
    ).toBeDefined();
    expect(maxRunsPerDay("*/15 8-17 * * *")).toBe(40);
  });
});

describe("maxRunsPerDay", () => {
  it("counts runs per calendar day rather than across all expressions", () => {
    expect(maxRunsPerDay("0 9-17/2 * * 1-5; 0 10 * * sat")).toBe(5);
    expect(maxRunsPerDay("0 9 * * *; 0 9 * * 1")).toBe(1);
    expect(maxRunsPerDay("nope")).toBe(0);
  });
});
