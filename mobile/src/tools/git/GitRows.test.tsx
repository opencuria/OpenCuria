import { fireEvent, render, screen } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import type { GitRefGroup } from "@opencuria/chat-core/gitRefGroups";
import type { GitCommit } from "@opencuria/chat-core/gitTypes";
import { ThemeProvider } from "../../ui/theme";
import { ChangeRow, CommitRow } from "./GitRows";
import { gitChange, gitCommit } from "./gitRepo.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-svg", () =>
  jest
    .requireActual<
      typeof import("../../ui/testing.fixtures")
    >("../../ui/testing.fixtures")
    .svgShapes(),
);
jest.mock("expo-clipboard", () => ({
  setStringAsync: jest.fn(() => Promise.resolve(true)),
}));
jest.mock("../../components/WorkspaceFileIcon", () => ({
  WorkspaceFileIcon: () => null,
}));

function renderChange(
  side: "staged" | "unstaged",
  change = gitChange("src/app/main.ts"),
  busy = false,
) {
  const handlers = {
    onOpen: jest.fn(),
    onStage: jest.fn(),
    onUnstage: jest.fn(),
    onDiscard: jest.fn(),
  };
  render(
    <ThemeProvider>
      <ChangeRow
        change={change}
        side={side}
        width={360}
        busy={busy}
        {...handlers}
      />
    </ThemeProvider>,
  );
  return handlers;
}

/** Opens the context menu of the row labelled `label`; its action titles. */
function menuOf(label: string): string[] {
  fireEvent.press(screen.getByRole("button", { name: `Actions for ${label}` }));
  return screen
    .getAllByRole("button")
    .map((button) => String(button.props["accessibilityLabel"]));
}

describe("ChangeRow", () => {
  it("opens the diff and stages or discards a working change", () => {
    const handlers = renderChange("unstaged");
    const row = screen.getByTestId("git-changed-file");
    expect(row).toHaveProp("accessibilityLabel", "src/app/main.ts, Modified");
    expect(screen.getByText("main.ts", { exact: false })).toBeTruthy();
    expect(screen.getByText("src/app", { exact: false })).toBeTruthy();
    fireEvent.press(row);
    fireEvent.press(screen.getByTestId("git-stage-file"));
    fireEvent.press(screen.getByTestId("git-discard-file"));
    expect(handlers.onOpen).toHaveBeenCalledTimes(1);
    expect(handlers.onStage).toHaveBeenCalledTimes(1);
    expect(handlers.onDiscard).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("git-unstage-file")).toBeNull();
  });

  it("unstages a staged change and offers the same in its menu", () => {
    const handlers = renderChange("staged");
    fireEvent.press(screen.getByTestId("git-unstage-file"));
    expect(handlers.onUnstage).toHaveBeenCalledTimes(1);
    expect(menuOf("src/app/main.ts")).toEqual(
      expect.arrayContaining(["Open Changes", "Unstage Changes", "Copy Path"]),
    );
    expect(screen.queryByRole("button", { name: "Stage Changes" })).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Copy Path" }));
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith("src/app/main.ts");
  });

  it("leaves a conflict without stage and discard", () => {
    renderChange(
      "unstaged",
      gitChange("a.ts", { conflict: "UU", status: "U" }),
    );
    expect(screen.queryByTestId("git-stage-file")).toBeNull();
    expect(screen.queryByTestId("git-discard-file")).toBeNull();
    const menu = menuOf("a.ts");
    expect(menu).not.toContain("Stage Changes");
    expect(menu).toContain("Open Changes");
  });

  it("disables the inline actions while busy", () => {
    renderChange("unstaged", gitChange("a.ts"), true);
    expect(screen.getByTestId("git-stage-file")).toBeDisabled();
    expect(screen.getByTestId("git-discard-file")).toBeDisabled();
  });
});

describe("CommitRow", () => {
  const main: GitRefGroup = {
    key: "local:main",
    local: { name: "main", current: true },
    remotes: [{ remote: "origin", full: "origin/main" }],
    isHead: false,
  };
  const head: GitRefGroup = {
    key: "head:HEAD",
    local: { name: "HEAD", current: true },
    remotes: [],
    isHead: true,
  };

  function renderCommit(commit: GitCommit, groups: GitRefGroup[] = []) {
    const props = {
      onPress: jest.fn(),
      onAction: jest.fn(),
      onBranchAction: jest.fn(),
      branchActions: jest.fn(() => [
        { id: "checkout:main", title: "Checkout" },
      ]),
    };
    render(
      <ThemeProvider>
        <CommitRow
          commit={commit}
          graph={undefined}
          graphWidth={40}
          width={360}
          groups={groups}
          isHead={false}
          actions={[{ id: "copy-hash", title: "Copy Commit Hash" }]}
          {...props}
        />
      </ThemeProvider>,
    );
    return props;
  }

  it("shows the message with branch badges that open their own menu", () => {
    const props = renderCommit(gitCommit("c2", [], "Fix tests"), [head, main]);
    expect(screen.getByText("Fix tests")).toBeTruthy();
    expect(screen.getByText("origin")).toBeTruthy();
    expect(props.branchActions).toHaveBeenCalledTimes(1);
    expect(props.branchActions).toHaveBeenCalledWith(main);
    fireEvent.press(screen.getByRole("button", { name: "main" }));
    fireEvent.press(screen.getByRole("button", { name: "Checkout" }));
    expect(props.onBranchAction).toHaveBeenCalledWith("checkout:main");
  });

  it("opens the commit and its menu", () => {
    const props = renderCommit(gitCommit("c2", [], "Fix tests"));
    const row = screen.getByTestId("git-graph-row");
    expect(String(row.props["accessibilityLabel"])).toMatch(
      /^Fix tests, Ada, /,
    );
    fireEvent.press(row);
    expect(props.onPress).toHaveBeenCalledTimes(1);
    fireEvent.press(screen.getByRole("button", { name: "Actions for c2" }));
    fireEvent.press(screen.getByRole("button", { name: "Copy Commit Hash" }));
    expect(props.onAction).toHaveBeenCalledWith("copy-hash");
  });

  it("marks a stash by its index", () => {
    renderCommit({
      ...gitCommit("s1", ["c2"], "WIP on main"),
      stash: {
        selector: "stash@{2}",
        hash: "s1",
        baseHash: "c2",
        message: "WIP on main",
        author: "Ada",
        authorEmail: "ada@example.com",
        timestamp: "2026-11-03T10:00:00Z",
      },
    });
    expect(screen.getByText("@{2}")).toBeTruthy();
  });
});
