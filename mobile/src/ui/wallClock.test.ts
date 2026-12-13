import { describe, expect, it } from "vitest";
import {
  formatWallClock,
  toggleWeekday,
  uses24HourClock,
  wallClockDate,
  wallClockValue,
  WEEKDAY_TOGGLES,
} from "./wallClock";

describe("toggleWeekday", () => {
  it("adds a day in week order and removes a selected one", () => {
    expect(toggleWeekday([4, 0], 2)).toEqual([0, 2, 4]);
    expect(toggleWeekday([0, 2, 4], 2)).toEqual([0, 4]);
    expect(toggleWeekday([], 6)).toEqual([6]);
  });

  it("names every day of the week once, Monday first", () => {
    expect(WEEKDAY_TOGGLES.map((day) => day.value)).toEqual([
      0, 1, 2, 3, 4, 5, 6,
    ]);
    expect(WEEKDAY_TOGGLES[0].name).toBe("Monday");
    expect(WEEKDAY_TOGGLES[6].name).toBe("Sunday");
  });
});

describe("wallClockDate and wallClockValue", () => {
  it("map a date to local noon and back", () => {
    const date = wallClockDate("date", "2026-03-29");
    expect([date.getFullYear(), date.getMonth(), date.getDate()]).toEqual([
      2026, 2, 29,
    ]);
    expect(date.getHours()).toBe(12);
    expect(wallClockValue("date", date)).toBe("2026-03-29");
  });

  it("map a time of day and back with zero padding", () => {
    const date = wallClockDate("time", "07:05");
    expect([date.getHours(), date.getMinutes()]).toEqual([7, 5]);
    expect(wallClockValue("time", date)).toBe("07:05");
    expect(wallClockValue("time", new Date(2000, 0, 1, 23, 59))).toBe("23:59");
  });

  it("fall back for unreadable values: today for a date, midnight for a time", () => {
    const today = new Date();
    const date = wallClockDate("date", "soon");
    expect(wallClockValue("date", date)).toBe(wallClockValue("date", today));
    expect(wallClockValue("date", wallClockDate("date", "2026-00-10"))).toBe(
      wallClockValue("date", today),
    );
    expect(wallClockValue("time", wallClockDate("time", "late"))).toBe("00:00");
    expect(wallClockValue("time", wallClockDate("time", "9"))).toBe("00:00");
  });
});

describe("formatWallClock", () => {
  it("shows a date with month, day and year and a time with minutes", () => {
    const date = formatWallClock("date", "2026-11-04");
    expect(date).toContain("2026");
    expect(date).toMatch(/Nov/);
    expect(formatWallClock("time", "09:05")).toMatch(/9:05/);
  });

  it("reads the device clock style", () => {
    const time = formatWallClock("time", "13:00");
    expect(uses24HourClock()).toBe(time.includes("13"));
  });
});
