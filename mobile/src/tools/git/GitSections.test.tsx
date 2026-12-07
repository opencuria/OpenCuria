import { fireEvent, render, screen } from "@testing-library/react-native";
import type { GitSnapshot } from "@opencuria/chat-core/gitSnapshot";
import { ThemeProvider } from "../../ui/theme";
import { createGitController } from "./gitController";
import { fakeClient } from "./gitPanel.fixtures";
import { gitRepo } from "./gitRepo.fixtures";
import { ChangesGroupRow, GraphHeader, RepositoryRow } from "./GitSections";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

function wrap(element: React.JSX.Element) {
  render(<ThemeProvider>{element}</ThemeProvider>);
}

/** The loaded state of a workspace with one repository. */
async function loadedState(): Promise<GitSnapshot> {
  const controller = createGitController(fakeClient().client, "ws", jest.fn());
  await controller.refresh({ withDetails: false });
  const state = controller.getSnapshot();
  controller.dispose();
  return state;
}

describe("ChangesGroupRow", () => {
  it("names the group with its count and toggles it", () => {
    const onToggle = jest.fn();
    wrap(
      <ChangesGroupRow
        isStaged
        open={false}
        count={3}
        busy={false}
        onToggle={onToggle}
      />,
    );
    const trigger = screen.getByTestId("git-staged-trigger");
    expect(trigger).toHaveProp("accessibilityLabel", "Staged Changes, 3");
    expect(trigger).toHaveProp("accessibilityState", { expanded: false });
    fireEvent.press(trigger);
    expect(onToggle).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("git-unstage-all")).toBeNull();
  });

  it("offers the bulk actions it is given, disabled while busy", () => {
    const actions = {
      onUnstageAll: jest.fn(),
      onDiscardAll: jest.fn(),
      onStageAll: jest.fn(),
    };
    wrap(
      <ChangesGroupRow
        isStaged={false}
        open
        count={2}
        busy={false}
        onToggle={jest.fn()}
        {...actions}
      />,
    );
    expect(screen.getByTestId("git-changes-trigger")).toHaveProp(
      "accessibilityLabel",
      "Changes, 2",
    );
    fireEvent.press(screen.getByTestId("git-unstage-all"));
    fireEvent.press(screen.getByTestId("git-discard-all"));
    fireEvent.press(screen.getByTestId("git-stage-all"));
    expect(actions.onUnstageAll).toHaveBeenCalledTimes(1);
    expect(actions.onDiscardAll).toHaveBeenCalledTimes(1);
    expect(actions.onStageAll).toHaveBeenCalledTimes(1);
    screen.unmount();
    wrap(
      <ChangesGroupRow
        isStaged={false}
        open
        count={2}
        busy
        onToggle={jest.fn()}
        {...actions}
      />,
    );
    expect(screen.getByTestId("git-stage-all")).toBeDisabled();
  });

  it("hides the bulk actions it is not given", () => {
    wrap(
      <ChangesGroupRow
        isStaged={false}
        open
        count={1}
        busy={false}
        onToggle={jest.fn()}
        onStageAll={jest.fn()}
      />,
    );
    expect(screen.getByTestId("git-stage-all")).toBeTruthy();
    expect(screen.queryByTestId("git-discard-all")).toBeNull();
    expect(screen.queryByTestId("git-unstage-all")).toBeNull();
  });
});

describe("GraphHeader", () => {
  it("filters the graph by branch and creates a branch", () => {
    const onFilter = jest.fn();
    const onCreateBranch = jest.fn();
    wrap(
      <GraphHeader
        repo={gitRepo()}
        activeFilter="feature"
        onFilter={onFilter}
        createDisabled={false}
        onCreateBranch={onCreateBranch}
      />,
    );
    expect(screen.getByText("feature")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Show branch" }));
    fireEvent.press(screen.getByRole("button", { name: "All branches" }));
    expect(onFilter).toHaveBeenLastCalledWith(null);
    fireEvent.press(screen.getByRole("button", { name: "Show branch" }));
    fireEvent.press(screen.getByRole("button", { name: "main" }));
    expect(onFilter).toHaveBeenLastCalledWith("main");
    fireEvent.press(screen.getByTestId("git-create-branch"));
    expect(onCreateBranch).toHaveBeenCalledTimes(1);
  });

  it("shows all branches without a filter and disables creating", () => {
    wrap(
      <GraphHeader
        repo={null}
        activeFilter={null}
        onFilter={jest.fn()}
        createDisabled
        onCreateBranch={jest.fn()}
      />,
    );
    expect(screen.getByText("All branches")).toBeTruthy();
    expect(screen.getByTestId("git-create-branch")).toBeDisabled();
  });
});

describe("RepositoryRow", () => {
  it("names the repository and branch, counts commits and refreshes", async () => {
    const state = await loadedState();
    const onRefresh = jest.fn();
    const onSelectRepo = jest.fn();
    wrap(
      <RepositoryRow
        state={state}
        repo={gitRepo()}
        ahead={1}
        behind={3}
        loading={false}
        onSelectRepo={onSelectRepo}
        onRefresh={onRefresh}
      />,
    );
    expect(screen.getByLabelText("Repository app, branch main")).toBeTruthy();
    expect(screen.getByTestId("git-ahead")).toHaveProp(
      "accessibilityLabel",
      "1 commit to push",
    );
    expect(screen.getByTestId("git-behind")).toHaveProp(
      "accessibilityLabel",
      "3 commits to pull",
    );
    fireEvent.press(screen.getByTestId("git-refresh"));
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it("shows a detached HEAD, hides empty counters and the running operation", async () => {
    const state = { ...(await loadedState()), busyOperation: "Pull" };
    wrap(
      <RepositoryRow
        state={state}
        repo={gitRepo({ currentBranch: null, headHash: "abcdef123" })}
        ahead={0}
        behind={0}
        loading
        onSelectRepo={jest.fn()}
        onRefresh={jest.fn()}
      />,
    );
    expect(screen.getByLabelText("Repository app, detached HEAD")).toBeTruthy();
    expect(screen.getByText("abcdef1")).toBeTruthy();
    expect(screen.queryByTestId("git-ahead")).toBeNull();
    expect(screen.queryByTestId("git-refresh")).toBeNull();
    expect(screen.getByTestId("git-loading-indicator")).toHaveProp(
      "accessibilityLabel",
      "Running Pull",
    );
  });
});
