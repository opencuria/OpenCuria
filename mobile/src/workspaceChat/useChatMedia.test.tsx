import { renderHook } from "@testing-library/react-native";
import { createClient } from "@opencuria/client/client";
import { useChatMedia } from "./useChatMedia";

/** The workspace's media cache: answers and failures per path. */
interface MockCache {
  workspaceId: string;
  pinned: Map<string, string>;
  disposed: boolean;
}
const mockCaches: MockCache[] = [];
jest.mock("../platform/media", () => ({
  MediaCache: class {
    readonly state: MockCache;
    constructor(_client: unknown, workspaceId: string) {
      this.state = { workspaceId, pinned: new Map(), disposed: false };
      mockCaches.push(this.state);
    }
    resolvePinned(path: string) {
      const uri = this.state.pinned.get(path);
      return uri
        ? Promise.resolve({ uri, release: () => undefined })
        : Promise.reject(new Error("Workspace is stopped"));
    }
    describe(path: string) {
      return this.state.pinned.has(path)
        ? Promise.resolve({ path, size: 10 })
        : Promise.reject(new Error("Workspace is stopped"));
    }
    dispose() {
      this.state.disposed = true;
      return Promise.resolve();
    }
  },
}));
const mockClearPicked = jest.fn();
jest.mock("../platform/pickers", () => ({
  clearPickedPhotoCache: () => {
    mockClearPicked();
  },
}));

const client = createClient({
  apiBaseUrl: "https://oc.test/api/v1",
  wsBaseUrl: "https://oc.test",
  getAccessToken: () => "access",
  getRefreshToken: () => "refresh",
  setTokens: jest.fn(),
  getOrganizationId: () => "org",
  onAuthenticationExpired: jest.fn(),
  fetch: () => Promise.reject(new Error("No requests in this test.")),
});

/** Copies saved with chats on this device, per session and path. */
function savedAccount(copies: Record<string, string> = {}) {
  return {
    media: jest.fn((sessionId: string, path: string) => {
      const uri = copies[`${sessionId}:${path}`];
      return uri ? Promise.resolve(uri) : Promise.reject(new Error("missing"));
    }),
    saveMedia: jest.fn(() => Promise.resolve()),
  };
}

interface Props {
  workspaceId: string | null;
  offline: boolean;
  activeSessionId: string | null;
  saved: ReturnType<typeof savedAccount> | null;
}

function chatMedia(overrides: Partial<Props> = {}) {
  const disposers = new Set<() => void>();
  const registerResource = (dispose: () => void) => {
    disposers.add(dispose);
    return () => disposers.delete(dispose);
  };
  const hook = renderHook(
    (props: Props) =>
      useChatMedia({
        client,
        organizationId: "org",
        registerResource,
        ...props,
      }),
    {
      initialProps: {
        workspaceId: "w1",
        offline: false,
        activeSessionId: "s1",
        saved: savedAccount(),
        ...overrides,
      },
    },
  );
  const cache = () => {
    const last = mockCaches.at(-1);
    if (!last) throw new Error("No cache was created.");
    return last;
  };
  return { hook, cache, disposers };
}

beforeEach(() => {
  mockCaches.length = 0;
  mockClearPicked.mockClear();
});

describe("useChatMedia", () => {
  it("loads pictures from the workspace and saves them with the chat", async () => {
    const saved = savedAccount();
    const { hook, cache } = chatMedia({ saved });
    cache().pinned.set("/a.png", "file:///cache/a.png");
    await expect(hook.result.current.resolveMedia("/a.png")).resolves.toEqual(
      expect.objectContaining({ uri: "file:///cache/a.png" }),
    );
    expect(saved.saveMedia).toHaveBeenCalledWith(
      "s1",
      "/a.png",
      "file:///cache/a.png",
    );
    expect(hook.result.current.media).not.toBeNull();
  });

  it("shows the saved copy while the workspace cannot answer", async () => {
    const saved = savedAccount({ "s1:/a.png": "file:///saved/a.png" });
    const { hook } = chatMedia({ saved });
    await expect(hook.result.current.resolveMedia("/a.png")).resolves.toBe(
      "file:///saved/a.png",
    );
    await expect(hook.result.current.resolveMedia("/b.png")).rejects.toThrow(
      "Workspace is stopped",
    );
    // A known picture's size needs no answer; an unknown one fails.
    await expect(
      hook.result.current.resolveMedia.describe?.("/a.png"),
    ).resolves.toBeNull();
    await expect(
      hook.result.current.resolveMedia.describe?.("/b.png"),
    ).rejects.toThrow("Workspace is stopped");
  });

  it("offline shows only saved copies, and never retries a missing one", async () => {
    const saved = savedAccount({ "s1:/a.png": "file:///saved/a.png" });
    const { hook } = chatMedia({ saved, offline: true });
    await expect(hook.result.current.resolveMedia("/a.png")).resolves.toBe(
      "file:///saved/a.png",
    );
    await expect(
      hook.result.current.resolveMedia("/b.png"),
    ).rejects.toMatchObject({
      message: "This picture is not saved on this device.",
      retryable: false,
    });
    await expect(
      hook.result.current.resolveMedia.describe?.("/b.png"),
    ).resolves.toBeNull();
  });

  it("reads the chat shown when it resolves, not when it was made", async () => {
    const saved = savedAccount({ "s2:/a.png": "file:///saved/s2.png" });
    const { hook } = chatMedia({ saved, offline: true });
    const { resolveMedia } = hook.result.current;
    hook.rerender({
      workspaceId: "w1",
      offline: true,
      activeSessionId: "s2",
      saved,
    });
    expect(hook.result.current.resolveMedia).toBe(resolveMedia);
    await expect(resolveMedia("/a.png")).resolves.toBe("file:///saved/s2.png");
  });

  it("neither saves nor reads copies without a chat shown", async () => {
    const saved = savedAccount({ "null:/a.png": "file:///saved/a.png" });
    const { hook, cache } = chatMedia({ saved, activeSessionId: null });
    cache().pinned.set("/a.png", "file:///cache/a.png");
    await hook.result.current.resolveMedia("/a.png");
    expect(saved.saveMedia).not.toHaveBeenCalled();
    hook.rerender({
      workspaceId: "w1",
      offline: true,
      activeSessionId: null,
      saved,
    });
    await expect(hook.result.current.resolveMedia("/a.png")).rejects.toThrow(
      "This picture is not saved on this device.",
    );
    expect(saved.media).not.toHaveBeenCalled();
  });

  it("has no cache without a workspace", async () => {
    const { hook } = chatMedia({ workspaceId: null, saved: null });
    expect(hook.result.current.media).toBeNull();
    await expect(hook.result.current.resolveMedia("/a.png")).rejects.toThrow(
      "No workspace selected",
    );
    await expect(
      hook.result.current.resolveMedia.describe?.("/a.png"),
    ).rejects.toThrow("No workspace selected");
  });

  it("disposes the cache with another workspace, the session or an unmount", () => {
    const { hook, cache, disposers } = chatMedia();
    const first = cache();
    hook.rerender({
      workspaceId: "w2",
      offline: false,
      activeSessionId: null,
      saved: null,
    });
    expect(first.disposed).toBe(true);
    expect(mockClearPicked).toHaveBeenCalledTimes(1);
    const second = cache();
    expect(second.workspaceId).toBe("w2");
    for (const dispose of disposers) dispose();
    expect(second.disposed).toBe(true);
    hook.unmount();
    expect(disposers.size).toBe(0);
  });
});
