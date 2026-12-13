import { describe, expect, it } from "vitest";
import {
  sheetGeometry,
  sheetHiddenBottom,
  sheetReleaseTarget,
} from "./sheetMotion";

// An iPhone with a 59 pt top inset: full 785 pt, half 511 pt.
const geometry = sheetGeometry(852, 59);
const restHalf = geometry.full - geometry.half;

describe("sheetHiddenBottom", () => {
  it("keeps the composer on the screen's edge between half and full height", () => {
    expect(geometry).toEqual({ full: 785, half: 511 });
    expect(sheetHiddenBottom(0, geometry)).toBe(0);
    expect(sheetHiddenBottom(restHalf, geometry)).toBe(restHalf);
    // Halfway up, the content reaches exactly as far below the screen as
    // the sheet still has to rise, so the composer does not move.
    expect(sheetHiddenBottom(137, geometry)).toBe(137);
  });

  it("lets the composer leave with the sheet below half height", () => {
    expect(sheetHiddenBottom(restHalf + 120, geometry)).toBe(restHalf);
    expect(sheetHiddenBottom(geometry.full + 24, geometry)).toBe(restHalf);
  });
});

describe("sheetReleaseTarget", () => {
  it("moves one detent after a short drag or a flick", () => {
    expect(sheetReleaseTarget(restHalf, restHalf - 80, 0, geometry)).toBe(
      "full",
    );
    expect(sheetReleaseTarget(restHalf, restHalf - 20, -900, geometry)).toBe(
      "full",
    );
    expect(sheetReleaseTarget(0, 80, 0, geometry)).toBe("half");
    expect(sheetReleaseTarget(0, 20, 900, geometry)).toBe("half");
  });

  it("leaves from half height, or from full height pulled below half", () => {
    expect(sheetReleaseTarget(restHalf, restHalf + 40, 1500, geometry)).toBe(
      "dismiss",
    );
    expect(sheetReleaseTarget(restHalf, restHalf + 140, 0, geometry)).toBe(
      "dismiss",
    );
    // A flick from full height stops at half height.
    expect(sheetReleaseTarget(0, 60, 1800, geometry)).toBe("half");
    expect(sheetReleaseTarget(0, restHalf + 20, 1800, geometry)).toBe(
      "dismiss",
    );
  });
});
