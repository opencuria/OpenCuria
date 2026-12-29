import { describe, expect, it } from "vitest";
import type { HarnessPermissionRequest } from "@opencuria/chat-core/harness";
import { syncTimelineGates, type GateScope } from "./timelineGates";

function gate(
  id: string,
  sessionId: string,
  patch: Partial<HarnessPermissionRequest> = {},
): HarnessPermissionRequest {
  return {
    request_id: id,
    session_id: sessionId,
    workspace_id: "workspace-a",
    tool: "shell",
    pattern: "ls",
    title: id,
    status: "pending",
    ...patch,
  };
}

/**
 * What stays of `known` and `late` gates after a response with `incoming`; the
 * gate `settled` was answered while the request was on its way, or `dropped` by
 * another response.
 */
function synced(
  known: HarnessPermissionRequest[],
  late: HarnessPermissionRequest[],
  incoming: HarnessPermissionRequest[],
  { settled = "", dropped = "" } = {},
): HarnessPermissionRequest[] {
  const gates = new Map(
    [...known, ...late].map((entry) => [entry.request_id, entry]),
  );
  gates.delete(settled);
  gates.delete(dropped);
  const scope: GateScope = {
    sessions: new Set(["root", "child"]),
    knownGates: new Set(known.map((entry) => entry.request_id)),
    settledGates: new Set([settled]),
    agentOf: (sessionId) => (sessionId === "child" ? "explore" : undefined),
  };
  syncTimelineGates(gates, incoming, scope);
  return [...gates.values()];
}

describe("syncTimelineGates", () => {
  it.each([
    {
      name: "drops a known gate the response no longer lists",
      known: [gate("answered", "child")],
      late: [],
      left: [],
    },
    {
      name: "keeps a gate that arrived while the request was on its way",
      known: [],
      late: [gate("new", "child")],
      left: ["new"],
    },
    {
      name: "keeps the gates of a parent or another chat",
      known: [gate("parent", "above"), gate("other", "elsewhere")],
      late: [],
      left: ["parent", "other"],
    },
  ])("$name", ({ known, late, left }) => {
    expect(synced(known, late, []).map((entry) => entry.request_id)).toEqual(
      left,
    );
  });

  it("takes the gates of the response over, pending again", () => {
    const refreshed = gate("g1", "root", {
      status: "approved",
      title: "Newer",
    });
    expect(synced([gate("g1", "root")], [], [refreshed])).toEqual([
      { ...refreshed, status: "pending", agent_name: undefined },
    ]);
  });

  const both = [gate("over", "child"), gate("open", "root")];
  it.each([
    ["was known", both, [], { settled: "over" }],
    ["came after the request", [], both, { settled: "over" }],
    ["another response did not list", both, [], { dropped: "over" }],
  ])("leaves a gate settled that %s", (_name, known, late, over) => {
    expect(
      synced(known, late, both, over).map((entry) => entry.request_id),
    ).toEqual(["open"]);
  });

  it("ignores listed gates of other chats", () => {
    expect(synced([], [], [gate("g1", "elsewhere")])).toEqual([]);
  });

  it.each([
    ["names the agent of the gate's session", undefined, "explore"],
    ["treats an empty agent name as none", "", "explore"],
    ["keeps the agent a gate names itself", "build", "build"],
  ])("%s", (_name, agent, expected) => {
    const listed = gate(
      "g1",
      "child",
      agent === undefined ? {} : { agent_name: agent },
    );
    expect(synced([], [], [listed])[0]?.agent_name).toBe(expected);
  });
});
