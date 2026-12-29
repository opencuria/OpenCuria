import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatInputStorage } from "../src/chatInputCache";
import {
  editOf,
  isUndecided,
  newChatOf,
  UnsentMessages,
} from "../src/unsentMessages";

/** A tab's storage; it outlives the page. */
function tabStorage() {
  const items = new Map<string, string>();
  const storage: ChatInputStorage = {
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => void items.set(key, value),
    removeItem: (key) => void items.delete(key),
  };
  return { items, storage };
}

/** The page after a load over the tab's storage. */
function page(storage: ChatInputStorage | null) {
  return new UnsentMessages(() => storage);
}

beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000 });
});

afterEach(() => {
  vi.useRealTimers();
});

const NOTHING = { text: "", skillIds: [], arrived: [] };

describe("UnsentMessages", () => {
  it("gives every message an id of its own and forgets it once it is sent", () => {
    const { items, storage } = tabStorage();
    const messages = page(storage);
    const first = messages.begin("s1", "Hi");
    expect(first).toEqual({
      id: expect.any(String) as string,
      mayBeKnown: false,
    });
    messages.sent("s1", first.id);
    expect(items.size).toBe(0);
    expect(messages.takeBack("s1").text).toBe("");

    // The same text later is another message.
    const second = messages.begin("s1", "Hi");
    expect(second.id).not.toBe(first.id);
    expect(second.mayBeKnown).toBe(false);
  });

  it("sends the same text as the same message after a try without an answer", () => {
    const messages = page(tabStorage().storage);
    const first = messages.begin("s1", "Fix it\n");
    messages.failed("s1", first.id, true);
    expect(messages.begin("s1", " Fix it")).toEqual({
      id: first.id,
      mayBeKnown: true,
    });
  });

  it("sends the same text as another message once the server refused it", () => {
    const messages = page(tabStorage().storage);
    const { id } = messages.begin("s1", "Fix it");
    messages.failed("s1", id, true);
    // The first try may have arrived, so the second one is still that message.
    expect(messages.begin("s1", "Fix it").id).toBe(id);
    messages.failed("s1", id, false);

    const next = messages.begin("s1", "Fix it");
    expect(next).toEqual({
      id: expect.any(String) as string,
      mayBeKnown: false,
    });
    expect(next.id).not.toBe(id);
    // Of the two, the one without an answer is sent again.
    messages.failed("s1", next.id, true);
    expect(messages.begin("s1", "Fix it").id).toBe(next.id);
  });

  it("gives another text, another chat or a late repeat a new id", () => {
    const messages = page(tabStorage().storage);
    const { id } = messages.begin("s1", "Fix it");
    messages.failed("s1", id, true);
    expect(messages.begin("s1", "Fix it now").id).not.toBe(id);
    expect(messages.begin("s2", "Fix it").id).not.toBe(id);
    vi.advanceTimersByTime(15 * 60_000);
    expect(messages.begin("s1", "Fix it").id).not.toBe(id);
  });

  it("keeps two equal messages apart that are sent at once", () => {
    const messages = page(tabStorage().storage);
    const first = messages.begin("s1", "Go on");
    const second = messages.begin("s1", "Go on");
    expect(second.id).not.toBe(first.id);
  });

  it("gives the text back once, and never while it is being sent", () => {
    const messages = page(tabStorage().storage);
    const first = messages.begin("s1", "One");
    const second = messages.begin("s1", "Two");
    expect(messages.takeBack("s1").text).toBe("");
    messages.failed("s1", first.id, true);
    expect(messages.takeBack("s1").text).toBe("One");
    messages.failed("s1", second.id, false);
    expect(messages.takeBack("s1").text).toBe("Two");
    expect(messages.takeBack("s1").text).toBe("");
  });

  it("gives everything back that a page left behind when it reloaded", () => {
    const { storage } = tabStorage();
    const before = page(storage);
    const first = before.begin(newChatOf("w1"), "One");
    before.begin(newChatOf("w1"), "Two");

    const after = page(storage);
    expect(after.takeBack(newChatOf("w1")).text).toBe("One\n\nTwo");
    // The server may have it: the repeat keeps the id.
    expect(after.begin(newChatOf("w1"), "One")).toEqual({
      id: first.id,
      mayBeKnown: true,
    });
  });

  it("sends a message that a page left on its way once more under its id", () => {
    const { storage } = tabStorage();
    const { id } = page(storage).begin("s1", "Fix it");

    const next = page(storage);
    expect(next.resume("s1", id)).toBe(true);
    // It is on its way again, so neither twice nor in the composer.
    expect(next.resume("s1", id)).toBe(false);
    expect(next.takeBack("s1").text).toBe("");
    next.failed("s1", id, true);
    expect(next.resume("s1", id)).toBe(true);
    next.sent("s1", id);
    expect(next.resume("s1", id)).toBe(false);
  });

  it("leaves a message that was refused, returned or is too old to the user", () => {
    const { storage } = tabStorage();
    const messages = page(storage);
    const refused = messages.begin("s1", "Refused").id;
    messages.failed("s1", refused, false);
    expect(messages.resume("s1", refused)).toBe(false);

    const old = messages.begin("s2", "Old").id;
    messages.failed("s2", old, true);
    vi.advanceTimersByTime(15 * 60_000);
    expect(messages.resume("s2", old)).toBe(false);
    expect(messages.takeBack("s2").text).toBe("Old");

    const returned = messages.begin("s3", "Returned").id;
    messages.failed("s3", returned, true);
    messages.takeBack("s3");
    expect(messages.resume("s3", returned)).toBe(false);
  });

  it("does not collect old texts", () => {
    const { items, storage } = tabStorage();
    const messages = page(storage);
    for (const text of ["One", "Two", "Three"]) {
      messages.failed("s1", messages.begin("s1", text).id, true);
      messages.takeBack("s1");
      vi.advanceTimersByTime(20 * 60_000);
    }
    expect(JSON.parse(items.get("unsent-message-s1") ?? "")).toHaveLength(1);
  });

  it("keeps edits and new chats apart from the chat's messages", () => {
    const messages = page(tabStorage().storage);
    const edit = messages.begin(editOf("s1", "m1"), "Better");
    messages.failed(editOf("s1", "m1"), edit.id, false);
    expect(messages.takeBack("s1").text).toBe("");
    expect(messages.takeBack(newChatOf("s1")).text).toBe("");
    expect(messages.takeBack(editOf("s1", "m1")).text).toBe("Better");
  });

  it("works for as long as the page lives without a usable storage", () => {
    const broken: ChatInputStorage = {
      getItem: () => {
        throw new Error("denied");
      },
      setItem: () => {
        throw new Error("quota");
      },
      removeItem: () => {
        throw new Error("denied");
      },
    };
    for (const storage of [null, broken]) {
      const messages = page(storage);
      const { id } = messages.begin("s1", "Hi");
      messages.failed("s1", id, true);
      expect(messages.takeBack("s1").text).toBe("Hi");
      expect(messages.begin("s1", "Hi").id).toBe(id);
      messages.sent("s1", id);
      expect(messages.begin("s1", "Hi").id).not.toBe(id);
    }
  });

  it.each(["{", "null", '{"id":"x"}', '[{"id":"x"}, 7]'])(
    "ignores what it cannot read: %s",
    (stored) => {
      const { items, storage } = tabStorage();
      items.set("unsent-message-s1", stored);
      const messages = page(storage);
      expect(messages.takeBack("s1").text).toBe("");
      expect(messages.begin("s1", "x").mayBeKnown).toBe(false);
    },
  );

  it("brings the skills of a message back with its text", () => {
    const messages = page(tabStorage().storage);
    for (const [text, skills] of [
      ["One", ["a", "b"]],
      ["Two", ["b"]],
    ] as const)
      messages.failed("s1", messages.begin("s1", text, skills).id, false);
    expect(messages.takeBack("s1")).toEqual({
      text: "One\n\nTwo",
      skillIds: ["a", "b"],
      arrived: [],
    });
  });

  it("knows which chats wait for an answer", () => {
    const messages = page(tabStorage().storage);
    const first = messages.begin("s1", "One");
    const second = messages.begin("s1", "Two");
    messages.sent("s1", first.id);
    expect(messages.isSending("s1")).toBe(true);
    expect(messages.isSending("s2")).toBe(false);
    messages.failed("s1", second.id, true);
    expect(messages.isSending("s1")).toBe(false);
  });

  it("lets a message go once more for a while only", () => {
    const messages = page(tabStorage().storage);
    const { id } = messages.begin("s1", "One");
    expect(messages.mayRepeat("s1", id)).toBe(true);
    expect(messages.mayRepeat("s1", "other")).toBe(false);
    vi.advanceTimersByTime(15 * 60_000);
    expect(messages.mayRepeat("s1", id)).toBe(false);
  });

  it("forgets everything of a user who signs out", () => {
    const messages = page(null);
    messages.failed("s1", messages.begin("s1", "Mine").id, true);
    messages.begin("s1", "On its way");
    messages.clear();
    expect(messages.takeBack("s1")).toEqual(NOTHING);
    expect(messages.isSending("s1")).toBe(false);
  });
});

describe("isUndecided", () => {
  const answer = (status: number) =>
    Object.assign(new Error("Refused"), { status });

  it.each([
    ["the sign-in ended", answer(401), true],
    ["too many requests", answer(429), true],
    ["the server failed", answer(500), true],
    ["the server refused the message", answer(409), false],
    ["no answer", new Error("Failed to fetch"), false],
    ["nothing", undefined, false],
  ])("tells whether the message may have arrived: %s", (_name, error, open) => {
    expect(isUndecided(error)).toBe(open);
  });
});

describe("a held text", () => {
  it("is nowhere else until it is released", () => {
    const messages = page(tabStorage().storage);
    const held = messages.hold("s1", "Queued", ["a"]);
    expect(messages.takeBack("s1")).toEqual(NOTHING);
    expect(messages.isSending("s1")).toBe(false);
    held.release();
    expect(held.giveBack()).toBe(false);
    expect(messages.takeBack("s1")).toEqual(NOTHING);
  });

  it("goes back once, also from a page that ended", () => {
    const { storage } = tabStorage();
    const messages = page(storage);
    const held = messages.hold("s1", "One", ["a"]);
    expect(held.giveBack()).toBe(true);
    expect(held.giveBack()).toBe(false);
    expect(messages.takeBack("s1")).toMatchObject({
      text: "One",
      skillIds: ["a"],
    });
    messages.hold("s1", "Two");
    expect(page(storage).takeBack("s1").text).toBe("Two");
  });
});

describe("a message the chat shows although its answer got lost", () => {
  it("is over: its text stays away and the same words are a new message", () => {
    const messages = page(tabStorage().storage);
    const { id } = messages.begin("s1", "Go on");
    messages.failed("s1", id, true);
    expect(messages.settle(["s2", "s1"], new Set([id, "other"]))).toBe(true);
    expect(messages.takeBack("s1")).toEqual(NOTHING);
    expect(messages.begin("s1", "Go on")).not.toMatchObject({ id });
  });

  it("leaves the composer again if its text came back before", () => {
    const messages = page(tabStorage().storage);
    const { id } = messages.begin("s1", "Go on");
    messages.failed("s1", id, true);
    messages.takeBack("s1");
    expect(messages.settle(["s1"], new Set([id]))).toBe(true);
    expect(messages.settle(["s1"], new Set([id]))).toBe(false);
    expect(messages.takeBack("s1")).toEqual({ ...NOTHING, arrived: ["Go on"] });
    expect(messages.takeBack("s1")).toEqual(NOTHING);
  });

  it("leaves nothing behind when the server never got the text", () => {
    const { items, storage } = tabStorage();
    const messages = page(storage);
    messages.hold("s1", "With a picture").giveBack();
    expect(messages.takeBack("s1").text).toBe("With a picture");
    expect(items.size).toBe(0);
  });

  it("does not come back when its request fails only afterwards", () => {
    const messages = page(tabStorage().storage);
    const { id } = messages.begin("s1", "Go on");
    messages.settle(["s1"], new Set([id]));
    expect(messages.isSending("s1")).toBe(true);
    messages.failed("s1", id, true);
    expect(messages.takeBack("s1")).toEqual(NOTHING);
  });

  it("is found by the ids it had in a queue, not once it was sent anew", () => {
    const messages = page(tabStorage().storage);
    messages.hold("s1", "Later", [], ["m-1"]).giveBack();
    messages.takeBack("s1");
    const again = messages.begin("s1", "Later");
    expect(messages.settle(["s1"], new Set(["m-1"]))).toBe(false);
    messages.failed("s1", again.id, false);
    expect(messages.takeBack("s1").text).toBe("Later");

    messages.hold("s2", "Later", [], ["m-1"]).giveBack();
    expect(messages.settle(["s2"], new Set(["m-1"]))).toBe(true);
    expect(messages.takeBack("s2")).toEqual(NOTHING);
  });

  it("changes nothing for other messages", () => {
    const messages = page(tabStorage().storage);
    messages.failed("s1", messages.begin("s1", "Go on").id, true);
    expect(messages.settle(["s1"], new Set())).toBe(false);
    expect(messages.settle(["s1"], new Set(["other"]))).toBe(false);
    expect(messages.takeBack("s1").text).toBe("Go on");
  });
});

describe("a client that loads its storage", () => {
  it("adds what was noted meanwhile to what the storage has", () => {
    const { items, storage } = tabStorage();
    page(storage).hold("s1", "Earlier");
    let isLoaded = false;
    const messages = new UnsentMessages(() => (isLoaded ? storage : null));
    const held = messages.hold("s1", "Now");
    messages.hold("s2", "Elsewhere").giveBack();
    expect(items.size).toBe(1);

    isLoaded = true;
    messages.restore();
    expect(items.size).toBe(2);
    expect(messages.takeBack("s1").text).toBe("Earlier");
    held.giveBack();
    expect(messages.takeBack("s1").text).toBe("Now");
    expect(messages.takeBack("s2").text).toBe("Elsewhere");
    expect(items.size).toBe(0);
  });
});
