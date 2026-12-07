import { actionFill, statusColor, switchOnColor } from "./statusColors";
import { getTheme } from "./theme";

const light = getTheme("light");
const dark = getTheme("dark");

describe("statusColor", () => {
  it("gives each tone one system color per appearance", () => {
    expect(statusColor("positive", light)).toBe("#34C759");
    expect(statusColor("positive", dark)).toBe("#30D158");
    expect(statusColor("attention", dark)).toBe("#FF9F0A");
    expect(statusColor("critical", light)).toBe("#FF3B30");
    expect(statusColor("neutral", dark)).toBe(statusColor("neutral", light));
  });
});

describe("actionFill", () => {
  it("reuses the status hues for success, warning and danger", () => {
    expect(actionFill("success", dark)).toBe(statusColor("positive", dark));
    expect(actionFill("warning", light)).toBe(statusColor("attention", light));
    expect(actionFill("danger", dark)).toBe(statusColor("critical", dark));
  });

  it("keeps the accent and muted fills dark enough for a white label", () => {
    expect(actionFill("accent", light)).toBe("#1C1C1E");
    expect(actionFill("accent", dark)).toBe("#48484A");
    expect(actionFill("muted", light)).toBe("#8E8E93");
    expect(actionFill("muted", dark)).toBe("#636366");
  });
});

describe("switchOnColor", () => {
  it("is the system green of the appearance", () => {
    expect(switchOnColor(light)).toBe("#34C759");
    expect(switchOnColor(dark)).toBe("#30D158");
  });
});
