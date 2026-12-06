import { describe, expect, it } from "vitest";
import { isValidTimeZone, validateSchedule } from "../src/scheduledTasks";
import { cronWeekdayField } from "../src/scheduleDrafts";
import { nextCronOccurrences } from "../src/scheduleCron";

const base = {
  name: "Daily review",
  workspace_id: "ws-1",
  prompt: "Check the project",
  recurrence: "daily" as const,
  weekdays: [],
  timezone_name: "Europe/Berlin",
};

describe("scheduled-task schedule helpers", () => {
  it("validates daily and selected weekday schedules", () => {
    expect(validateSchedule(base)).toEqual({ valid: true, errors: {} });
    expect(
      validateSchedule({ ...base, recurrence: "weekly", weekdays: [0, 2, 4] }),
    ).toEqual({
      valid: true,
      errors: {},
    });
    expect(
      validateSchedule({ ...base, recurrence: "weekly", weekdays: [] }).errors
        .weekdays,
    ).toBe("Choose at least one day.");
  });

  it("rejects missing content and invalid IANA timezones", () => {
    const result = validateSchedule({
      ...base,
      name: " ",
      prompt: "",
      timezone_name: "Mars/Olympus",
    });
    expect(result.valid).toBe(false);
    expect(result.errors.name).toBeDefined();
    expect(result.errors.prompt).toBeDefined();
    expect(result.errors.timezone_name).toBeDefined();
    expect(isValidTimeZone("America/Los_Angeles")).toBe(true);
    expect(isValidTimeZone("Not/AZone")).toBe(false);
  });

  it("skips nonexistent spring-forward wall times", () => {
    const now = new Date("2025-03-29T12:00:00.000Z");
    expect(
      nextCronOccurrences("30 2 * * *", "Europe/Berlin", now)[0]?.toISOString(),
    ).toBe("2025-03-31T00:30:00.000Z");
    expect(
      nextCronOccurrences(
        `30 2 * * ${cronWeekdayField([6])}`,
        "Europe/Berlin",
        now,
      )[0]?.toISOString(),
    ).toBe("2025-04-06T00:30:00.000Z");
  });

  it("selects the earlier fall-back instant and never duplicates a passed fold", () => {
    const beforeFold = new Date("2025-10-25T12:00:00.000Z");
    expect(
      nextCronOccurrences(
        "30 2 * * *",
        "Europe/Berlin",
        beforeFold,
      )[0]?.toISOString(),
    ).toBe("2025-10-26T00:30:00.000Z");
    const betweenFolds = new Date("2025-10-26T01:00:00.000Z");
    expect(
      nextCronOccurrences(
        "30 2 * * *",
        "Europe/Berlin",
        betweenFolds,
      )[0]?.toISOString(),
    ).toBe("2025-10-27T01:30:00.000Z");
  });
});
