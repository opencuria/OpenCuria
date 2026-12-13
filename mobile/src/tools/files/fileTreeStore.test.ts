import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FileTreeStore, type FileRequests } from "./fileTreeStore";

type Listing = Awaited<ReturnType<FileRequests["listFiles"]>>;

function listing(paths: [string, "file" | "directory"][]): Listing {
  return {
    workspace_id: "ws",
    request_id: "r",
    path: "/workspace",
    entries: paths.map(([path, type]) => ({
      path,
      name: path.split("/").pop() ?? path,
      type,
      size: 0,
    })),
  };
}

function files(): {
  [K in keyof FileRequests]: ReturnType<typeof vi.fn<FileRequests[K]>>;
} {
  return {
    listFiles: vi.fn<FileRequests["listFiles"]>((_id, path) =>
      Promise.resolve(
        path === "/workspace"
          ? listing([
              ["/workspace/src", "directory"],
              ["/workspace/README.md", "file"],
            ])
          : listing([["/workspace/src/index.ts", "file"]]),
      ),
    ),
    findFiles: vi.fn<FileRequests["findFiles"]>((_id, query) =>
      Promise.resolve({
        workspace_id: "ws",
        request_id: "r",
        query,
        paths: ["/workspace/src/index.ts"],
        truncated: true,
      }),
    ),
  };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("FileTreeStore", () => {
  it("lists each directory once and reveals a selected file", async () => {
    const requests = files();
    const tree = new FileTreeStore(requests, "ws");
    tree.loadDirectory("");
    tree.loadDirectory("");
    await vi.runAllTimersAsync();
    expect(requests.listFiles).toHaveBeenCalledTimes(1);
    expect(tree.getSnapshot().listings.get("")).toEqual([
      { path: "src", kind: "directory" },
      { path: "README.md", kind: "file" },
    ]);

    tree.select("src/lib/index.ts");
    expect(tree.getSnapshot()).toMatchObject({
      selected: "src/lib/index.ts",
      expanded: new Set(["src", "src/lib"]),
    });
  });

  it("keeps a listing error until a retry succeeds", async () => {
    const requests = files();
    requests.listFiles.mockRejectedValueOnce(new Error("Runner offline"));
    const tree = new FileTreeStore(requests, "ws");
    tree.loadDirectory("");
    await vi.runAllTimersAsync();
    expect(tree.getSnapshot().errors.get("")).toBe("Runner offline");
    tree.loadDirectory("");
    await vi.runAllTimersAsync();
    expect(tree.getSnapshot().errors.size).toBe(0);
    expect(tree.getSnapshot().loading.size).toBe(0);
  });

  it("refreshes the root and expanded directories, dropping older answers", async () => {
    const requests = files();
    const tree = new FileTreeStore(requests, "ws");
    tree.setExpanded(() => new Set(["src"]));
    tree.refresh();
    expect(tree.getSnapshot().refreshing).toBe(true);
    await vi.runAllTimersAsync();
    expect(tree.getSnapshot()).toMatchObject({ refreshing: false });
    expect([...tree.getSnapshot().listings.keys()]).toEqual(["", "src"]);
  });

  it("searches after a pause and cancels a search typed over", async () => {
    const requests = files();
    const tree = new FileTreeStore(requests, "ws");
    const cancel = tree.search("ind");
    cancel();
    tree.search("index");
    await vi.runAllTimersAsync();
    expect(requests.findFiles).toHaveBeenCalledTimes(1);
    expect(tree.getSnapshot().search).toEqual({
      query: "index",
      paths: ["src/index.ts"],
      truncated: true,
      error: null,
    });
    tree.clearSearch();
    expect(tree.getSnapshot().search).toBeNull();
  });
});
