import { describe, expect, it } from "vitest";
import { sharedWorkspaceLabel } from "../src/imageVersions";

describe("image versions", () => {
  it("labels other users' workspaces by owner only", () => {
    expect(sharedWorkspaceLabel({ name: "api", owner_label: "Ada" })).toBe(
      "api",
    );
    expect(sharedWorkspaceLabel({ name: "", owner_label: "Ada" })).toBe(
      "Workspace · Ada",
    );
    expect(sharedWorkspaceLabel({ name: "" })).toBe("Workspace");
  });
});
