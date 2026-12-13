import { act, renderHook } from "@testing-library/react-native";
import {
  FILE_TRANSFER_MAX_BYTES,
  MEBIBYTE,
} from "@opencuria/chat-core/workspaceFiles";
import {
  placeholderState,
  useWorkspaceMedia,
  type ChatMediaResolver,
  type WorkspaceMediaState,
} from "./useWorkspaceMedia";

interface Props {
  paths: readonly string[];
  resolve?: ChatMediaResolver | undefined;
  scope: string;
  active: boolean;
}

/** A resolver whose reads settle when the test says so. */
function controlledResolver() {
  const reads: {
    path: string;
    settle: (value: string | { uri: string; release: () => void }) => void;
    fail: (error: unknown) => void;
  }[] = [];
  const resolve: ChatMediaResolver = jest.fn(
    (path: string) =>
      new Promise((settle, fail) => {
        reads.push({ path, settle, fail });
      }),
  );
  return { resolve, reads };
}

function media(initialProps: Props) {
  return renderHook((props: Props) => useWorkspaceMedia(props), {
    initialProps,
  });
}

const flush = () => act(() => Promise.resolve());

function stateOf(
  hook: ReturnType<typeof media>,
  path: string,
): WorkspaceMediaState | undefined {
  return hook.result.current.media[path];
}

beforeEach(() => {
  jest.useFakeTimers();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("useWorkspaceMedia: loading", () => {
  it("loads each wanted path once and shows it when ready", async () => {
    const { resolve, reads } = controlledResolver();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    expect(stateOf(hook, "/a.png")).toEqual({ status: "loading" });
    hook.rerender({ paths: ["/a.png"], resolve, scope: "s", active: true });
    await act(async () => {
      reads[0]?.settle("file:///a.png");
      await Promise.resolve();
    });
    expect(stateOf(hook, "/a.png")).toEqual({
      status: "ready",
      uri: "file:///a.png",
    });
    expect(resolve).toHaveBeenCalledTimes(1);
  });

  it("loads nothing while inactive or without a resolver", () => {
    const { resolve } = controlledResolver();
    const inactive = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: false,
    });
    expect(inactive.result.current.media).toEqual({});
    const unresolved = media({ paths: ["/a.png"], scope: "s", active: true });
    expect(unresolved.result.current.media).toEqual({});
    expect(resolve).not.toHaveBeenCalled();
  });

  it("releases a held file when its path goes away, the row hides or on unmount", async () => {
    const { resolve, reads } = controlledResolver();
    const releases = [jest.fn(), jest.fn(), jest.fn()];
    const hook = media({
      paths: ["/a.png", "/b.png"],
      resolve,
      scope: "s",
      active: true,
    });
    await act(async () => {
      reads[0]?.settle({ uri: "file:///a", release: releases[0] ?? jest.fn() });
      reads[1]?.settle({ uri: "file:///b", release: releases[1] ?? jest.fn() });
      await Promise.resolve();
    });
    hook.rerender({ paths: ["/a.png"], resolve, scope: "s", active: true });
    expect(releases[1]).toHaveBeenCalledTimes(1);
    expect(releases[0]).not.toHaveBeenCalled();
    hook.rerender({ paths: ["/a.png"], resolve, scope: "s", active: false });
    expect(releases[0]).toHaveBeenCalledTimes(1);
    expect(hook.result.current.media).toEqual({});

    hook.rerender({ paths: ["/a.png"], resolve, scope: "s", active: true });
    await act(async () => {
      reads[2]?.settle({ uri: "file:///a", release: releases[2] ?? jest.fn() });
      await Promise.resolve();
    });
    hook.unmount();
    expect(releases[2]).toHaveBeenCalledTimes(1);
  });

  it("releases a file that arrives after its path went away", async () => {
    const { resolve, reads } = controlledResolver();
    const release = jest.fn();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    hook.rerender({ paths: [], resolve, scope: "s", active: true });
    await act(async () => {
      reads[0]?.settle({ uri: "file:///a", release });
      await Promise.resolve();
    });
    expect(release).toHaveBeenCalledTimes(1);
    expect(stateOf(hook, "/a.png")).toBeUndefined();
  });

  it("starts over in a new scope and never shows the old scope's files", async () => {
    const { resolve, reads } = controlledResolver();
    const release = jest.fn();
    const shown: [string, WorkspaceMediaState | undefined][] = [];
    const hook = renderHook(
      (props: Props) => {
        const result = useWorkspaceMedia(props);
        shown.push([props.scope, result.media["/a.png"]]);
        return result;
      },
      {
        initialProps: {
          paths: ["/a.png"],
          resolve,
          scope: "server-a",
          active: true,
        },
      },
    );
    await act(async () => {
      reads[0]?.settle({ uri: "file:///old", release });
      await Promise.resolve();
    });
    hook.rerender({
      paths: ["/a.png"],
      resolve,
      scope: "server-b",
      active: true,
    });
    expect(release).toHaveBeenCalledTimes(1);
    expect(hook.result.current.media["/a.png"]).toEqual({ status: "loading" });
    expect(resolve).toHaveBeenCalledTimes(2);
    expect(
      shown.filter(
        ([scope, state]) => scope === "server-b" && state?.status === "ready",
      ),
    ).toEqual([]);
  });
});

describe("useWorkspaceMedia: failures", () => {
  it("retries a failed read after growing delays, then waits for a tap", async () => {
    const { resolve, reads } = controlledResolver();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    const delays = [1_000, 2_000, 4_000, 8_000, 15_000];
    for (const [index, delay] of delays.entries()) {
      await act(async () => {
        reads[index]?.fail(new Error("offline"));
        await Promise.resolve();
      });
      expect(stateOf(hook, "/a.png")).toEqual({ status: "loading" });
      act(() => {
        jest.advanceTimersByTime(delay - 1);
      });
      expect(reads).toHaveLength(index + 1);
      act(() => {
        jest.advanceTimersByTime(1);
      });
      expect(reads).toHaveLength(index + 2);
    }
    await act(async () => {
      reads[5]?.fail(new Error("offline"));
      await Promise.resolve();
    });
    expect(stateOf(hook, "/a.png")).toEqual({ status: "failed" });

    act(() => {
      hook.result.current.retry("/a.png");
    });
    expect(stateOf(hook, "/a.png")).toEqual({ status: "loading" });
    await act(async () => {
      reads[6]?.fail(new Error("still offline"));
      await Promise.resolve();
    });
    // A tap starts a fresh round of automatic retries.
    expect(stateOf(hook, "/a.png")).toEqual({ status: "loading" });
  });

  it("gives up at once on errors that opt out of retries", async () => {
    const { resolve, reads } = controlledResolver();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    await act(async () => {
      reads[0]?.fail(Object.assign(new Error("gone"), { retryable: false }));
      await Promise.resolve();
    });
    expect(stateOf(hook, "/a.png")).toEqual({ status: "failed" });
    act(() => {
      jest.advanceTimersByTime(60_000);
    });
    expect(reads).toHaveLength(1);
  });

  it("treats an empty uri as a failure and releases its lease", async () => {
    const { resolve, reads } = controlledResolver();
    const release = jest.fn();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    await act(async () => {
      reads[0]?.settle({ uri: "", release });
      await Promise.resolve();
    });
    expect(release).toHaveBeenCalledTimes(1);
    expect(stateOf(hook, "/a.png")).toEqual({ status: "loading" });
    act(() => {
      jest.advanceTimersByTime(1_000);
    });
    expect(reads).toHaveLength(2);
  });

  it("retries only failed paths", () => {
    const { resolve, reads } = controlledResolver();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    act(() => {
      hook.result.current.retry("/a.png");
      hook.result.current.retry("/unknown.png");
    });
    expect(reads).toHaveLength(1);
  });

  it("stops retrying once the path went away", async () => {
    const { resolve, reads } = controlledResolver();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    await act(async () => {
      reads[0]?.fail(new Error("offline"));
      await Promise.resolve();
    });
    hook.rerender({ paths: [], resolve, scope: "s", active: true });
    act(() => {
      jest.advanceTimersByTime(60_000);
    });
    expect(reads).toHaveLength(1);
  });

  it("reads a ready file again once when the view cannot show it, then fails", async () => {
    const { resolve, reads } = controlledResolver();
    const releases = [jest.fn(), jest.fn()];
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    await act(async () => {
      reads[0]?.settle({ uri: "file:///a", release: releases[0] ?? jest.fn() });
      await Promise.resolve();
    });
    act(() => {
      hook.result.current.reportDisplayError("/a.png");
    });
    expect(releases[0]).toHaveBeenCalledTimes(1);
    expect(stateOf(hook, "/a.png")).toEqual({ status: "loading" });
    await act(async () => {
      reads[1]?.settle({
        uri: "file:///a2",
        release: releases[1] ?? jest.fn(),
      });
      await Promise.resolve();
    });
    act(() => {
      hook.result.current.reportDisplayError("/a.png");
    });
    expect(releases[1]).toHaveBeenCalledTimes(1);
    expect(stateOf(hook, "/a.png")).toEqual({ status: "failed" });
    expect(reads).toHaveLength(2);
  });
});

describe("useWorkspaceMedia: files above the autoload size", () => {
  /** A resolver that describes files of the given sizes before reading. */
  function describedResolver(sizes: Record<string, number>) {
    const describeMedia = jest.fn((path: string) =>
      Promise.resolve(
        path in sizes
          ? { size: sizes[path] ?? 0, thumbnailUrl: `https://t.test${path}` }
          : null,
      ),
    );
    const resolve: ChatMediaResolver = Object.assign(
      jest.fn((path: string) => Promise.resolve(`file://${path}`)),
      { describe: describeMedia },
    );
    return { resolve, describeMedia };
  }

  it("loads small and undescribed files at once", async () => {
    const { resolve } = describedResolver({ "/small.png": MEBIBYTE });
    const hook = media({
      paths: ["/small.png", "/saved.png"],
      resolve,
      scope: "s",
      active: true,
    });
    await flush();
    await flush();
    expect(stateOf(hook, "/small.png")).toEqual({
      status: "ready",
      uri: "file:///small.png",
    });
    expect(stateOf(hook, "/saved.png")).toEqual({
      status: "ready",
      uri: "file:///saved.png",
    });
    // Asking for a file that already shows reads nothing again.
    act(() => {
      hook.result.current.request("/small.png");
    });
    await flush();
    expect(resolve).toHaveBeenCalledTimes(2);
  });

  it("waits for a tap on a large file and loads it in every view that shows it", async () => {
    const { resolve } = describedResolver({ "/big.mov": 20 * MEBIBYTE });
    const first = media({
      paths: ["/big.mov"],
      resolve,
      scope: "s",
      active: true,
    });
    const second = media({
      paths: ["/big.mov"],
      resolve,
      scope: "s",
      active: true,
    });
    await flush();
    const preview = {
      size: 20 * MEBIBYTE,
      thumbnailUrl: "https://t.test/big.mov",
    };
    expect(stateOf(first, "/big.mov")).toEqual({ status: "tap", preview });
    act(() => {
      first.result.current.request("/big.mov");
    });
    expect(stateOf(second, "/big.mov")).toEqual({ status: "loading", preview });
    await flush();
    await flush();
    expect(stateOf(first, "/big.mov")).toEqual({
      status: "ready",
      uri: "file:///big.mov",
    });
    expect(stateOf(second, "/big.mov")).toEqual({
      status: "ready",
      uri: "file:///big.mov",
    });

    // The request is remembered: a later view loads the file at once.
    const later = media({
      paths: ["/big.mov"],
      resolve,
      scope: "s",
      active: true,
    });
    await flush();
    await flush();
    expect(stateOf(later, "/big.mov")).toEqual({
      status: "ready",
      uri: "file:///big.mov",
    });
  });

  it("never loads a file above the transfer limit", async () => {
    const { resolve } = describedResolver({
      "/huge.mov": FILE_TRANSFER_MAX_BYTES + 1,
    });
    const hook = media({
      paths: ["/huge.mov"],
      resolve,
      scope: "s",
      active: true,
    });
    await flush();
    expect(stateOf(hook, "/huge.mov")?.status).toBe("too_large");
    act(() => {
      hook.result.current.request("/huge.mov");
    });
    await flush();
    expect(stateOf(hook, "/huge.mov")?.status).toBe("too_large");
    expect(resolve).not.toHaveBeenCalled();
  });

  it("ignores requests without a description", () => {
    const { resolve } = controlledResolver();
    const hook = media({
      paths: ["/a.png"],
      resolve,
      scope: "s",
      active: true,
    });
    act(() => {
      hook.result.current.request("/a.png");
    });
    expect(resolve).toHaveBeenCalledTimes(1);
  });
});

describe("placeholderState", () => {
  const preview = { size: 10, thumbnailUrl: "" };

  it("shows the preview of files that wait or load after a tap", () => {
    expect(placeholderState({ status: "tap", preview })).toEqual({
      status: "tap",
      preview,
    });
    expect(placeholderState({ status: "too_large", preview })).toEqual({
      status: "too_large",
      preview,
    });
    expect(placeholderState({ status: "loading", preview })).toEqual({
      status: "loading",
      preview,
    });
  });

  it("shows no placeholder otherwise", () => {
    expect(placeholderState(undefined)).toBeNull();
    expect(placeholderState({ status: "loading" })).toBeNull();
    expect(placeholderState({ status: "failed" })).toBeNull();
    expect(placeholderState({ status: "ready", uri: "file:///a" })).toBeNull();
  });
});
