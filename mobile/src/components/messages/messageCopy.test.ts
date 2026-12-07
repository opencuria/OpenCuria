import { beforeEach, describe, expect, it, vi } from "vitest";
import type { HarnessMessage } from "@opencuria/chat-core/harness";
import { copyMessageText } from "./messageCopy";

const clipboard = vi.hoisted(() => ({
  setStringAsync: vi.fn<(text: string) => Promise<boolean>>(() =>
    Promise.resolve(true),
  ),
}));
vi.mock("expo-clipboard", () => clipboard);

const message: HarnessMessage = {
  id: "m1",
  session_id: "s1",
  role: "assistant",
  content: "",
  parts: [],
};

beforeEach(() => {
  clipboard.setStringAsync.mockClear();
});

describe("copyMessageText", () => {
  it("copies the text and then tells the host", async () => {
    const onCopy = vi.fn(() => {
      expect(clipboard.setStringAsync).toHaveBeenCalledWith("Hello");
    });
    await copyMessageText(message, "Hello", onCopy);
    expect(onCopy).toHaveBeenCalledWith(message, "Hello");
  });

  it("copies without a host to tell", async () => {
    await copyMessageText(message, "Hello", undefined);
    expect(clipboard.setStringAsync).toHaveBeenCalledWith("Hello");
  });

  it("keeps a failing host callback quiet once the text is copied", async () => {
    const onCopy = vi.fn(() => Promise.reject(new Error("no toast")));
    await expect(
      copyMessageText(message, "Hello", onCopy),
    ).resolves.toBeUndefined();
    expect(onCopy).toHaveBeenCalled();
  });

  it("tells the host nothing when the clipboard refuses the text", async () => {
    clipboard.setStringAsync.mockRejectedValueOnce(new Error("unavailable"));
    const onCopy = vi.fn();
    await expect(
      copyMessageText(message, "Hello", onCopy),
    ).resolves.toBeUndefined();
    expect(onCopy).not.toHaveBeenCalled();
  });
});
