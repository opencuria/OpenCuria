import { describe, expect, it } from "vitest";
import {
  WORKSPACE_SHARING_OPTIONS,
  isOwnWorkspace,
  sharedByLabel,
  sharingReachesCredentials,
  workspaceAllows,
  type WorkspaceAccess,
} from "../src/workspaceAccess";

const LEVELS: WorkspaceAccess[] = ["previews", "use", "manage", "owner"];

describe("workspace access", () => {
  it.each(LEVELS)(
    "a %s access includes exactly the levels up to it",
    (access) => {
      const granted = LEVELS.slice(0, LEVELS.indexOf(access) + 1);
      for (const required of LEVELS)
        expect(workspaceAllows({ access }, required)).toBe(
          granted.includes(required),
        );
    },
  );

  it("treats records without an access as the user's own", () => {
    expect(workspaceAllows({}, "owner")).toBe(true);
    expect(isOwnWorkspace({})).toBe(true);
    expect(isOwnWorkspace({ access: "owner" })).toBe(true);
    expect(isOwnWorkspace({ access: "manage" })).toBe(false);
  });

  it("names who shared a workspace, and nobody for own ones", () => {
    expect(sharedByLabel({ access: "owner", owner_label: "Ada" })).toBeNull();
    expect(sharedByLabel({ access: "use", owner_label: " Ada " })).toBe(
      "Shared by Ada",
    );
    expect(sharedByLabel({ access: "previews", owner_label: "" })).toBe(
      "Shared with you",
    );
  });

  it("offers the sharing levels in order with their labels", () => {
    expect(WORKSPACE_SHARING_OPTIONS.map((option) => option.value)).toEqual([
      "private",
      "previews",
      "use",
      "manage",
    ]);
    expect(WORKSPACE_SHARING_OPTIONS.map((option) => option.label)).toEqual([
      "Private",
      "Previews",
      "Chats and tools",
      "Full access",
    ]);
  });

  it.each([
    ["private", false],
    ["previews", false],
    ["use", true],
    ["manage", true],
  ] as const)(
    "sharing at %s reaches the credentials: %s",
    (sharing, reaches) => {
      expect(sharingReachesCredentials(sharing)).toBe(reaches);
    },
  );
});
