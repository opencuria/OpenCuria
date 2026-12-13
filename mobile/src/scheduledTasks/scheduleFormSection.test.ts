import { describe, expect, it, vi } from "vitest";
import {
  CRON_PRESETS,
  MAX_SCHEDULE_TIMES,
  defaultScheduleDraft,
  type ScheduleDraft,
} from "@opencuria/chat-core/scheduleDrafts";
import {
  enterRow,
  hasRow,
  pressRow,
  rowById,
  rowIds,
  rowOfKind,
  toggleRow,
} from "../ui/formRows.fixtures";
import {
  scheduleFormSection,
  type ScheduleSectionOptions,
} from "./scheduleFormSection";
import { deviceTimeZone } from "./scheduledTaskForm";

const ZONE = "Europe/Berlin";
/** Tuesday, 3 November 2026, 11:00 in Berlin. */
const NOW = new Date("2026-11-03T10:00:00Z");
const base = defaultScheduleDraft(ZONE);

function section(
  schedule: Partial<ScheduleDraft>,
  options: Partial<ScheduleSectionOptions> = {},
) {
  const onSchedule = vi.fn<(next: ScheduleDraft) => void>();
  const onTimezone = vi.fn<(zone: string) => void>();
  const built = scheduleFormSection({
    schedule: { ...base, ...schedule },
    timezone: ZONE,
    paused: false,
    nextRunAt: null,
    onSchedule,
    onTimezone,
    now: NOW,
    ...options,
  });
  return { section: built, rows: built.rows, onSchedule, onTimezone };
}

/** The draft the section handed to `onSchedule` last. */
function saved(onSchedule: { mock: { calls: [ScheduleDraft][] } }) {
  const call = onSchedule.mock.calls.at(-1);
  if (!call) throw new Error("The section saved no schedule.");
  return call[0];
}

describe("scheduleFormSection", () => {
  const weekdays = {
    mode: "times" as const,
    weekdays: [0, 1, 2, 3, 4],
    times: ["09:00", "14:30"],
  };

  it("previews the next runs, warns about frequent runs and shows errors", () => {
    const preview = section(weekdays).section;
    const next = preview.rows.at(-1);
    expect(next).toMatchObject({ tone: "accent" });
    expect(next).toHaveProperty("value", expect.stringMatching(/^Today at /));
    expect(preview.footer).toMatch(/^Then .+ and .+\./);
    expect(section({ mode: "interval", interval: "5m" }).section).toMatchObject(
      {
        footer: "Up to 288 runs a day. Each run starts a new chat.",
        footerTone: "warning",
      },
    );
    const failing = section(weekdays, {
      error: "Choose at least one day.",
    }).section;
    expect(failing).toMatchObject({
      footer: "Choose at least one day.",
      footerTone: "danger",
    });
    expect(failing.rows.at(-1)).toMatchObject({ value: "—" });
    expect(section(weekdays, { paused: true }).rows.at(-1)).toMatchObject({
      value: "Paused",
      tone: "muted",
    });
  });

  it("shows the rows of each repeat mode", () => {
    const common = ["schedule-mode", "schedule-timezone", "schedule-next-run"];
    const ids = (mode: ScheduleDraft["mode"], extra = {}) =>
      rowIds(section({ mode, ...extra }).rows).filter(
        (id) => !common.includes(id),
      );
    expect(ids("once")).toEqual(["schedule-date", "schedule-time"]);
    expect(ids("times", { times: ["09:00"] })).toEqual([
      "schedule-days",
      "schedule-time-0",
      "schedule-add-time",
    ]);
    expect(ids("interval")).toEqual([
      "schedule-days",
      "schedule-interval",
      "schedule-window",
    ]);
    expect(ids("interval", { window_enabled: true })).toEqual([
      "schedule-days",
      "schedule-interval",
      "schedule-window",
      "schedule-window-start",
      "schedule-window-end",
    ]);
    expect(ids("cron")).toEqual(["schedule-cron", "schedule-cron-preset"]);
  });

  it("switches the mode through the draft rules of chat-core", () => {
    const { rows, onSchedule } = section(weekdays);
    enterRow(rows, "schedule-mode", "times");
    expect(saved(onSchedule)).toMatchObject(weekdays);
    enterRow(rows, "schedule-mode", "cron");
    expect(saved(onSchedule)).toMatchObject({
      mode: "cron",
      cron_expression: "0 9 * * 1-5; 30 14 * * 1-5",
    });
  });

  it("edits, adds and removes the times of a times schedule", () => {
    const { rows, onSchedule } = section(weekdays);
    expect(rowById(rows, "schedule-time-1")).toMatchObject({
      label: "Time 2",
    });
    enterRow(rows, "schedule-time-1", "16:00");
    expect(saved(onSchedule).times).toEqual(["09:00", "16:00"]);
    rowOfKind(rows, "schedule-time-0", "date").onRemove?.();
    expect(saved(onSchedule).times).toEqual(["14:30"]);
    pressRow(rows, "schedule-add-time");
    expect(saved(onSchedule).times).toEqual(["09:00", "14:30", "15:30"]);
    rowOfKind(rows, "schedule-days", "weekdays").onChange([5, 6]);
    expect(saved(onSchedule).weekdays).toEqual([5, 6]);

    const single = section({ ...weekdays, times: ["09:00"] }).rows;
    expect(rowById(single, "schedule-time-0")).toMatchObject({
      label: "Time",
      onRemove: undefined,
    });
    expect(rowById(single, "schedule-days")).toMatchObject({
      summary: "Weekdays",
    });
    expect(
      rowById(section({ ...weekdays, weekdays: [] }).rows, "schedule-days"),
    ).toMatchObject({ summary: "None" });
  });

  it("stops adding times at the maximum and while disabled", () => {
    const full = Array.from(
      { length: MAX_SCHEDULE_TIMES },
      (_, hour) => `${String(hour).padStart(2, "0")}:00`,
    );
    const add = (extra: Partial<ScheduleDraft>, disabled = false) =>
      rowById(
        section({ ...weekdays, ...extra }, { disabled }).rows,
        "schedule-add-time",
      );
    expect(add({ times: full.slice(1) })).toMatchObject({ disabled: false });
    expect(add({ times: full })).toMatchObject({ disabled: true });
    expect(add({}, true)).toMatchObject({ disabled: true });
  });

  it("sets the date and time of a one-off run", () => {
    const { rows, onSchedule } = section({ mode: "once", times: [] });
    expect(rowById(rows, "schedule-time")).toMatchObject({ value: "09:00" });
    enterRow(rows, "schedule-date", "2026-12-24");
    expect(saved(onSchedule).date).toBe("2026-12-24");
    enterRow(rows, "schedule-time", "18:15");
    expect(saved(onSchedule).times).toEqual(["18:15"]);
  });

  it("limits an interval to a window of whole hours", () => {
    const { rows, onSchedule } = section({
      mode: "interval",
      window_enabled: true,
    });
    const start = rowOfKind(rows, "schedule-window-start", "picker");
    const end = rowOfKind(rows, "schedule-window-end", "picker");
    expect(start.groups[0]?.options.at(0)).toEqual({
      value: "0",
      label: "00:00",
    });
    expect(end.groups[0]?.options.at(-1)).toEqual({
      value: "24",
      label: "24:00",
    });
    enterRow(rows, "schedule-window-end", "20");
    expect(saved(onSchedule).window_end).toBe(20);
    enterRow(rows, "schedule-window-start", "7");
    expect(saved(onSchedule).window_start).toBe(7);
    enterRow(rows, "schedule-interval", "30m");
    expect(saved(onSchedule).interval).toBe("30m");
    toggleRow(rows, "schedule-window", false);
    expect(saved(onSchedule).window_enabled).toBe(false);
  });

  it("offers cron presets and marks other expressions as custom", () => {
    const [preset] = CRON_PRESETS;
    const custom = section({ mode: "cron", cron_expression: "1 2 3 4 5" });
    const picker = rowOfKind(custom.rows, "schedule-cron-preset", "picker");
    expect(picker.value).toBe("");
    expect(picker.groups[0]?.options[0]).toEqual({
      value: "",
      label: "Custom",
    });
    enterRow(custom.rows, "schedule-cron-preset", "");
    expect(custom.onSchedule).not.toHaveBeenCalled();
    enterRow(custom.rows, "schedule-cron-preset", preset.expression);
    expect(saved(custom.onSchedule).cron_expression).toBe(preset.expression);
    enterRow(custom.rows, "schedule-cron", "*/5 * * * *");
    expect(saved(custom.onSchedule).cron_expression).toBe("*/5 * * * *");

    const known = section({
      mode: "cron",
      cron_expression: ` ${preset.expression} `,
    }).rows;
    const knownPicker = rowOfKind(known, "schedule-cron-preset", "picker");
    expect(knownPicker.value).toBe(preset.expression);
    expect(knownPicker.groups[0]?.options).toHaveLength(CRON_PRESETS.length);
  });

  it("explains cron fields and names a time zone other than the device's", () => {
    const cron = section({ mode: "cron", cron_expression: "0 9 * * *" });
    expect(cron.section.footer).toMatch(/^Five fields: minute, hour/);
    const zone = deviceTimeZone() === ZONE ? "Asia/Tokyo" : ZONE;
    const elsewhere = section(
      { mode: "cron", cron_expression: "0 9 * * *" },
      {
        timezone: zone,
        paused: true,
      },
    );
    expect(elsewhere.section.footer).toMatch(
      new RegExp(`Times above are in ${zone}\\.$`),
    );
    expect(elsewhere.section.footer).not.toMatch(/Then /);
    enterRow(elsewhere.rows, "schedule-timezone", "UTC");
    expect(elsewhere.onTimezone).toHaveBeenCalledWith("UTC");
  });

  it("shows no next run for a one-off run in the past", () => {
    const past = section({ mode: "once", date: "2026-11-01" }).rows;
    expect(rowById(past, "schedule-next-run")).toMatchObject({
      value: "None",
      tone: "muted",
    });
    expect(hasRow(past, "schedule-days")).toBe(false);
  });
});
