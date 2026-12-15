import { describe, expect, it } from "vitest";
import { isWorkspaceReadyForChat } from "@opencuria/chat-core/workspaceReadiness";
import { resolveWorkspaceLinkPath } from "@opencuria/chat-core/workspaceFileRefs";

describe("workspace readiness", () => {
  it("treats only running, online and idle workspaces as ready for chat", () => {
    expect(
      isWorkspaceReadyForChat({
        status: "running",
        runner_online: true,
      }),
    ).toBe(true);
    expect(
      isWorkspaceReadyForChat({
        status: "stopped",
        runner_online: true,
      }),
    ).toBe(false);
    expect(
      isWorkspaceReadyForChat({
        status: "running",
        runner_online: true,
        active_operation: "capturing_image",
      }),
    ).toBe(false);
    expect(
      isWorkspaceReadyForChat({
        status: "running",
        runner_online: true,
        intervention_required: true,
      }),
    ).toBe(false);
    expect(
      isWorkspaceReadyForChat({ status: "running", runner_online: true }, true),
    ).toBe(false);
  });

  it.each([
    ["previews", false],
    ["use", true],
    ["manage", true],
    ["owner", true],
  ] as const)(
    "a workspace shared for %s takes prompts: %s",
    (access, ready) => {
      expect(
        isWorkspaceReadyForChat({
          status: "running",
          runner_online: true,
          access,
        }),
      ).toBe(ready);
    },
  );
});

describe("workspace paths", () => {
  it("supports workspace link parsing on Hermes without Unicode property escapes", () => {
    expect(resolveWorkspaceLinkPath("docs/plan.pdf")).toBe(
      "/workspace/docs/plan.pdf",
    );
    expect(resolveWorkspaceLinkPath("docs/bad%00name.pdf")).toBeNull();
    expect(resolveWorkspaceLinkPath("docs/bad%7fname.pdf")).toBeNull();
    expect(resolveWorkspaceLinkPath("docs/bad%0aname.pdf")).toBeNull();
    expect(resolveWorkspaceLinkPath("docs%5cplan.pdf")).toBeNull();
  });
});
