import { Alert, type AlertButton } from "react-native";
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import {
  INITIAL_GIT_SNAPSHOT,
  type GitSnapshot,
} from "@opencuria/chat-core/gitSnapshot";
import type { GitFileChange, GitRepo } from "@opencuria/chat-core/gitTypes";
import { present } from "../../platform/expectations.fixtures";
import { actAsync, field, prop } from "../../ui/testing.fixtures";
import { ThemeProvider } from "../../ui/theme";
import { createGitController } from "./gitController";
import { fakeClient } from "./gitPanel.fixtures";
import { gitChange, gitRepo } from "./gitRepo.fixtures";
import { GitCommitBox } from "./GitCommitBox";

jest.mock("lucide-react-native", () =>
  jest
    .requireActual<
      typeof import("../../ui/testing.fixtures")
    >("../../ui/testing.fixtures")
    .lucideIconsHidden(),
);

const stagedChange = gitChange("src/a.ts", {
  staged: true,
  stagedKind: "M",
  unstaged: null,
});
const unstagedChange = gitChange("src/b.ts");

/** The branches with `main` patched: ahead/behind or no upstream. */
function mainBranch(patch: {
  ahead?: number;
  behind?: number;
  upstream?: null;
}) {
  return gitRepo().branches.map((branch) =>
    branch.name === "main" ? { ...branch, ...patch } : branch,
  );
}

interface BoxOptions {
  repo?: GitRepo | null;
  staged?: GitFileChange[];
  unstaged?: GitFileChange[];
  busy?: boolean;
  isDetached?: boolean;
  state?: Partial<GitSnapshot>;
}

function renderBox(options: BoxOptions = {}) {
  const controller = createGitController(fakeClient().client, "ws", jest.fn());
  const spies = {
    stageAll: jest.spyOn(controller, "stageAll").mockResolvedValue(true),
    commit: jest.spyOn(controller, "commit").mockResolvedValue(true),
    push: jest.spyOn(controller, "push").mockResolvedValue(true),
    pull: jest.spyOn(controller, "pull").mockResolvedValue(true),
    sync: jest.spyOn(controller, "sync").mockResolvedValue(true),
    mergeAbort: jest.spyOn(controller, "mergeAbort").mockResolvedValue(true),
    generate: jest
      .spyOn(controller, "generateCommitMessage")
      .mockResolvedValue("Generated subject"),
  };
  const staged = options.staged ?? [stagedChange];
  const unstaged = options.unstaged ?? [];
  const repo =
    options.repo === undefined
      ? gitRepo({ changes: [...staged, ...unstaged] })
      : options.repo;
  const box = (
    <ThemeProvider>
      <GitCommitBox
        controller={controller}
        state={{ ...INITIAL_GIT_SNAPSHOT, ...options.state }}
        repo={repo}
        staged={staged}
        unstaged={unstaged}
        bulkPaths={unstaged.map((change) => change.path)}
        busy={options.busy ?? false}
        isDetached={options.isDetached ?? false}
      />
    </ThemeProvider>
  );
  const view = render(box);
  return { controller, spies, view, box };
}

const message = () => screen.getByTestId("git-commit-message");

/** Open the hold menu and return each action's disabled state by title. */
function heldActions(): Record<string, boolean> {
  fireEvent(screen.getByTestId("git-action"), "longPress");
  const titles = [
    "Commit",
    "Continue Merge",
    "Commit & Push",
    "Commit & Sync",
    "Push",
    "Publish Branch",
    "Pull",
    "Sync",
  ];
  const shown: Record<string, boolean> = {};
  for (const button of menuEntries()) {
    const label = prop(button, "accessibilityLabel");
    if (typeof label !== "string") continue;
    const title = titles.find(
      (candidate) => label === candidate || label.startsWith(`${candidate} (`),
    );
    const disabled = field(prop(button, "accessibilityState"), "disabled");
    if (title) shown[label] = disabled === true;
  }
  return shown;
}

/** The open hold menu's entries (the action button shares their titles). */
function menuEntries() {
  return screen
    .getAllByRole("button")
    .filter((button) => prop(button, "testID") !== "git-action");
}

function pressHeld(title: string) {
  const entry = present(
    menuEntries().find(
      (button) => prop(button, "accessibilityLabel") === title,
    ),
  );
  return actAsync(() => {
    fireEvent.press(entry);
  });
}

function lastAlert() {
  const call = present(jest.mocked(Alert.alert).mock.calls.at(-1));
  return {
    title: call[0],
    press: (text: string) => {
      const button: AlertButton = present(
        call[2]?.find((entry) => entry.text === text),
      );
      button.onPress?.();
    },
  };
}

beforeEach(() => {
  jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
});
afterEach(() => {
  jest.restoreAllMocks();
});

describe("GitCommitBox: committing", () => {
  it("asks for a message instead of committing an empty one", () => {
    const { spies } = renderBox();
    fireEvent.changeText(message(), "   ");
    fireEvent.press(screen.getByTestId("git-action"));
    expect(spies.commit).not.toHaveBeenCalled();
    expect(Alert.alert).not.toHaveBeenCalled();
  });

  it("commits the staged changes and clears the message afterwards", async () => {
    const { spies } = renderBox();
    fireEvent.changeText(message(), "Ship it");
    await actAsync(() => {
      fireEvent.press(screen.getByTestId("git-action"));
    });
    expect(spies.stageAll).not.toHaveBeenCalled();
    expect(spies.commit).toHaveBeenCalledWith("Ship it", false);
    expect(message()).toHaveDisplayValue("");
  });

  it("keeps the message when the commit fails", async () => {
    const { spies } = renderBox();
    spies.commit.mockResolvedValue(false);
    fireEvent.changeText(message(), "Ship it");
    await actAsync(() => {
      fireEvent.press(screen.getByTestId("git-action"));
    });
    expect(message()).toHaveDisplayValue("Ship it");
  });

  it("offers to stage every change first when nothing is staged", async () => {
    const { spies } = renderBox({ staged: [], unstaged: [unstagedChange] });
    fireEvent.changeText(message(), "Both");
    fireEvent.press(screen.getByTestId("git-action"));
    expect(spies.commit).not.toHaveBeenCalled();
    expect(lastAlert().title).toBe("There are no staged changes to commit.");
    await actAsync(() => {
      lastAlert().press("Stage All & Commit");
    });
    expect(spies.stageAll).toHaveBeenCalledTimes(1);
    expect(spies.commit).toHaveBeenCalledWith("Both", false);
  });

  it("does not commit when staging everything fails", async () => {
    const { spies } = renderBox({ staged: [], unstaged: [unstagedChange] });
    spies.stageAll.mockResolvedValue(false);
    fireEvent.changeText(message(), "Both");
    fireEvent.press(screen.getByTestId("git-action"));
    await actAsync(() => {
      lastAlert().press("Stage All & Commit");
    });
    expect(spies.commit).not.toHaveBeenCalled();
    expect(message()).toHaveDisplayValue("Both");
  });

  it("keeps the draft for the controller when the box is mounted again", () => {
    const { view, box } = renderBox();
    fireEvent.changeText(message(), "Half written");
    view.unmount();
    render(box);
    expect(message()).toHaveDisplayValue("Half written");
  });

  it("names the branch in the placeholder, or a detached HEAD", () => {
    renderBox();
    expect(message()).toHaveProp("placeholder", "Message (commit on 'main')");
    screen.unmount();
    renderBox({ repo: gitRepo({ currentBranch: null }), isDetached: true });
    expect(message()).toHaveProp("placeholder", "Message (detached HEAD)");
  });
});

describe("GitCommitBox: the actions behind a hold", () => {
  it("commits and pushes, or commits and then syncs", async () => {
    const { spies } = renderBox({
      repo: gitRepo({ branches: mainBranch({}), changes: [stagedChange] }),
    });
    fireEvent.changeText(message(), "Ship it");
    heldActions();
    await pressHeld("Commit & Push");
    expect(spies.commit).toHaveBeenLastCalledWith("Ship it", true);
    expect(spies.sync).not.toHaveBeenCalled();

    fireEvent.changeText(message(), "Again");
    heldActions();
    await pressHeld("Commit & Sync");
    expect(spies.commit).toHaveBeenLastCalledWith("Again", false);
    expect(spies.sync).toHaveBeenCalledTimes(1);
  });

  it("does not sync when the commit before it failed", async () => {
    const { spies } = renderBox();
    spies.commit.mockResolvedValue(false);
    fireEvent.changeText(message(), "Ship it");
    heldActions();
    await pressHeld("Commit & Sync");
    expect(spies.sync).not.toHaveBeenCalled();
  });

  it("counts commits to push and pull and runs each remote action", async () => {
    const { spies } = renderBox({
      repo: gitRepo({
        branches: mainBranch({ ahead: 2, behind: 1 }),
        changes: [stagedChange],
      }),
    });
    expect(heldActions()).toEqual({
      Commit: false,
      "Commit & Push": false,
      "Commit & Sync": false,
      "Push (2)": false,
      "Pull (1)": false,
      Sync: false,
    });
    await pressHeld("Pull (1)");
    expect(spies.pull).toHaveBeenCalledTimes(1);
    heldActions();
    await pressHeld("Push (2)");
    expect(spies.push).toHaveBeenCalledTimes(1);
    heldActions();
    await pressHeld("Sync");
    expect(spies.sync).toHaveBeenCalledTimes(1);
  });

  it("publishes a branch without upstream and offers no pull or sync", () => {
    const branches = mainBranch({ upstream: null });
    renderBox({ repo: gitRepo({ branches, changes: [stagedChange] }) });
    expect(heldActions()).toEqual({
      Commit: false,
      "Commit & Push": false,
      "Commit & Sync": true,
      "Publish Branch": false,
      Pull: true,
      Sync: true,
    });
  });

  it("leaves nothing to push when the branch is level with its upstream", () => {
    renderBox({
      repo: gitRepo({ branches: mainBranch({}), changes: [stagedChange] }),
    });
    expect(heldActions()).toMatchObject({ Push: true, Pull: false });
  });

  it("allows only a local commit on a detached HEAD", () => {
    renderBox({ repo: gitRepo({ currentBranch: null }), isDetached: true });
    expect(heldActions()).toEqual({
      Commit: false,
      "Commit & Push": true,
      "Commit & Sync": true,
      "Publish Branch": true,
      Pull: true,
      Sync: true,
    });
  });

  it("disables every action while an operation runs", () => {
    renderBox({ busy: true });
    expect(Object.values(heldActions()).every(Boolean)).toBe(true);
  });

  it("offers no commit with nothing to commit", () => {
    renderBox({ staged: [], unstaged: [] });
    expect(heldActions()).toMatchObject({ Commit: true });
  });

  it("does not commit while an operation of the panel runs", async () => {
    const { spies } = renderBox({ busy: true });
    fireEvent.changeText(message(), "Ship it");
    await actAsync(() => {
      fireEvent.press(screen.getByTestId("git-action"));
    });
    expect(spies.commit).not.toHaveBeenCalled();
  });
});

describe("GitCommitBox: merges", () => {
  const conflict = gitChange("src/c.ts", { conflict: "UU" });
  const merging = { merging: true, rebasing: false, cherryPicking: false };

  it("continues a merge without staged changes and without staging first", async () => {
    const { spies } = renderBox({
      repo: gitRepo({ mergeState: merging }),
      staged: [],
    });
    expect(heldActions()).toMatchObject({ "Continue Merge": false });
    fireEvent.changeText(message(), "Merge feature");
    await pressHeld("Continue Merge");
    expect(Alert.alert).not.toHaveBeenCalled();
    expect(spies.stageAll).not.toHaveBeenCalled();
    expect(spies.commit).toHaveBeenCalledWith("Merge feature", false);
  });

  it("blocks the commit while conflicts are left and counts them", () => {
    const second = gitChange("src/d.ts", { conflict: "AA" });
    renderBox({
      repo: gitRepo({ mergeState: merging, changes: [conflict, second] }),
      staged: [],
      unstaged: [conflict, second],
    });
    expect(
      screen.getByText("Resolve 2 conflicts then commit the result."),
    ).toBeTruthy();
    expect(heldActions()).toMatchObject({ "Continue Merge": true });
  });

  it("aborts the merge after a confirmation", async () => {
    const { spies } = renderBox({
      repo: gitRepo({ mergeState: merging, changes: [conflict] }),
      staged: [],
      unstaged: [conflict],
    });
    expect(
      screen.getByText("Resolve 1 conflict then commit the result."),
    ).toBeTruthy();
    fireEvent.press(screen.getByText("Abort merge"));
    expect(spies.mergeAbort).not.toHaveBeenCalled();
    expect(lastAlert().title).toBe("Abort merge?");
    await actAsync(() => {
      lastAlert().press("Abort merge");
    });
    expect(spies.mergeAbort).toHaveBeenCalledTimes(1);
  });

  it("offers no abort while an operation runs and no banner without a merge", () => {
    renderBox({
      repo: gitRepo({ mergeState: merging, changes: [conflict] }),
      busy: true,
    });
    expect(screen.queryByText("Abort merge")).toBeNull();
    expect(screen.getByTestId("git-merge-in-progress")).toBeTruthy();
    screen.unmount();
    renderBox();
    expect(screen.queryByTestId("git-merge-in-progress")).toBeNull();
  });
});

describe("GitCommitBox: the suggested action", () => {
  it("publishes a clean branch without upstream", async () => {
    const branches = mainBranch({ upstream: null });
    const { spies } = renderBox({
      repo: gitRepo({ branches }),
      staged: [],
    });
    await actAsync(() => {
      fireEvent.press(screen.getByLabelText("Publish Branch"));
    });
    expect(spies.push).toHaveBeenCalledTimes(1);
    expect(spies.commit).not.toHaveBeenCalled();
  });

  it("syncs a clean branch that is behind its upstream", async () => {
    const { spies } = renderBox({
      repo: gitRepo({ branches: mainBranch({ behind: 3 }) }),
      staged: [],
    });
    await actAsync(() => {
      fireEvent.press(screen.getByLabelText("Sync Changes 3↓"));
    });
    expect(spies.sync).toHaveBeenCalledTimes(1);
  });
});

describe("GitCommitBox: generated messages", () => {
  it("fills the message with a generated one", async () => {
    const { spies } = renderBox();
    fireEvent.press(screen.getByTestId("git-generate-message"));
    await waitFor(() => {
      expect(message()).toHaveDisplayValue("Generated subject");
    });
    expect(spies.generate).toHaveBeenCalledTimes(1);
  });

  it("keeps the message when nothing was generated", async () => {
    const { spies } = renderBox();
    spies.generate.mockResolvedValue(null);
    fireEvent.changeText(message(), "Mine");
    await actAsync(() => {
      fireEvent.press(screen.getByTestId("git-generate-message"));
    });
    expect(message()).toHaveDisplayValue("Mine");
  });

  it("generates nothing without changes or while busy", () => {
    const empty = renderBox({ staged: [], unstaged: [] });
    fireEvent.press(screen.getByTestId("git-generate-message"));
    expect(empty.spies.generate).not.toHaveBeenCalled();
    screen.unmount();
    const busy = renderBox({ busy: true });
    fireEvent.press(screen.getByTestId("git-generate-message"));
    expect(busy.spies.generate).not.toHaveBeenCalled();
  });
});
