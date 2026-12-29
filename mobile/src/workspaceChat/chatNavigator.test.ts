import { describe, expect, it } from "vitest";
import { ChatNavigator } from "./chatNavigator";

describe("ChatNavigator", () => {
  it("gives every navigation a new revision and completes only the latest", () => {
    const navigator = new ChatNavigator();
    const first = navigator.show({ workspaceId: "w1", newChat: true });
    const second = navigator.request({ workspaceId: "w2", sessionId: "s1" });

    expect(navigator.getSnapshot()).toMatchObject({
      workspaceId: "w2",
      navigation: second,
    });
    expect(second.revision).toBeGreaterThan(first.revision);
    expect(navigator.complete(first)).toBe(false);
    expect(navigator.getSnapshot().completedRevision).toBe(0);
    expect(navigator.complete(second)).toBe(true);
    expect(navigator.getSnapshot().completedRevision).toBe(second.revision);
  });

  it("counts the user's navigations and retirement, not the lists' choices", () => {
    const navigator = new ChatNavigator();
    const start = navigator.generation;
    navigator.show({ workspaceId: "w1" });
    expect(navigator.generation).toBe(start);
    navigator.request({ workspaceId: "w2" });
    expect(navigator.generation).toBe(start + 1);
    navigator.retire();
    expect(navigator.generation).toBe(start + 2);
  });

  it("retries a navigation only while it has not completed", () => {
    const navigator = new ChatNavigator();
    const request = navigator.request({ workspaceId: "w1", sessionId: "s1" });
    navigator.retry();
    const retried = navigator.getSnapshot().navigation;
    expect(retried).toMatchObject({ workspaceId: "w1", sessionId: "s1" });
    expect(retried?.revision).toBeGreaterThan(request.revision);
    expect(navigator.isLatest(request.revision)).toBe(false);

    if (retried) navigator.complete(retried);
    navigator.retry();
    expect(navigator.getSnapshot().navigation).toBe(retried);
  });

  it("leads to where the chat on screen went without a navigation", () => {
    const navigator = new ChatNavigator();
    navigator.follow(null, "s0");
    const opened = navigator.request({ workspaceId: "w1", newChat: true });
    expect(navigator.destination(opened)).toBe(opened);
    const goes = (from: string | null, to: string | null) => {
      navigator.follow(from, to);
      return navigator.destination(opened);
    };

    // A chat is created, copied and deleted; each step goes on from the last.
    const { revision } = opened;
    const chat = { workspaceId: "w1", revision };
    expect(goes(null, "s1")).toEqual({ ...chat, sessionId: "s1" });
    expect(goes("s1", "copy")).toEqual({ ...chat, sessionId: "copy" });
    expect(goes("s1", "late")).toEqual({ ...chat, sessionId: "copy" });
    expect(goes("copy", null)).toEqual({ ...chat, newChat: true });
    expect(navigator.getSnapshot().navigation).toBe(opened);

    const next = navigator.request({ workspaceId: "w1", sessionId: "s2" });
    expect(navigator.destination(next)).toBe(next);
  });

  it("clears the workspace and makes older navigations stale", () => {
    const navigator = new ChatNavigator();
    const request = navigator.show({ workspaceId: "w1" });
    navigator.clear();
    expect(navigator.getSnapshot()).toMatchObject({
      workspaceId: null,
      navigation: null,
    });
    expect(navigator.complete(request)).toBe(false);
    expect(navigator.latestRevision).toBe(request.revision + 1);
  });
});
