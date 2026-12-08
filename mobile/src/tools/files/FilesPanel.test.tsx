import { fireEvent, render, screen } from "@testing-library/react-native";
import { createClient } from "@opencuria/client/client";
import { ThemeProvider } from "../../ui/theme";
import { FilesPanel } from "./FilesPanel";
import type { useFileTreeEntries } from "./useFileTreeEntries";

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
type TreeOptions = Parameters<typeof useFileTreeEntries>[0];
const mockUseFileTreeEntries = jest.fn<undefined, [TreeOptions]>();
jest.mock("./useFileTreeEntries", () => ({
  useFileTreeEntries: (options: TreeOptions) => {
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

// The tree and the viewer are stand-ins: the panel only hands the client on.
const client = createClient({
  apiBaseUrl: "https://files.test/api/v1",
  wsBaseUrl: "https://files.test",
  getAccessToken: () => null,
  getRefreshToken: () => null,
  setTokens: jest.fn(),
  getOrganizationId: () => null,
  onAuthenticationExpired: jest.fn(),
  fetch: () => Promise.reject(new Error("The panel asks the server nothing.")),
});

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
function lastOptions(): TreeOptions {
  const options = mockUseFileTreeEntries.mock.calls.at(-1)?.[0];
  if (!options) throw new Error("The tree was never asked for.");
  return options;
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
