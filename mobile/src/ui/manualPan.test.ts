import { describe, expect, it, vi } from "vitest";
import { applyPanDecision, touchTravel } from "./manualPan";

describe("manualPan", () => {
  it("measures the travel and hold time since the touch began", () => {
    expect(
      touchTravel(
        { absoluteX: 30, absoluteY: 5 },
        { x: 10, y: 25, time: 1_000 },
        1_250,
      ),
    ).toEqual({ dx: 20, dy: -20, heldMs: 250 });
  });

  it("fails, activates or keeps waiting as decided", () => {
    const manager = { fail: vi.fn(), activate: vi.fn() };
    applyPanDecision(manager, null);
    expect(manager.fail).not.toHaveBeenCalled();
    expect(manager.activate).not.toHaveBeenCalled();
    applyPanDecision(manager, "activate");
    expect(manager.activate).toHaveBeenCalledTimes(1);
    applyPanDecision(manager, "fail");
    expect(manager.fail).toHaveBeenCalledTimes(1);
    expect(manager.activate).toHaveBeenCalledTimes(1);
  });
});
