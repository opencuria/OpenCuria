import { fireEvent, render, screen } from "@testing-library/react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { ThemeProvider } from "../../ui/theme";
import { FilesPanel } from "./FilesPanel";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
// The viewer has its own tests; here it only shows which file is open.
jest.mock("./FileViewerSheet", () => {
  const { Text: MockText } =
    jest.requireActual<typeof import("react-native")>("react-native");
  return {
    FileViewerSheet: ({
      file,
      onClose,
    }: {
      file: string | null;
      onClose: () => void;
    }) =>
      file ? (
        <MockText testID="viewer" onPress={onClose}>
          {file}
        </MockText>
      ) : null,
  };
});

const mockTree = {
  entries: [{ path: "README.md", kind: "file" }],
  selectPath: jest.fn(),
};
const mockUseFileTreeEntries = jest.fn<undefined, [unknown]>();
jest.mock("./useFileTreeEntries", () => ({
  useFileTreeEntries: (options: unknown) => {
    mockUseFileTreeEntries(options);
    return {
      ...mockTree,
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
    };
  },
}));

const client = { files: {} } as OpenCuriaClient;

function renderPanel(active = true) {
  const element = (on: boolean) => (
    <ThemeProvider>
      <FilesPanel
        client={client}
        workspaceId="ws"
        workspaceName="demo"
        active={on}
        media={null}
        bottomInset={0}
      />
    </ThemeProvider>
  );
  const tree = render(element(active));
  return {
    rerender: (on: boolean) => {
      tree.rerender(element(on));
    },
  };
}

/** The options of the last tree request. */
function lastOptions() {
  return mockUseFileTreeEntries.mock.calls.at(-1)?.[0] as {
    searchQuery: string;
    enabled: boolean;
  };
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe("FilesPanel", () => {
  it("loads the tree once first shown and keeps it loaded", () => {
    const { rerender } = renderPanel(false);
    expect(lastOptions().enabled).toBe(false);
    rerender(true);
    expect(lastOptions().enabled).toBe(true);
    rerender(false);
    expect(lastOptions().enabled).toBe(true);
  });

  it("searches as typed and clears the search", () => {
    renderPanel();
    expect(
      screen.queryByRole("button", { name: "Clear file search" }),
    ).toBeNull();
    fireEvent.changeText(screen.getByTestId("files-search"), "read");
    expect(lastOptions().searchQuery).toBe("read");
    fireEvent.press(screen.getByRole("button", { name: "Clear file search" }));
    expect(lastOptions().searchQuery).toBe("");
  });

  it("opens a file in the viewer by its workspace path and closes it", () => {
    renderPanel();
    fireEvent.press(screen.getByRole("button", { name: "README.md" }));
    expect(mockTree.selectPath).toHaveBeenCalledWith("README.md");
    expect(screen.getByTestId("viewer")).toHaveTextContent(
      "/workspace/README.md",
    );
    fireEvent.press(screen.getByTestId("viewer"));
    expect(screen.queryByTestId("viewer")).toBeNull();
  });
});
