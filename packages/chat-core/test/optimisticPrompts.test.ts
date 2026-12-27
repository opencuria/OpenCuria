import { describe, expect, it } from "vitest";

import type { HarnessMessage } from "../src/harness";
import {
  isOptimisticPrompt,
  mergeBusyFetchedMessages,
  reconcileOptimisticPrompts,
} from "../src/harnessSnapshots";
import {
  createOptimisticPrompt,
  isStoredPrompt,
  messageRenderKey,
  withEditedPrompt,
  withoutOptimisticPrompt,
} from "../src/optimisticPrompts";
import { itemAt } from "../src/lists";

function user(id: string, content: string, position?: number): HarnessMessage {
  return {
    id,
    session_id: "s",
    role: "user",
    content,
    parts: [],
    ...(position === undefined ? {} : { position }),
  };
}

function answer(id: string, position?: number): HarnessMessage {
  return {
    id,
    session_id: "s",
    role: "assistant",
    content: "done",
    parts: [],
    completed_at: "2026-11-17T10:00:00.000Z",
    ...(position === undefined ? {} : { position }),
  };
}

const history = [user("u1", "first", 0), answer("a1", 1)];

describe("optimistic prompts", () => {
  it("creates a local row that keeps its own render key", () => {
    const prompt = createOptimisticPrompt({
      sessionId: "s",
      content: "  ship it \n",
      skillIds: ["skill"],
      harnessId: "codex",
      now: new Date("2026-11-17T10:00:00.000Z"),
    });
    expect(prompt).toMatchObject({
      session_id: "s",
      role: "user",
      content: "ship it",
      skill_ids: ["skill"],
      harness_id: "codex",
      parts: [],
      created_at: "2026-11-17T10:00:00.000Z",
    });
    expect(prompt.id).toMatch(/^local-user-/);
    expect(isOptimisticPrompt(prompt)).toBe(true);
    expect(messageRenderKey(prompt)).toBe(prompt.id);
    expect(messageRenderKey(user("u1", "x"))).toBe("u1");
    expect(
      createOptimisticPrompt({ sessionId: "s", content: "x" }).id,
    ).not.toBe(prompt.id);
  });

  it("hands the render key to the server's copy of the prompt", () => {
    const prompt = createOptimisticPrompt({ sessionId: "s", content: "next" });
    const next = reconcileOptimisticPrompts(
      [...history, prompt],
      [...history, user("u2", "next", 2), answer("a2", 3)],
    );
    expect(next.map((message) => message.id)).toEqual(["u1", "a1", "u2", "a2"]);
    expect(next.map(messageRenderKey)).toEqual(["u1", "a1", prompt.id, "a2"]);

    // Later snapshots keep the key by id.
    const later = reconcileOptimisticPrompts(next, [
      ...history,
      user("u2", "next", 2),
      answer("a2", 3),
    ]);
    expect(messageRenderKey(itemAt(later, 2))).toBe(prompt.id);
  });

  it("keeps prompts through a busy merge until their echo arrives", () => {
    const prompt = createOptimisticPrompt({ sessionId: "s", content: "next" });
    const shell = { ...answer("a2"), completed_at: null, content: "" };
    const stale = mergeBusyFetchedMessages(
      [...history, prompt, shell],
      [...history],
    );
    expect(stale.map((message) => message.id)).toEqual([
      "u1",
      "a1",
      prompt.id,
      "a2",
    ]);

    const echoed = mergeBusyFetchedMessages(
      [...history, prompt, shell],
      [...history, user("u2", "next", 2), { ...shell, position: 3 }],
    );
    expect(echoed.map((message) => message.id)).toEqual([
      "u1",
      "a1",
      "u2",
      "a2",
    ]);
    expect(messageRenderKey(itemAt(echoed, 2))).toBe(prompt.id);
  });

  it("drops only a prompt the server did not store", () => {
    const prompt = createOptimisticPrompt({ sessionId: "s", content: "next" });
    const messages = [...history, prompt];
    expect(withoutOptimisticPrompt(messages, prompt.id)).toEqual(history);
    expect(withoutOptimisticPrompt(history, "u1")).toBe(history);
  });

  it("knows a sent prompt by the server's copy of it", () => {
    const prompt = createOptimisticPrompt({ sessionId: "s", content: "ship" });
    expect(isStoredPrompt([...history, prompt], prompt.id)).toBe(false);
    const stored = reconcileOptimisticPrompts(
      [...history, prompt],
      [...history, user("u2", "ship", 2)],
    );
    expect(isStoredPrompt(stored, prompt.id)).toBe(true);
    expect(isStoredPrompt(history, prompt.id)).toBe(false);
  });

  it("puts an edited prompt into the bubble of the prompt it replaces", () => {
    const sent = createOptimisticPrompt({ sessionId: "s", content: "second" });
    const stored = { ...user("u2", "second", 2), client_key: sent.id };
    const messages = [answer("a2", 3), ...history, stored];

    const edited = withEditedPrompt(messages, "u2", {
      content: "second, fixed ",
      skillIds: ["skill"],
    });
    if (!edited) throw new Error("expected the prompt to be editable");

    expect(edited.messages.slice(0, 2)).toEqual(history);
    expect(edited.prompt).toMatchObject({
      role: "user",
      content: "second, fixed",
      skill_ids: ["skill"],
    });
    expect(isOptimisticPrompt(edited.prompt)).toBe(true);
    expect(messageRenderKey(edited.prompt)).toBe(sent.id);
    expect(edited.messages[2]).toBe(edited.prompt);
    expect(edited.replaced.map((row) => row.id)).toEqual(["u2", "a2"]);
  });
});
