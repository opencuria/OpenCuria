import { getTheme } from "../../ui/theme";
import {
  branchActiveForeground,
  branchColor,
  diffColors,
  dirName,
  fileName,
  statusColor,
} from "./gitStyle";

const light = getTheme("light");
const dark = getTheme("dark");

describe("gitStyle", () => {
  it("cycles the eight lane colours per scheme", () => {
    expect(branchColor(light, 0)).toBe("#534ab7");
    expect(branchColor(light, 8)).toBe("#534ab7");
    expect(branchColor(dark, 1)).toBe("#fbbf24");
    expect(branchColor(dark, 15)).toBe("#c084fc");
    expect(branchActiveForeground(light)).toBe("#ffffff");
    expect(branchActiveForeground(dark)).toBe("#18181b");
  });

  it("colours status letters like the webapp", () => {
    expect(statusColor(light, "A")).toBe("#15803d");
    expect(statusColor(dark, "A")).toBe("#4ade80");
    expect(statusColor(light, "D")).toBe("#dc2626");
    expect(statusColor(dark, "M")).toBe("#fbbf24");
    expect(statusColor(light, "R")).toBe("#a855f7");
    expect(statusColor(dark, "C")).toBe("#a855f7");
    expect(statusColor(light, "U")).toBe(light.mutedText);
  });

  it("tints added and deleted diff rows per scheme", () => {
    expect(diffColors(light)).toMatchObject({
      addMarker: "#15803d",
      delMarker: "#dc2626",
    });
    expect(diffColors(dark).addBackground).toBe("rgba(74, 222, 128, 0.14)");
  });

  it("splits a path into its folder and name", () => {
    expect(fileName("src/app/main.ts")).toBe("main.ts");
    expect(dirName("src/app/main.ts")).toBe("src/app");
    expect(fileName("README.md")).toBe("README.md");
    expect(dirName("README.md")).toBe("");
  });
});
