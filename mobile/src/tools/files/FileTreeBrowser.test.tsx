import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { FileTreeBrowser } from "./FileTreeBrowser";
import type { FileTreeEntries } from "./useFileTreeEntries";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

function entries(overrides: Partial<FileTreeEntries> = {}): FileTreeEntries {
  return {
    entries: [
      { path: "src", kind: "directory" },
      { path: "src/index.ts", kind: "file" },
      { path: "README.md", kind: "file" },
    ],
    expandedPaths: new Set(),
    setExpandedPaths: jest.fn(),
    loadingDirectories: new Set(),
    loadDirectory: jest.fn(),
    error: null,
    isPending: false,
    isRefreshing: false,
    refresh: jest.fn(),
    searchResultPaths: null,
    searchTruncated: false,
    selectedPath: null,
    selectPath: jest.fn(),
    ...overrides,
  };
}

function renderTree(tree: FileTreeEntries, searchQuery = "") {
  const onSelectFile = jest.fn();
  render(
    <ThemeProvider>
      <FileTreeBrowser
        tree={tree}
        searchQuery={searchQuery}
        bottomInset={0}
        onSelectFile={onSelectFile}
      />
    </ThemeProvider>,
  );
  return onSelectFile;
}

const row = (path: string) => screen.getByRole("button", { name: path });

describe("FileTreeBrowser", () => {
  it("shows collapsed folders and opens files", () => {
    const onSelectFile = renderTree(entries());
    expect(row("src")).toHaveProp("accessibilityState", {
      selected: false,
      expanded: false,
    });
    expect(screen.queryByRole("button", { name: "src/index.ts" })).toBeNull();
    fireEvent.press(row("README.md"));
    expect(onSelectFile).toHaveBeenCalledWith("README.md");
  });

  it("expands a folder, listing it, and collapses it again", () => {
    const tree = entries();
    renderTree(tree);
    fireEvent.press(row("src"));
    expect(tree.loadDirectory).toHaveBeenCalledWith("src");
    const update = jest.mocked(tree.setExpandedPaths).mock.calls[0]?.[0];
    expect([...(update?.(new Set()) ?? [])]).toEqual(["src"]);
    expect([...(update?.(new Set(["src"])) ?? [])]).toEqual([]);
  });

  it("lists expanded folders and marks the selected file", () => {
    const tree = entries({
      expandedPaths: new Set(["src"]),
      loadingDirectories: new Set(["src"]),
      selectedPath: "src/index.ts",
    });
    renderTree(tree);
    expect(tree.loadDirectory).toHaveBeenCalledWith("src");
    expect(row("src/index.ts")).toHaveProp("accessibilityState", {
      selected: true,
      expanded: undefined,
    });
    expect(screen.getByLabelText("Loading src")).toBeTruthy();
  });

  it("selects files only, never folders", () => {
    renderTree(entries({ selectedPath: "src" }));
    expect(row("src")).toHaveProp("accessibilityState", {
      selected: false,
      expanded: false,
    });
  });

  it("shows search matches inside open folders without listing them", () => {
    const tree = entries({
      entries: [{ path: "src/index.ts", kind: "file" }],
      searchResultPaths: new Set(["src/index.ts"]),
      searchTruncated: true,
      expandedPaths: new Set(["src"]),
    });
    renderTree(tree, "index");
    expect(row("src/index.ts")).toBeTruthy();
    expect(tree.loadDirectory).not.toHaveBeenCalled();
    expect(
      screen.getByText(
        "More search results available. Refine your search to see them.",
      ),
    ).toBeTruthy();
  });

  it("explains an empty tree, a fruitless search and a failure with retry", () => {
    renderTree(entries({ entries: [] }));
    expect(screen.getByText("The workspace is empty.")).toBeTruthy();
    screen.unmount();
    renderTree(entries({ entries: [] }), "zzz");
    expect(screen.getByText("Try a different search.")).toBeTruthy();
    screen.unmount();
    const failed = entries({ entries: [], error: "Runner offline" });
    renderTree(failed);
    expect(screen.getByText("Files unavailable")).toBeTruthy();
    expect(screen.getAllByText("Runner offline")).toHaveLength(1);
    fireEvent.press(screen.getByTestId("files-retry"));
    expect(failed.refresh).toHaveBeenCalledTimes(1);
  });

  it("keeps partial results under a listing error and waits while pending", () => {
    renderTree(entries({ error: "src: permission denied" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "src: permission denied",
    );
    expect(row("README.md")).toBeTruthy();
    screen.unmount();
    renderTree(entries({ entries: [], isPending: true }));
    expect(screen.queryByText("No files found")).toBeNull();
  });

  it("refreshes on pull", () => {
    const tree = entries();
    renderTree(tree);
    const list = screen.getByTestId("files-tree");
    act(() => {
      (
        list.props as { refreshControl: { props: { onRefresh: () => void } } }
      ).refreshControl.props.onRefresh();
    });
    expect(tree.refresh).toHaveBeenCalledTimes(1);
  });
});
