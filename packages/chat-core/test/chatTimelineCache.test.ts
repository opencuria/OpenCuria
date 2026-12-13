import { describe, expect, it, vi } from "vitest";
import { ChatTimelineCache } from "../src/chatTimelineCache";
import type {
  ChatTimelinePorts,
  ChatTimelineSnapshot,
} from "../src/chatTimelineTypes";
import type {
  HarnessMessage,
  HarnessPart,
  HarnessSession,
} from "../src/harness";
import { buildHarnessSession } from "../src/harness.fixtures";
import { present } from "./testUtils";

/** The cache with its protected bookkeeping reachable from the tests. */
class Cache extends ChatTimelineCache<ChatTimelineSnapshot> {
  show(
    sessionId: string,
    message: HarnessMessage,
    previous: HarnessPart[] = [],
  ): HarnessMessage {
    return this.hydrate(
      sessionId,
      message,
      new Map(previous.map((part) => [part.id, part])),
    );
  }

  discard(sessionId: string, messageId: string): void {
    this.discarded.set(sessionId, new Set([messageId]));
  }

  setOlder(sessionId: string, count: number): void {
    this.older.set(sessionId, count);
  }
}

function toolPart(
  id: string,
  overrides: Partial<HarnessPart> = {},
): HarnessPart {
  return {
    id,
    session_id: "s",
    type: "tool",
    tool: "bash",
    state: "completed",
    title: "",
    input: { tool: "bash", command: "ls" },
    output: `output of ${id}`,
    meta: { step: 2, exit: 0 },
    detail_loaded: true,
    ...overrides,
  };
}

function answer(parts: HarnessPart[], id = "m1"): HarnessMessage {
  return { id, session_id: "s", role: "assistant", content: "", parts };
}

/** A cache over in-memory transcripts and sessions; `ports` override limits. */
function setup(ports: Partial<ChatTimelinePorts<ChatTimelineSnapshot>> = {}) {
  const transcripts = new Map<string, HarnessMessage[]>();
  const sessions: HarnessSession[] = [];
  const retained = new Set<string>();
  const forget = vi.fn((id: string) => transcripts.delete(id));
  const cache = new Cache({
    load: () => Promise.reject(new Error("not used")),
    read: (id) => transcripts.get(id),
    write: (id, messages) => transcripts.set(id, messages),
    sessions: () => sessions,
    retainedSessionIds: () => retained,
    forget,
    ...ports,
  });
  /** Store a transcript and count it towards the budget. */
  const keep = (id: string, messages: HarnessMessage[] = [answer([])]) => {
    transcripts.set(id, messages);
    cache.touch(id);
  };
  return { cache, transcripts, sessions, retained, forget, keep };
}

describe("ChatTimelineCache", () => {
  it("counts request generations and keeps per-session row state", () => {
    const { cache } = setup();
    expect(cache.generation("s")).toBe(0);
    cache.invalidate("s");
    cache.invalidate("s");
    expect(cache.generation("s")).toBe(2);
    expect(cache.generation("other")).toBe(0);

    expect(cache.hasOlder("s")).toBe(false);
    cache.setOlder("s", 3);
    expect(cache.hasOlder("s")).toBe(true);
    cache.discard("s", "old-row");
    expect(cache.isDiscarded("s", "old-row")).toBe(true);
    expect(cache.isDiscarded("s", "other")).toBe(false);
    expect(cache.isDiscarded("s")).toBe(false);

    cache.forget("s");
    expect(cache.hasOlder("s")).toBe(false);
    expect(cache.isDiscarded("s", "old-row")).toBe(false);
    expect(cache.generation("s")).toBe(3);
    cache.clear();
    expect(cache.generation("s")).toBe(0);
  });

  it("shows server rows with their ids, stored details and text content", () => {
    const { cache } = setup();
    const light = toolPart("t1", {
      session_id: "",
      output: "",
      input: { tool: "bash" },
      detail_loaded: false,
    });
    cache.rememberDetail("s", toolPart("t1"));
    const text: HarnessPart = {
      id: "x",
      session_id: "",
      type: "text",
      state: "completed",
      title: "",
      output: "Hello",
    };
    const shown = cache.show(
      "s",
      answer([light, text, { ...text, id: "y", output: "!" }]),
    );
    expect(shown.content).toBe("Hello!");
    expect(shown.parts.every((part) => part.session_id === "s")).toBe(true);
    expect(shown.parts.every((part) => part.message_id === "m1")).toBe(true);
    expect(present(shown.parts[0])).toMatchObject({
      output: "output of t1",
      detail_loaded: true,
    });
    // A detail the previous rows already hold wins over the cache.
    const previous = toolPart("t1", { output: "newer" });
    expect(cache.show("s", answer([light]), [previous]).parts[0]?.output).toBe(
      "newer",
    );
    // User rows keep their own content.
    const prompt = { ...answer([text]), role: "user" as const, content: "Hi" };
    expect(cache.show("s", prompt).content).toBe("Hi");
  });

  it("stores only loaded detail parts and hands out copies", () => {
    const { cache } = setup();
    cache.rememberDetail("s", toolPart("light", { detail_loaded: false }));
    cache.rememberDetail("s", {
      ...toolPart("text"),
      type: "text",
    });
    expect(cache.cachedDetail("s", "light")).toBeUndefined();
    expect(cache.cachedDetail("s", "text")).toBeUndefined();

    cache.rememberDetail("other", toolPart("t1"));
    const copy = present(cache.cachedDetail("other", "t1"));
    expect(copy.session_id).toBe("other");
    copy.output = "changed";
    expect(cache.cachedDetail("other", "t1")?.output).toBe("output of t1");
    expect(cache.cachedDetail("s", "t1")).toBeUndefined();
  });

  it("evicts the least recently used unpinned detail and lightens its row", () => {
    const { cache, transcripts } = setup({ detailLimit: 2 });
    const failed = toolPart("failed", {
      state: "error",
      output: "Tool failed",
    });
    transcripts.set("s", [answer([toolPart("a"), toolPart("b"), failed])]);
    cache.rememberDetail("s", toolPart("a"));
    cache.rememberDetail("s", toolPart("b"));
    cache.cachedDetail("s", "a"); // a is now the most recent
    cache.rememberDetail("s", failed);

    expect(cache.cachedDetail("s", "b")).toBeUndefined();
    const parts = present(transcripts.get("s")?.[0]).parts;
    expect(parts[1]).toMatchObject({
      output: "",
      input: { tool: "bash" },
      meta: { step: 2 },
      detail_loaded: false,
    });
    expect(parts[0]?.detail_loaded).toBe(true);

    cache.pinDetail("s", "a", true);
    cache.rememberDetail("s", toolPart("b"));
    // The pinned detail stays; the failed row keeps its error text.
    expect(cache.cachedDetail("s", "a")).toBeDefined();
    expect(present(transcripts.get("s")?.[0]).parts[2]).toMatchObject({
      output: "Tool failed",
      detail_loaded: false,
    });
  });

  it("clears a session's details, lightening its rows on request", () => {
    const { cache, transcripts } = setup();
    transcripts.set("s", [answer([toolPart("a"), toolPart("b")])]);
    cache.rememberDetail("s", toolPart("a"));
    cache.rememberDetail("s", toolPart("b"));
    cache.rememberDetail("t", toolPart("a"));
    cache.pinDetail("s", "a", true);

    cache.clearDetails("s");
    expect(cache.cachedDetail("s", "a")).toBeUndefined();
    expect(cache.cachedDetail("t", "a")).toBeDefined();
    expect(present(transcripts.get("s")?.[0]).parts[0]?.detail_loaded).toBe(
      true,
    );

    const crash = toolPart("c", { state: "error", output: "Traceback ..." });
    transcripts.set("s", [answer([toolPart("a"), toolPart("b"), crash])]);
    cache.rememberDetail("s", toolPart("b"));
    cache.rememberDetail("s", crash);
    cache.invalidateDetails("s", true, true);
    expect(cache.cachedDetail("s", "b")).toBeUndefined();
    const lightened = present(transcripts.get("s")?.[0]).parts;
    expect(lightened[1]).toMatchObject({ output: "", detail_loaded: false });
    // Only the generic failure text survives; real error output is detail.
    expect(lightened[2]).toMatchObject({ output: "", detail_loaded: false });
  });

  it("forgets the oldest transcripts beyond the count limit", () => {
    const { cache, transcripts, forget, keep } = setup({ transcriptLimit: 2 });
    keep("one");
    keep("two");
    keep("three");
    cache.touch("one"); // used again: now the newest
    cache.trim();
    expect(forget.mock.calls).toEqual([["two"]]);
    expect([...transcripts.keys()].sort()).toEqual(["one", "three"]);
    // Forgetting invalidates the session's requests.
    expect(cache.generation("two")).toBe(1);
    // Touching a session without a transcript adds nothing.
    cache.touch("missing");
    cache.trim();
    expect(forget).toHaveBeenCalledTimes(1);
  });

  it("keeps shown, busy, pinned sessions and their lineage", () => {
    const { cache, sessions, retained, forget, keep } = setup({
      transcriptLimit: 0,
    });
    sessions.push(
      buildHarnessSession({ id: "parent" }),
      buildHarnessSession({ id: "child", parent_id: "parent" }),
      buildHarnessSession({ id: "busy", status: "busy" }),
      buildHarnessSession({ id: "pinned" }),
      buildHarnessSession({ id: "idle" }),
    );
    for (const id of ["parent", "child", "busy", "pinned", "idle"]) keep(id);
    retained.add("child");
    cache.pinDetail("pinned", "part", true);
    cache.trim();
    expect(forget.mock.calls).toEqual([["idle"]]);

    retained.clear();
    cache.pinDetail("pinned", "part", false);
    expect(forget.mock.calls.map(([id]) => id).sort()).toEqual([
      "child",
      "idle",
      "parent",
      "pinned",
    ]);
  });

  it("weighs transcripts by size, loaded details twice", () => {
    const text = "x".repeat(1000);
    const bytesOf = (detailLoaded: boolean) => {
      const { cache, forget, keep } = setup({ transcriptBudgetBytes: 4200 });
      keep("s", [
        answer([toolPart("t", { output: text, detail_loaded: detailLoaded })]),
      ]);
      cache.trim();
      return forget.mock.calls.length;
    };
    // About 2 KB of text fits the budget once, not twice.
    expect(bytesOf(false)).toBe(0);
    expect(bytesOf(true)).toBe(1);
  });

  it("counts an object reachable twice once, also behind unwrap", () => {
    const shared = { blob: "y".repeat(1500) };
    const withMeta = (first: object, second: object) => [
      answer([
        toolPart("t", { detail_loaded: false, meta: { ...first } }),
        toolPart("u", { detail_loaded: false, meta: { ...second } }),
      ]),
    ];
    const forgotten = (
      messages: HarnessMessage[],
      unwrap?: (value: object) => object,
    ) => {
      const { cache, forget, keep } = setup({
        transcriptBudgetBytes: 5500,
        ...(unwrap ? { unwrap } : {}),
      });
      keep("s", messages);
      cache.trim();
      return forget.mock.calls.length;
    };
    const one = answer([
      toolPart("t", { detail_loaded: false, meta: shared }),
      toolPart("u", { detail_loaded: false, meta: shared }),
    ]);
    expect(forgotten([one])).toBe(0);
    const copies = withMeta(shared, shared);
    expect(forgotten(copies)).toBe(1);
    const metas = new Set<object>(
      copies.flatMap((row) =>
        row.parts.flatMap((part) => (part.meta ? [part.meta] : [])),
      ),
    );
    expect(
      forgotten(copies, (value) => (metas.has(value) ? shared : value)),
    ).toBe(0);
  });
});
