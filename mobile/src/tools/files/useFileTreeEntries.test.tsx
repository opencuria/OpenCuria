import { act, renderHook } from "@testing-library/react-native";
import type { FileRequests } from "./fileTreeStore";
import { useFileTreeEntries } from "./useFileTreeEntries";

type ListFiles = FileRequests["listFiles"];
type FindFiles = FileRequests["findFiles"];

/** A workspace with `src/` (holding index.ts) and README.md. */
function requests() {
  const entry = (path: string, type: "file" | "directory") => ({
    path: `/workspace/${path}`,
    name: path.split("/").pop() ?? path,
    type,
    size: 0,
  });
  const listFiles = jest.fn<ReturnType<ListFiles>, Parameters<ListFiles>>(
    (_id, path) =>
      Promise.resolve({
        workspace_id: "ws",
        request_id: "r",
        path,
        entries:
          path === "/workspace"
            ? [entry("src", "directory"), entry("README.md", "file")]
            : [entry("src/index.ts", "file")],
      }),
  );
  const findFiles = jest.fn<ReturnType<FindFiles>, Parameters<FindFiles>>(
    (_id, query) =>
      Promise.resolve({
        workspace_id: "ws",
        request_id: "r",
        query,
        paths: ["/workspace/src/index.ts"],
        truncated: true,
      }),
  );
  return { listFiles, findFiles };
}

interface Props {
  workspaceId: string;
  searchQuery: string;
  enabled: boolean;
}

function renderTree(files = requests(), initial: Partial<Props> = {}) {
  const client = { files };
  return {
    files,
    ...renderHook((props: Props) => useFileTreeEntries({ client, ...props }), {
      initialProps: {
        workspaceId: "ws",
        searchQuery: "",
        enabled: true,
        ...initial,
      },
    }),
  };
}

async function settle() {
  await act(async () => {
    await jest.runOnlyPendingTimersAsync();
  });
}

beforeEach(() => {
  jest.useFakeTimers();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("useFileTreeEntries", () => {
  it("lists the root once enabled and each directory when loaded", async () => {
    const { result, files, rerender } = renderTree(requests(), {
      enabled: false,
    });
    await settle();
    expect(files.listFiles).not.toHaveBeenCalled();
    expect(result.current.isPending).toBe(true);
    rerender({ workspaceId: "ws", searchQuery: "", enabled: true });
    await settle();
    expect(result.current.isPending).toBe(false);
    expect(result.current.entries.map((entry) => entry.path)).toEqual([
      "src",
      "README.md",
    ]);
    act(() => {
      result.current.loadDirectory("src");
    });
    await settle();
    expect(files.listFiles).toHaveBeenLastCalledWith("ws", "/workspace/src");
    expect(result.current.entries.map((entry) => entry.path)).toContain(
      "src/index.ts",
    );
  });

  it("shows search matches with their result paths while a query is typed", async () => {
    const { result, files, rerender } = renderTree();
    await settle();
    rerender({ workspaceId: "ws", searchQuery: "  index ", enabled: true });
    expect(result.current.isPending).toBe(true);
    await settle();
    expect(files.findFiles).toHaveBeenCalledWith("ws", "index");
    expect(result.current).toMatchObject({
      entries: [{ path: "src/index.ts", kind: "file" }],
      isPending: false,
      searchTruncated: true,
      error: null,
    });
    expect([...(result.current.searchResultPaths ?? [])]).toEqual([
      "src/index.ts",
    ]);
    rerender({ workspaceId: "ws", searchQuery: "", enabled: true });
    expect(result.current.searchResultPaths).toBeNull();
    expect(result.current.searchTruncated).toBe(false);
    expect(result.current.entries.map((entry) => entry.path)).toEqual([
      "src",
      "README.md",
    ]);
  });

  it("reports the root's listing error first and a failed search", async () => {
    const files = requests();
    files.listFiles.mockRejectedValue(new Error("Runner offline"));
    files.findFiles.mockResolvedValue({
      workspace_id: "ws",
      request_id: "r",
      query: "x",
      paths: [],
      truncated: false,
      error: "Search unavailable",
    });
    const { result, rerender } = renderTree(files);
    await settle();
    expect(result.current).toMatchObject({
      error: "Runner offline",
      isPending: false,
    });
    rerender({ workspaceId: "ws", searchQuery: "x", enabled: true });
    await settle();
    expect(result.current.error).toBe("Search unavailable");
  });

  it("names the root's listing error before a folder's", async () => {
    const files = requests();
    const { result } = renderTree(files);
    await settle();
    files.listFiles.mockRejectedValueOnce(new Error("src: denied"));
    act(() => {
      result.current.loadDirectory("src");
    });
    await settle();
    expect(result.current.error).toBe("src: denied");
    files.listFiles.mockRejectedValue(new Error("Runner offline"));
    act(() => {
      result.current.loadDirectory("", true);
    });
    await settle();
    expect(result.current.error).toBe("Runner offline");
  });

  it("starts over for another workspace and selects paths", async () => {
    const { result, files, rerender } = renderTree();
    await settle();
    act(() => {
      result.current.selectPath("src/index.ts");
    });
    expect(result.current.selectedPath).toBe("src/index.ts");
    expect(result.current.expandedPaths.has("src")).toBe(true);
    rerender({ workspaceId: "ws-2", searchQuery: "", enabled: true });
    expect(result.current.selectedPath).toBeNull();
    await settle();
    expect(files.listFiles).toHaveBeenLastCalledWith("ws-2", "/workspace");
  });
});
