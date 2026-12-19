import { describe, expect, it } from "vitest";

import { desktopControlRequest } from "@opencuria/chat-core/desktopControl";
import type { HarnessPart } from "@opencuria/chat-core/harness";
import { buildActivityMessageBlocks } from "@opencuria/chat-core/harnessActivity";
import { buildMessageBlocks } from "@opencuria/chat-core/harnessBlocks";

/** A desktop tool part asking the user to take over (or another tool). */
function desktopPart(
  state: HarnessPart["state"],
  display: HarnessPart["display"] = {
    tool: "mcp_computer-use_cua_repl_desktop",
    desktop_control: { reason: "Solve the captcha" },
  },
): HarnessPart {
  return {
    id: `desktop-${state}`,
    session_id: "s1",
    type: "tool",
    tool: "mcp_computer-use_cua_repl_desktop",
    state,
    title: "Desktop: waiting for you to take over",
    output: "",
    display,
  };
}

function workPart(id: string): HarnessPart {
  return {
    id,
    session_id: "s1",
    type: "tool",
    tool: "read",
    state: "completed",
    title: "read",
    output: "",
  };
}

describe("desktopControlRequest", () => {
  it.for([
    ["running", true],
    ["pending", true],
    ["completed", false],
    ["error", false],
  ] as const)("reads a %s request (waiting %s)", ([state, waiting]) => {
    expect(desktopControlRequest(desktopPart(state))).toEqual({
      reason: "Solve the captcha",
      waiting,
    });
  });

  it("ignores other tool parts and malformed projections", () => {
    expect(desktopControlRequest(workPart("read"))).toBeNull();
    expect(
      desktopControlRequest(desktopPart("running", { tool: "x" })),
    ).toBeNull();
    expect(
      desktopControlRequest(
        desktopPart(
          "running",
          JSON.parse(
            '{"tool": "x", "desktop_control": ["no"]}',
          ) as HarnessPart["display"],
        ),
      ),
    ).toBeNull();
    expect(
      desktopControlRequest(
        desktopPart("running", { tool: "x", desktop_control: { reason: 3 } }),
      ),
    ).toEqual({ reason: "", waiting: true });
  });

  it("renders a request as its own card, splitting the work around it", () => {
    const parts = [workPart("a"), desktopPart("running"), workPart("b")];
    expect(buildMessageBlocks(parts).map((block) => block.kind)).toEqual([
      "single",
      "card",
      "single",
    ]);
    expect(
      buildActivityMessageBlocks(parts).map((block) => block.kind),
    ).toEqual(["activity", "desktop_control", "activity"]);
  });
});
