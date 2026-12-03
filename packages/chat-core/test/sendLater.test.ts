import { describe, expect, it } from "vitest";

import {
  sendLaterError,
  sendLaterOptions,
  sendLaterTaskInput,
} from "../src/sendLater";

/** Local wall-clock date, independent of the test machine's zone. */
function local(year: number, month: number, day: number, time = "00:00"): Date {
  const [hour = 0, minute = 0] = time.split(":").map(Number);
  return new Date(year, month - 1, day, hour, minute);
}

describe("sendLaterOptions", () => {
  it("offers an hour from now, tomorrow morning and next Monday morning", () => {
    // Wednesday, 18 Nov 2026, 14:23:41.
    const now = local(2026, 11, 18, "14:23");
    now.setSeconds(41);
    const options = sendLaterOptions(now);

    expect(options.map(({ id, label }) => [id, label])).toEqual([
      ["in-1-hour", "In 1 hour"],
      ["tomorrow", "Tomorrow"],
      ["monday", "Monday"],
    ]);
    expect(options.map((option) => option.at)).toEqual([
      local(2026, 11, 18, "15:23"),
      local(2026, 11, 19, "09:00"),
      local(2026, 11, 23, "09:00"),
    ]);
    expect(options.every((option) => option.detail.length > 0)).toBe(true);
  });

  it("folds Monday into Tomorrow on Sundays and says Next Monday on Mondays", () => {
    const sunday = sendLaterOptions(local(2026, 11, 22, "20:00"));
    expect(sunday.map((option) => option.id)).toEqual([
      "in-1-hour",
      "tomorrow",
    ]);
    expect(sunday[1]?.at).toEqual(local(2026, 11, 23, "09:00"));

    const monday = sendLaterOptions(local(2026, 11, 23, "08:00"));
    expect(monday[2]).toMatchObject({
      label: "Next Monday",
      at: local(2026, 11, 30, "09:00"),
    });
  });
});

describe("custom send times", () => {
  const now = local(2026, 11, 18, "14:50");

  it("accepts only future times within a year", () => {
    expect(sendLaterError(local(2026, 11, 18, "15:00"), now)).toBeNull();
    expect(sendLaterError(local(2026, 11, 18, "14:50"), now)).toBe(
      "Choose a time in the future.",
    );
    expect(sendLaterError(local(2027, 12, 1), now)).toBe(
      "Choose a time within a year.",
    );
    expect(sendLaterError(null, now)).toBe("Choose a date and time.");
  });
});

describe("sendLaterTaskInput", () => {
  it("turns a new chat into a one-time scheduled task at the local time", () => {
    const task = sendLaterTaskInput({
      workspaceId: "ws-1",
      prompt:
        "\n  Review the open pull requests and summarize them for the team  \nDetails",
      at: local(2026, 11, 19, "09:30"),
      mode: "plan",
      harnessId: "claude",
      model: "m-1",
      reasoningEffort: "high",
      skillIds: ["s-1"],
      timeZone: "Europe/Berlin",
    });

    expect(task).toEqual({
      name: "Review the open pull requests and summarize them for the te…",
      workspace_id: "ws-1",
      prompt:
        "\n  Review the open pull requests and summarize them for the team  \nDetails",
      mode: "plan",
      harness_id: "claude",
      model: "m-1",
      reasoning_effort: "high",
      skill_ids: ["s-1"],
      recurrence: "once",
      weekdays: [],
      run_date: "2026-11-19",
      local_time: "09:30",
      timezone_name: "Europe/Berlin",
      enabled: true,
    });
    expect(task.name.length).toBe(60);
  });
});
