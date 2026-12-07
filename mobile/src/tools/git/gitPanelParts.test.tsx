import {
  fireEvent,
  render,
  renderHook,
  screen,
} from "@testing-library/react-native";
import type { GitSnapshot } from "@opencuria/chat-core/gitSnapshot";
import { present } from "../../platform/expectations.fixtures";
import { ThemeProvider } from "../../ui/theme";
import { createGitController } from "./gitController";
import { fakeClient } from "./gitPanel.fixtures";
import { useGitGraph, type GitListItem } from "./gitPanelModel";
import {
  GitListHeader,
  GitListRow,
  GitPlaceholder,
  type GitRowContext,
} from "./gitPanelParts";
import { gitChange, gitRepo } from "./gitRepo.fixtures";
import { useGitActions } from "./useGitActions";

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
jest.mock("../../components/WorkspaceFileIcon", () => ({
  WorkspaceFileIcon: () => null,
}));

const repo = gitRepo();
const staged = gitChange("src/a.ts", {
  staged: true,
  stagedKind: "M",
  unstaged: null,
});
const changed = gitChange("src/b.ts");

function rowContext(overrides: Partial<GitRowContext> = {}): GitRowContext {
  const controller = createGitController(fakeClient().client, "ws", jest.fn());
  const setBranchForm = jest.fn();
  const base = {
    controller,
    media: null,
    unstaged: [changed],
    repo,
    busy: false,
    isDetached: false,
    isUnborn: false,
    setDiff: jest.fn(),
    setBranchForm,
  };
  const actions = renderHook(() => useGitActions(base)).result.current;
  const graph = renderHook(() => useGitGraph(repo, null)).result.current;
  return {
    controller,
    repo,
    busy: false,
    listWidth: 360,
    changes: { staged: [staged], unstaged: [changed] },
    bulkPaths: ["src/b.ts"],
    open: { staged: true, unstaged: true },
    toggle: jest.fn(),
    graph,
    isDetached: false,
    isUnborn: false,
    actions,
    setFilter: jest.fn(),
    setBranchForm,
    ...overrides,
  };
}

function renderRow(item: GitListItem, context = rowContext()) {
  render(
    <ThemeProvider>
      <GitListRow item={item} context={context} />
    </ThemeProvider>,
  );
  return context;
}

describe("GitListRow", () => {
  it("offers unstaging all only on the staged group", () => {
    const context = renderRow({
      type: "changes-group",
      key: "g",
      side: "staged",
    });
    const unstageAll = jest
      .spyOn(context.controller, "unstageAll")
      .mockResolvedValue(true);
    fireEvent.press(screen.getByTestId("git-unstage-all"));
    expect(unstageAll).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("git-stage-all")).toBeNull();
    fireEvent.press(screen.getByTestId("git-staged-trigger"));
    expect(context.toggle).toHaveBeenCalledWith("staged");
  });

  it("stages all changes in bulk, and offers no bulk action without paths", () => {
    const context = renderRow({
      type: "changes-group",
      key: "g",
      side: "unstaged",
    });
    const stageAll = jest
      .spyOn(context.controller, "stageAll")
      .mockResolvedValue(true);
    fireEvent.press(screen.getByTestId("git-stage-all"));
    expect(stageAll).toHaveBeenCalledTimes(1);
    screen.unmount();
    renderRow(
      { type: "changes-group", key: "g", side: "unstaged" },
      rowContext({ bulkPaths: [] }),
    );
    expect(screen.queryByTestId("git-stage-all")).toBeNull();
  });

  it("stages a change and opens its diff", () => {
    const context = renderRow({
      type: "change",
      key: "u",
      side: "unstaged",
      change: changed,
    });
    const stage = jest
      .spyOn(context.controller, "stage")
      .mockResolvedValue(true);
    const open = jest.spyOn(context.actions, "openWorkingDiff");
    fireEvent.press(screen.getByTestId("git-stage-file"));
    expect(stage).toHaveBeenCalledWith("src/b.ts");
    fireEvent.press(screen.getByTestId("git-changed-file"));
    expect(open).toHaveBeenCalledWith(changed, "unstaged");
  });

  it("creates a branch at HEAD from the graph header", () => {
    const context = renderRow({ type: "graph-header", key: "h" });
    fireEvent.press(screen.getByTestId("git-create-branch"));
    expect(context.setBranchForm).toHaveBeenCalledWith({
      mode: "create",
      fromHash: "c2",
      baseLabel: "main",
    });
  });

  it("opens a commit's details and shows the empty notes", () => {
    const context = renderRow({
      type: "commit",
      key: "c",
      commit: present(repo.commits[1]),
      index: 1,
    });
    const open = jest
      .spyOn(context.controller, "openCommitDetails")
      .mockResolvedValue(undefined);
    fireEvent.press(screen.getByTestId("git-graph-row"));
    expect(open).toHaveBeenCalledWith("c2");
    screen.unmount();
    renderRow({ type: "empty", key: "e", text: "No changes" });
    expect(screen.getByText("No changes")).toBeTruthy();
    screen.unmount();
    renderRow({ type: "graph-empty", key: "ge", text: "No commits to show" });
    expect(screen.getByText("No commits to show")).toBeTruthy();
  });
});

describe("GitPlaceholder", () => {
  const state = (overrides: Partial<GitSnapshot>) => ({
    ...createGitController(fakeClient().client, "ws", jest.fn()).getSnapshot(),
    ...overrides,
  });

  function renderPlaceholder(snapshot: GitSnapshot) {
    const controller = createGitController(
      fakeClient().client,
      "ws",
      jest.fn(),
    );
    const refresh = jest.spyOn(controller, "refresh").mockResolvedValue(true);
    const tree = render(
      <ThemeProvider>
        <GitPlaceholder state={snapshot} controller={controller} />
      </ThemeProvider>,
    );
    return { refresh, tree };
  }

  it("waits while loading and says when there is no repository", () => {
    renderPlaceholder(state({ loading: true, loaded: false }));
    expect(screen.queryByTestId("git-empty")).toBeNull();
    screen.unmount();
    const { refresh } = renderPlaceholder(
      state({ loading: false, loaded: true }),
    );
    expect(screen.getByTestId("git-empty")).toHaveTextContent(
      "No git repositories found in this workspace.",
      { exact: false },
    );
    fireEvent.press(screen.getByTestId("git-retry"));
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("shows an error with retry and nothing once repositories exist", () => {
    renderPlaceholder(
      state({ loading: false, loaded: false, error: "Runner offline" }),
    );
    expect(screen.getByTestId("git-error")).toHaveTextContent(
      "Runner offline",
      {
        exact: false,
      },
    );
    expect(screen.getByText("Retry")).toBeTruthy();
    screen.unmount();
    const { tree } = renderPlaceholder(
      state({
        repos: [
          {
            id: "a",
            name: "a",
            path: "/a",
            currentBranch: null,
            headHash: null,
          },
        ],
      }),
    );
    expect(tree.toJSON()).toBeNull();
  });
});

describe("GitListHeader", () => {
  it("waits for the repository's details before the commit box", () => {
    const context = rowContext();
    const state = context.controller.getSnapshot();
    render(
      <ThemeProvider>
        <GitListHeader
          state={state}
          context={context}
          detailsPending
          loading={false}
          onRefresh={jest.fn()}
        />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("git-refresh")).toBeTruthy();
    expect(screen.queryByTestId("git-commit-message")).toBeNull();
    screen.rerender(
      <ThemeProvider>
        <GitListHeader
          state={state}
          context={context}
          detailsPending={false}
          loading={false}
          onRefresh={jest.fn()}
        />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("git-commit-message")).toBeTruthy();
  });
});
