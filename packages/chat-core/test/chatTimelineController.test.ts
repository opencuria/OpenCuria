import { describe, expect, it, vi } from "vitest";
import { ChatTimelineController } from "../src/chatTimelineController";
import type { ChatTimelineSnapshot } from "../src/chatTimelineTypes";
import type {
  HarnessMessage,
  HarnessPart,
  HarnessSession,
} from "../src/harness";
import { applyPartDeltaImmutable } from "../src/harnessReducer";
import { itemAt } from "../src/lists";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

function part(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: "part",
    session_id: "session",
    message_id: "answer",
    type: "text",
    state: "running",
    title: "",
    output: "",
    ...overrides,
  };
}

function message(
  output: string,
  overrides: Partial<HarnessMessage> = {},
): HarnessMessage {
  return {
    id: "answer",
    session_id: "session",
    role: "assistant",
    content: output,
    parts: [part({ output })],
    ...overrides,
  };
}

function freeze<T>(value: T): T {
  if (value && typeof value === "object") {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}

function harness(
  immutable: boolean,
  options: {
    detailLimit?: number;
    transcriptLimit?: number;
    transcriptBudgetBytes?: number;
  } = {},
) {
  const messages = new Map<string, HarnessMessage[]>();
  const statuses = new Map<string, HarnessSession["status"]>([
    ["session", "busy"],
  ]);
  const parents = new Map<string, string>();
  const retainedIds = new Set<string>();
  const loads: ReturnType<typeof deferred<ChatTimelineSnapshot>>[] = [];
  const details: ReturnType<typeof deferred<HarnessPart>>[] = [];
  const load = vi.fn(() => {
    const pending = deferred<ChatTimelineSnapshot>();
    loads.push(pending);
    return pending.promise;
  });
  const loadDetail = vi.fn(() => {
    const pending = deferred<HarnessPart>();
    details.push(pending);
    return pending.promise;
  });
  const controller = new ChatTimelineController({
    load,
    loadDetail,
    read: (id) => messages.get(id),
    write: (id, next) => {
      messages.set(id, immutable ? freeze(next) : next);
    },
    sessions: () =>
      [...statuses].map(
        ([id, status]) =>
          ({
            id,
            status,
            parent_id: parents.get(id) ?? null,
          }) as HarnessSession,
      ),
    retainedSessionIds: () => retainedIds,
    forget: (id) => {
      messages.delete(id);
    },
    ...options,
  });
  return {
    controller,
    messages,
    /** The stored transcript of a session, which must exist. */
    transcript: (id = "session") => {
      const rows = messages.get(id);
      if (!rows) throw new Error(`No transcript for ${id}`);
      return rows;
    },
    resolveLoad: (
      index: number,
      snapshot: Pick<ChatTimelineSnapshot, "messages">,
    ) => {
      itemAt(loads, index).resolve({ older_count: 0, ...snapshot });
    },
    rejectLoad: (index: number, error: Error) => {
      itemAt(loads, index).reject(error);
    },
    resolveDetail: (index: number, detail: HarnessPart) => {
      itemAt(details, index).resolve(detail);
    },
    statuses,
    parents,
    retainedIds,
    loads,
    details,
    load,
    loadDetail,
  };
}

describe.each([false, true])(
  "ChatTimelineController (immutable storage: %s)",
  (immutable) => {
    it("deduplicates a request and rejects an obsolete navigation response", async () => {
      const h = harness(immutable);
      let selection = "first";
      const first = h.controller.fetch("session", {
        context: "first",
        isCurrent: () => selection === "first",
      });
      const duplicate = h.controller.fetch("session", { context: "first" });
      expect(h.load).toHaveBeenCalledTimes(1);
      selection = "second";
      const second = h.controller.fetch("session", { context: "second" });
      h.resolveLoad(1, { messages: [message("new")] });
      await second;
      h.resolveLoad(0, { messages: [message("old")] });
      await Promise.all([first, duplicate]);
      expect(h.messages.get("session")?.[0]?.content).toBe("new");
    });

    it("preserves live progress and metadata without mutating a published snapshot", async () => {
      const h = harness(immutable);
      const previous = freeze([
        message("live answer", {
          model: "model",
          parts: [part({ output: "live answer", state: "completed" })],
        }),
      ]);
      h.messages.set("session", previous);
      const request = h.controller.fetch("session");
      h.resolveLoad(0, { messages: [message("live")] });
      await request;
      const current = h.transcript();
      expect(current[0]?.content).toBe("live answer");
      expect(current[0]?.parts[0]?.state).toBe("completed");
      expect(previous[0]?.content).toBe("live answer");
      expect(current).not.toBe(previous);
    });

    it("fills lost text of an answer it has loaded before", async () => {
      const h = harness(immutable);
      // The server sends texts whole and says so; the others come light.
      const loaded = (output: string): HarnessMessage =>
        message(output, { parts: [part({ output, detail_loaded: true })] });
      const reload = async (output: string) => {
        const request = h.controller.fetch("session");
        h.resolveLoad(h.loads.length - 1, { messages: [loaded(output)] });
        await request;
      };
      const receive = (text: string, textOffset: number) => {
        h.messages.set(
          "session",
          applyPartDeltaImmutable(
            h.transcript(),
            "session",
            { text },
            { partId: "part", messageId: "answer", textOffset },
          ),
        );
      };

      await reload("One ");
      receive("four ", 14);
      expect(h.transcript()[0]?.parts[0]).toMatchObject({
        output: "One four ",
        missed: { at: 4, length: 10 },
      });
      await reload("One two three four ");
      expect(h.transcript()[0]?.parts[0]?.output).toBe("One two three four ");
      expect(h.transcript()[0]?.parts[0]).not.toHaveProperty("missed");
      receive("five ", 19);
      h.statuses.set("session", "idle");
      await reload("One two three four five six ");
      expect(h.transcript()[0]?.parts[0]?.output).toBe(
        "One two three four five six ",
      );
    });

    it("does not truncate a final stream when a busy request arrives after idle", async () => {
      const h = harness(immutable);
      h.messages.set("session", freeze([message("final answer")]));
      const request = h.controller.fetch("session");
      h.statuses.set("session", "idle");
      h.resolveLoad(0, { messages: [message("final")] });
      await request;
      expect(h.messages.get("session")?.[0]?.content).toBe("final answer");
      const terminal = h.controller.fetch("session");
      h.resolveLoad(1, {
        messages: [message("authoritative", { completed_at: "done" })],
      });
      await terminal;
      expect(h.messages.get("session")?.[0]?.content).toBe("authoritative");
      expect(h.messages.get("session")?.[0]?.parts[0]?.state).toBe("completed");
    });

    it("keeps a prompt on its way through idle snapshots and hands over its key", async () => {
      const h = harness(immutable);
      h.statuses.set("session", "idle");
      const answered = message("done", {
        id: "answer",
        position: 1,
        completed_at: "done",
        parts: [part({ output: "done", state: "completed" })],
      });
      const asked: HarnessMessage = {
        id: "question",
        session_id: "session",
        role: "user",
        content: "hi",
        parts: [],
        position: 0,
      };
      const prompt: HarnessMessage = {
        id: "local-user-1",
        client_key: "local-user-1",
        session_id: "session",
        role: "user",
        content: "next",
        parts: [],
        created_at: "2026-11-17T10:00:00.000Z",
      };
      h.messages.set("session", freeze([asked, answered, prompt]));

      // A snapshot from before the send must not hide the prompt.
      const stale = h.controller.fetch("session");
      h.resolveLoad(0, { messages: [asked, answered] });
      await stale;
      expect(h.messages.get("session")?.map((row) => row.id)).toEqual([
        "question",
        "answer",
        "local-user-1",
      ]);

      const echoed = h.controller.fetch("session");
      h.resolveLoad(1, {
        messages: [
          asked,
          answered,
          {
            id: "server-user",
            session_id: "session",
            role: "user",
            content: "next",
            parts: [],
            created_at: "2026-11-17T10:00:00.000Z",
            position: 2,
          },
        ],
      });
      await echoed;
      const rows = h.transcript();
      expect(rows.map((row) => row.id)).toEqual([
        "question",
        "answer",
        "server-user",
      ]);
      expect(rows[2]?.client_key).toBe("local-user-1");
    });

    function editFixture() {
      const asked: HarnessMessage = {
        id: "question",
        session_id: "session",
        role: "user",
        content: "first",
        parts: [],
        position: 0,
      };
      const answered = message("done", {
        id: "answer",
        position: 1,
        completed_at: "done",
        parts: [part({ id: "answer-text", output: "done" })],
      });
      const edited: HarnessMessage = {
        id: "edited",
        session_id: "session",
        role: "user",
        content: "fix VULN-004b",
        skill_ids: ["skill-1"],
        parts: [],
        position: 2,
      };
      const stopped = message("", {
        id: "stopped",
        error: "aborted by user",
        finish: "aborted",
        completed_at: "stopped",
        position: 3,
        parts: [],
      });
      return { asked, answered, edited, stopped };
    }

    it("shows an edited prompt in its bubble at once and never brings the replaced rows back", async () => {
      const h = harness(immutable);
      const { asked, answered, edited, stopped } = editFixture();
      h.messages.set("session", freeze([asked, answered, edited, stopped]));
      // Stop's refresh is still on its way.
      const stale = h.controller.fetch("session");
      const sent = deferred<string>();
      const edit = h.controller.edit(
        "session",
        "edited",
        { content: " fix VULN-004 " },
        () => sent.promise,
      );

      const shown = h.transcript();
      expect(shown.map((row) => row.content)).toEqual([
        "first",
        "done",
        "fix VULN-004",
      ]);
      expect(shown[2]).toMatchObject({
        client_key: "edited",
        skill_ids: ["skill-1"],
      });
      expect(h.controller.isDiscarded("session", "stopped")).toBe(true);
      expect(h.controller.isDiscarded("session", "answer")).toBe(false);

      // A snapshot requested during admission still holds the old turn.
      const admission = h.controller.fetch("session");
      sent.resolve("accepted");
      await expect(edit).resolves.toBe("accepted");
      h.resolveLoad(0, { messages: [asked, answered, edited, stopped] });
      h.resolveLoad(1, { messages: [asked, answered, edited, stopped] });
      await Promise.all([stale, admission]);
      expect(h.messages.get("session")).toBe(shown);

      // Later snapshots skip the replaced rows; the echo takes the bubble.
      const fresh = h.controller.fetch("session");
      h.resolveLoad(2, {
        messages: [
          asked,
          answered,
          edited,
          {
            ...edited,
            id: "echo",
            content: "fix VULN-004",
            position: 4,
          },
          message("", { id: "next", position: 5, parts: [] }),
        ],
      });
      await fresh;
      const rows = h.transcript();
      expect(rows.map((row) => row.id)).toEqual([
        "question",
        "answer",
        "echo",
        "next",
      ]);
      expect(rows[2]?.client_key).toBe("edited");
    });

    it("restores the transcript when the server rejects an edit", async () => {
      const h = harness(immutable);
      const { asked, answered, edited, stopped } = editFixture();
      const original = freeze([asked, answered, edited, stopped]);
      h.messages.set("session", original);

      await expect(
        h.controller.edit("session", "edited", { content: "again" }, () =>
          Promise.reject(new Error("active run")),
        ),
      ).rejects.toThrow("active run");

      expect(h.messages.get("session")).toBe(original);
      expect(h.controller.isDiscarded("session", "stopped")).toBe(false);
    });

    it("never resurrects a removed session or a prior authentication context", async () => {
      const h = harness(immutable);
      const request = h.controller.fetch("session");
      h.controller.clear();
      h.resolveLoad(0, { messages: [message("private")] });
      await request;
      expect(h.messages.has("session")).toBe(false);
      const next = h.controller.fetch("session");
      h.controller.forget("session");
      h.resolveLoad(1, { messages: [message("deleted")] });
      await next;
      expect(h.messages.has("session")).toBe(false);
    });

    it("propagates a current transport error and suppresses errors from stale contexts", async () => {
      const h = harness(immutable);
      const first = h.controller.fetch("session");
      const failure = expect(first).rejects.toThrow("offline");
      h.rejectLoad(0, new Error("offline"));
      await failure;
      const old = h.controller.fetch("session");
      h.controller.invalidate("session");
      h.rejectLoad(1, new Error("obsolete"));
      await expect(old).resolves.toBeUndefined();
    });

    it("hydrates completed details once, restores them across snapshots and retains parent IDs", async () => {
      const h = harness(immutable);
      h.messages.set(
        "session",
        freeze([
          message("", {
            parts: [part({ type: "tool", tool: "read", state: "completed" })],
          }),
        ]),
      );
      const first = h.controller.requestDetail("session", "part");
      const same = h.controller.requestDetail("session", "part");
      expect(h.loadDetail).toHaveBeenCalledTimes(1);
      h.resolveDetail(
        0,
        part({
          type: "tool",
          state: "completed",
          input: { tool: "read", arguments: "file" },
          output: "contents",
        }),
      );
      await Promise.all([first, same]);
      const before = h.messages.get("session");
      const timeline = h.controller.fetch("session");
      h.resolveLoad(0, {
        messages: [
          message("", { parts: [part({ type: "tool", state: "completed" })] }),
        ],
      });
      await timeline;
      expect(h.messages.get("session")?.[0]?.parts[0]).toMatchObject({
        output: "contents",
        detail_loaded: true,
        session_id: "session",
        message_id: "answer",
      });
      expect(before?.[0]?.parts[0]?.output).toBe("contents");
    });

    it("rejects detail hydration after selection change and run invalidation", async () => {
      const h = harness(immutable);
      h.messages.set("session", [
        message("", { parts: [part({ type: "tool", state: "completed" })] }),
      ]);
      let selected = true;
      const request = h.controller.requestDetail("session", "part", {
        isCurrent: () => selected,
      });
      selected = false;
      const failure = expect(request).rejects.toThrow("Conversation changed");
      h.resolveDetail(0, part({ output: "secret", detail_loaded: true }));
      await failure;
      expect(h.messages.get("session")?.[0]?.parts[0]?.detail_loaded).not.toBe(
        true,
      );
      selected = true;
      const next = h.controller.requestDetail("session", "part");
      h.controller.invalidateDetails("session");
      const invalid = expect(next).rejects.toThrow("Conversation changed");
      h.resolveDetail(1, part({ output: "old" }));
      await invalid;
    });

    it("bounds detail retention while protecting pinned rows and preserving errors", () => {
      const h = harness(immutable, { detailLimit: 1 });
      const first = part({
        id: "first",
        type: "tool",
        state: "error",
        output: "Tool failed",
        detail_loaded: true,
      });
      const second = part({
        id: "second",
        type: "tool",
        state: "completed",
        output: "large",
        detail_loaded: true,
      });
      h.messages.set(
        "session",
        freeze([message("", { parts: [first, second] })]),
      );
      h.controller.pinDetail("session", "first", true);
      h.controller.rememberDetail("session", first);
      h.controller.rememberDetail("session", second);
      expect(h.controller.cachedDetail("session", "first")).toBeDefined();
      expect(h.messages.get("session")?.[0]?.parts[1]).toMatchObject({
        output: "",
        detail_loaded: false,
      });
      h.controller.pinDetail("session", "first", false);
      h.controller.rememberDetail("session", second);
      expect(h.messages.get("session")?.[0]?.parts[0]).toMatchObject({
        output: "Tool failed",
        detail_loaded: false,
      });
    });

    it("enforces the byte budget even when the transcript count is within limit", () => {
      const h = harness(immutable, { transcriptBudgetBytes: 1 });
      h.messages.set("large", [message("retained bytes")]);
      h.controller.touch("large", true);
      h.controller.trim();
      expect(h.messages.has("large")).toBe(false);
    });
  },
);
