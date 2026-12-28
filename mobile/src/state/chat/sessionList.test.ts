import { describe, expect, it } from "vitest";
import type { HarnessSession } from "@opencuria/chat-core/harness";
import { session } from "./chatController.fixtures";
import { mergeSessionList } from "./sessionList";

type ListedSince = Parameters<typeof mergeSessionList>[1];

/** The list after a response with `incoming`; `changed` lists what did since. */
function merged(
  incoming: HarnessSession[],
  { changed = [], ...since }: Partial<ListedSince> & { changed?: string[] },
) {
  return mergeSessionList(incoming, {
    previous: [],
    unlisted: new Map(),
    deleted: new Set(),
    hasChanged: (id) => changed.includes(id),
    ...since,
  }).map(({ id, title, status }) => [id, title, status]);
}

describe("mergeSessionList", () => {
  const ended = new Map([["a", { status: "idle" as const }]]);

  it("takes the server's rows and drops chats it no longer lists", () => {
    const previous = [session("a", { status: "busy" }), session("gone")];
    expect(
      merged([session("a", { title: "New" })], { previous, unlisted: ended }),
    ).toEqual([["a", "New", "idle"]]);
  });

  it("keeps what changed here since the request", () => {
    const previous = [session("a", { title: "Renamed" }), session("created")];
    expect(
      merged([session("a", { status: "busy" }), session("b")], {
        previous,
        changed: ["a", "created"],
      }),
    ).toEqual([
      ["a", "Renamed", "idle"],
      ["b", "b", "idle"],
      ["created", "created", "idle"],
    ]);
  });

  it("gives a chat it brings first the status that came since", () => {
    const incoming = [session("a", { status: "busy" })];
    expect(merged(incoming, { unlisted: ended, changed: ["a"] })).toEqual([
      ["a", "a", "idle"],
    ]);
    // A request that began after the event knows better.
    expect(merged(incoming, { unlisted: ended })).toEqual([["a", "a", "busy"]]);
  });

  it("does not bring a deleted chat back", () => {
    const deleted = new Set(["a", "b"]);
    const since = { deleted, unlisted: ended, changed: ["a", "b"] };
    expect(merged([session("a")], since)).toEqual([]);
    expect(
      merged([session("a")], { ...since, previous: [session("b")] }),
    ).toEqual([]);
  });
});
