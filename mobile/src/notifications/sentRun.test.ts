import { describe, expect, it } from "vitest";
import type {
  AgentActivityRow,
  AgentActivitySnapshot,
} from "@opencuria/client/types/account";
import { withSentRun, type SentRun } from "./sentRun";

const now = new Date("2026-12-07T12:00:00Z");

function row(sessionId: string, phase: AgentActivityRow["phase"]) {
  return {
    sessionId,
    workspaceId: "w1",
    title: `Chat ${sessionId}`,
    workspaceName: "Workspace",
    phase,
    startedAt: "2026-12-07T11:00:00Z",
    finishedAt: phase === "completed" ? "2026-12-07T11:30:00Z" : null,
    stepsDone: 2,
    stepsTotal: 5,
  };
}

function state(
  activities: AgentActivityRow[],
  counts: { active: number; finished: number },
): AgentActivitySnapshot {
  return {
    deviceId: "d1",
    organizationId: "o1",
    activeCount: counts.active,
    finishedCount: counts.finished,
    activities,
    updatedAt: "2026-12-07T11:59:00Z",
    staleAt: null,
    dismissedAt: null,
  };
}

const run: SentRun = {
  sessionId: "sent",
  workspaceId: "w2",
  title: "Fix the build",
  workspaceName: "Backend",
};

describe("withSentRun", () => {
  it("shows the run as started now, with the server's own time", () => {
    const shown = withSentRun(state([], { active: 0, finished: 0 }), run, now);
    expect(shown).toMatchObject({ activeCount: 1, finishedCount: 0 });
    expect(shown.activities).toEqual([
      {
        sessionId: "sent",
        workspaceId: "w2",
        title: "Fix the build",
        workspaceName: "Backend",
        phase: "running",
        startedAt: "2026-12-07T12:00:00.000Z",
        finishedAt: null,
        stepsDone: null,
        stepsTotal: null,
      },
    ]);
    // Any later state of the server replaces it, or it turns stale.
    expect(shown.updatedAt).toBe("2026-12-07T11:59:00Z");
    expect(shown.staleAt).toBe("2026-12-07T12:05:00.000Z");
  });

  it("lists it after runs that need the user, and keeps three rows", () => {
    const before = state(
      [row("a", "waiting_for_input"), row("b", "running"), row("c", "running")],
      { active: 4, finished: 1 },
    );
    const shown = withSentRun(before, run, now);
    expect(shown.activities.map((item) => item.sessionId)).toEqual([
      "a",
      "sent",
      "b",
    ]);
    expect(shown).toMatchObject({ activeCount: 5, finishedCount: 1 });
  });

  it("starts a finished chat's row over", () => {
    const before = state([row("b", "running"), row("sent", "completed")], {
      active: 1,
      finished: 1,
    });
    const shown = withSentRun(before, run, now);
    expect(shown.activities.map((item) => item.phase)).toEqual([
      "running",
      "running",
    ]);
    expect(shown.activities[0]).toMatchObject({
      sessionId: "sent",
      finishedAt: null,
      stepsDone: null,
    });
    expect(shown).toMatchObject({ activeCount: 2, finishedCount: 0 });
  });

  it("does not count a run twice that is already going", () => {
    const before = state([row("sent", "running")], { active: 1, finished: 0 });
    expect(withSentRun(before, run, now)).toMatchObject({
      activeCount: 1,
      activities: [{ sessionId: "sent" }],
    });
  });

  it("names a new chat after the first line of its prompt", () => {
    const empty = state([], { active: 0, finished: 0 });
    const title = (prompt: string) =>
      withSentRun(empty, { ...run, sessionId: null, title: prompt }, now)
        .activities[0];
    expect(title("  Write tests\nfor the parser")).toMatchObject({
      sessionId: "",
      title: "Write tests",
    });
    expect(title("x".repeat(200))?.title).toHaveLength(60);
    expect(title(" \n")?.title).toBe("New chat");
  });
});
