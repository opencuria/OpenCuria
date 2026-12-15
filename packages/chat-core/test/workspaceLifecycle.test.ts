import { describe, expect, it } from "vitest";
import { getWorkspaceActionAvailability } from "../src/workspaceLifecycle";

const workspace = {
  status: "running",
  runner_online: true,
  active_operation: null,
  intervention_required: false,
  has_active_session: false,
};

describe("workspace lifecycle", () => {
  it("only offers actions the workspace can take", () => {
    expect(getWorkspaceActionAvailability(workspace)).toMatchObject({
      start: false,
      stop: true,
      edit: true,
      reset: false,
      remove: true,
    });
    expect(
      getWorkspaceActionAvailability({
        ...workspace,
        status: "stopped",
        runner_online: false,
      }),
    ).toMatchObject({ start: false, edit: false, remove: true });
    expect(
      getWorkspaceActionAvailability({
        ...workspace,
        active_operation: "starting",
      }),
    ).toMatchObject({ stop: false, edit: false, remove: false });
  });

  it.each([
    ["previews", false, false],
    ["use", false, false],
    ["manage", true, false],
    ["owner", true, true],
  ] as const)(
    "a member with %s access manages: %s, captures: %s",
    (access, manages, captures) => {
      const actions = getWorkspaceActionAvailability({
        ...workspace,
        access,
        base_image: { id: "image" },
      });
      expect(actions).toMatchObject({
        stop: manages,
        edit: manages,
        reset: manages,
        remove: manages,
        capture: captures,
      });
      expect(
        getWorkspaceActionAvailability({
          ...workspace,
          access,
          status: "stopped",
        }).start,
      ).toBe(manages);
    },
  );
});
