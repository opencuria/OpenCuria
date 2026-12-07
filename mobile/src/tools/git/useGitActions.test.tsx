import { Alert, type AlertButton } from "react-native";
import { renderHook } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import type { GitRefGroup } from "@opencuria/chat-core/gitRefGroups";
import type { GitCommit } from "@opencuria/chat-core/gitTypes";
import { buildWorkspaceFileLink } from "@opencuria/chat-core/workspaceFiles.fixtures";
import { present } from "../../platform/expectations.fixtures";
import { createGitController } from "./gitController";
import { fakeClient } from "./gitPanel.fixtures";
import { gitChange, gitCommit, gitRepo } from "./gitRepo.fixtures";
import type { GitDiffTarget } from "./GitDiffSheet";
import { useGitActions, type GitMedia } from "./useGitActions";

jest.mock("expo-clipboard", () => ({
  setStringAsync: jest.fn(() => Promise.resolve(true)),
}));

const untracked = gitChange("new.txt", { status: "A", unstaged: "untracked" });
const modified = gitChange("src/b.ts");

function actions(
  overrides: {
    busy?: boolean;
    isDetached?: boolean;
    isUnborn?: boolean;
    media?: GitMedia | null;
  } = {},
) {
  const controller = createGitController(fakeClient().client, "ws", jest.fn());
  const setDiff = jest.fn<undefined, [GitDiffTarget | null]>();
  const setBranchForm = jest.fn();
  const context = {
    controller,
    media: null,
    unstaged: [untracked, modified],
    repo: gitRepo(),
    busy: false,
    isDetached: false,
    isUnborn: false,
    setDiff,
    setBranchForm,
    ...overrides,
  };
  const { result } = renderHook(() => useGitActions(context));
  return { git: result.current, controller, setDiff, setBranchForm };
}

/** The last alert's title, message and a button by its text. */
function lastAlert() {
  const call = present(jest.mocked(Alert.alert).mock.calls.at(-1));
  return {
    title: call[0],
    message: call[1],
    press: (text: string) => {
      const button: AlertButton = present(
        call[2]?.find((entry) => entry.text === text),
      );
      button.onPress?.();
    },
  };
}

const flush = () => new Promise(setImmediate);

beforeEach(() => {
  jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
});
afterEach(() => {
  jest.restoreAllMocks();
});

describe("useGitActions: working diffs", () => {
  it("opens a working-tree diff that stages or discards and closes when done", async () => {
    const { git, controller, setDiff } = actions();
    const stage = jest.spyOn(controller, "stage").mockResolvedValue(true);
    const workingDiff = jest
      .spyOn(controller, "workingDiff")
      .mockResolvedValue({ original: "a", modified: "b" });
    git.openWorkingDiff(modified, "unstaged");
    const diff = present(setDiff.mock.calls[0]?.[0]);
    expect(diff.label).toBe("Working tree");
    expect(diff.actions?.map((action) => action.id)).toEqual([
      "stage",
      "discard",
    ]);
    await diff.load();
    expect(workingDiff).toHaveBeenCalledWith("src/b.ts", null, false);
    diff.onAction?.("stage");
    await flush();
    expect(stage).toHaveBeenCalledWith("src/b.ts");
    expect(setDiff).toHaveBeenLastCalledWith(null);
  });

  it("offers only unstaging for a staged change and nothing for a conflict", () => {
    const { git, setDiff } = actions();
    git.openWorkingDiff({ ...modified, staged: true }, "staged");
    git.openWorkingDiff({ ...modified, conflict: "UU" }, "unstaged");
    git.openWorkingDiff(untracked, "unstaged");
    const [staged, conflict, added] = setDiff.mock.calls.map(([diff]) => diff);
    expect(staged).toMatchObject({
      label: "Staged",
      actions: [{ id: "unstage" }],
    });
    expect(conflict?.actions).toEqual([]);
    expect(added?.label).toBe("Untracked");
  });

  it("keeps the diff open when staging fails", async () => {
    const { git, controller, setDiff } = actions();
    jest.spyOn(controller, "unstage").mockResolvedValue(false);
    git.openWorkingDiff({ ...modified, staged: true }, "staged");
    const diff = present(setDiff.mock.calls[0]?.[0]);
    diff.onAction?.("unstage");
    await flush();
    expect(setDiff).toHaveBeenCalledTimes(1);
  });

  it("streams a changed image into the media cache, given a connected workspace", async () => {
    const link = buildWorkspaceFileLink({ path: "/workspace/app/logo.png" });
    const pinned = { uri: "file:///logo", release: jest.fn() };
    const media: GitMedia = { pinLink: jest.fn(() => Promise.resolve(pinned)) };
    const connected = actions({ media });
    jest.spyOn(connected.controller, "newFileLink").mockResolvedValue(link);
    await expect(
      connected.git.pinNewImage("logo.png", { staged: true }),
    ).resolves.toBe(pinned);
    jest.spyOn(connected.controller, "newFileLink").mockResolvedValue(null);
    await expect(
      connected.git.pinNewImage("logo.png", { hash: "c2" }),
    ).resolves.toBeNull();
    await expect(
      actions().git.pinNewImage("logo.png", { staged: false }),
    ).rejects.toThrow("Images need a connected workspace.");
  });
});

describe("useGitActions: discarding", () => {
  it("asks before discarding one file and runs the follow-up when done", async () => {
    const { git, controller } = actions();
    const discard = jest.spyOn(controller, "discard").mockResolvedValue(true);
    const after = jest.fn();
    git.confirmDiscard(["src/b.ts"], after);
    expect(lastAlert().title).toBe("Discard changes");
    expect(lastAlert().message).toBe(
      "Are you sure you want to discard changes in src/b.ts? This cannot be undone.",
    );
    expect(discard).not.toHaveBeenCalled();
    lastAlert().press("Discard");
    await flush();
    expect(discard).toHaveBeenCalledWith("src/b.ts");
    expect(after).toHaveBeenCalledTimes(1);
  });

  it("names the untracked files deleted when discarding all", async () => {
    const { git, controller } = actions();
    const discardAll = jest
      .spyOn(controller, "discardAll")
      .mockResolvedValue(false);
    const after = jest.fn();
    git.confirmDiscard(["new.txt", "src/b.ts"], after);
    expect(lastAlert().title).toBe("Discard all changes");
    expect(lastAlert().message).toBe(
      "Are you sure you want to discard changes in 2 files? 1 untracked file will be deleted. This cannot be undone.",
    );
    lastAlert().press("Discard All");
    await flush();
    expect(discardAll).toHaveBeenCalledWith(["new.txt", "src/b.ts"]);
    expect(after).not.toHaveBeenCalled();
    git.confirmDiscard(["src/b.ts", "src/c.ts"]);
    expect(lastAlert().message).toBe(
      "Are you sure you want to discard changes in 2 files? This cannot be undone.",
    );
  });
});

describe("useGitActions: branches", () => {
  const local = (name: string, current = false): GitRefGroup => ({
    key: `local:${name}`,
    local: { name, current },
    remotes: [],
    isHead: false,
  });

  it("offers what a local branch allows", () => {
    const { git } = actions();
    const current = git.branchActions(local("main", true));
    expect(current.map((action) => [action.id, action.disabled])).toEqual([
      ["checkout:main", true],
      ["rename:main", false],
      ["delete:main", true],
      ["merge-into:main", true],
      ["merge-current:main", true],
    ]);
    const other = git.branchActions(local("feature"));
    expect(other.every((action) => !action.disabled)).toBe(true);
    const detached = actions({ isDetached: true }).git.branchActions(
      local("feature"),
    );
    expect(detached.find((a) => a.id === "merge-into:feature")?.disabled).toBe(
      true,
    );
    const busy = actions({ busy: true }).git.branchActions(local("feature"));
    expect(busy.find((a) => a.id === "rename:feature")?.disabled).toBe(true);
  });

  it("offers checking out and copying remote branches", () => {
    const { git } = actions();
    const remote: GitRefGroup = {
      key: "remote:origin/x",
      local: null,
      remotes: [{ remote: "origin", full: "origin/x" }],
      isHead: false,
    };
    expect(git.branchActions(remote).map((action) => action.title)).toEqual([
      "Checkout",
      "Copy name",
    ]);
    const tracked: GitRefGroup = {
      ...remote,
      local: { name: "x", current: false },
    };
    expect(
      git
        .branchActions(tracked)
        .slice(-2)
        .map((a) => a.title),
    ).toEqual(["Checkout tracking 'origin/x'", "Copy 'origin/x'"]);
  });

  it("runs branch actions, asking before deleting and merging", () => {
    const { git, controller, setBranchForm } = actions();
    const checkout = jest
      .spyOn(controller, "checkoutBranch")
      .mockResolvedValue(true);
    const remote = jest
      .spyOn(controller, "checkoutRemoteBranch")
      .mockResolvedValue(true);
    const remove = jest
      .spyOn(controller, "deleteBranch")
      .mockResolvedValue(true);
    const mergeInto = jest
      .spyOn(controller, "mergeIntoCurrent")
      .mockResolvedValue(true);
    const mergeCurrent = jest
      .spyOn(controller, "mergeCurrentInto")
      .mockResolvedValue(true);
    git.onBranchAction("checkout:feature/a:b");
    expect(checkout).toHaveBeenCalledWith("feature/a:b");
    git.onBranchAction("checkout-remote:origin/x");
    expect(remote).toHaveBeenCalledWith("origin/x");
    git.onBranchAction("rename:feature");
    expect(setBranchForm).toHaveBeenCalledWith({
      mode: "rename",
      branch: "feature",
    });
    git.onBranchAction("copy:origin/x");
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith("origin/x");
    git.onBranchAction("delete:feature");
    expect(remove).not.toHaveBeenCalled();
    expect(lastAlert().title).toBe("Delete branch");
    lastAlert().press("Delete");
    expect(remove).toHaveBeenCalledWith("feature");
    git.onBranchAction("merge-into:feature");
    expect(lastAlert().message).toMatch(/^Merge feature into main\./);
    lastAlert().press("Merge");
    expect(mergeInto).toHaveBeenCalledWith("feature");
    git.onBranchAction("merge-current:feature");
    expect(lastAlert().message).toMatch(/^Merge main into feature\./);
    lastAlert().press("Merge");
    expect(mergeCurrent).toHaveBeenCalledWith("feature");
    git.onBranchAction("unknown:x");
  });
});

describe("useGitActions: commits and stashes", () => {
  const stash: GitCommit = {
    ...gitCommit("s1", ["c2"]),
    stash: {
      selector: "stash@{0}",
      hash: "s1",
      baseHash: "c2",
      message: "WIP",
      author: "Ada",
      authorEmail: "ada@example.com",
      timestamp: "2026-11-03T10:00:00Z",
    },
  };

  it("offers commit actions and creating a branch only with history", () => {
    const { git } = actions();
    expect(
      git.commitActions(gitCommit("c2")).map((a) => [a.id, a.disabled]),
    ).toEqual([
      ["checkout-commit", false],
      ["branch-here", false],
      ["copy-hash", undefined],
    ]);
    const unborn = actions({ isUnborn: true }).git.commitActions(
      gitCommit("c2"),
    );
    expect(unborn[1]?.disabled).toBe(true);
    expect(git.commitActions(stash).map((a) => a.id)).toEqual([
      "stash-apply",
      "stash-pop",
      "stash-branch",
      "stash-copy",
      "stash-drop",
    ]);
  });

  it("runs commit and stash actions", () => {
    const { git, controller, setBranchForm } = actions();
    const checkout = jest
      .spyOn(controller, "checkoutCommit")
      .mockResolvedValue(true);
    const apply = jest.spyOn(controller, "applyStash").mockResolvedValue(true);
    const pop = jest.spyOn(controller, "popStash").mockResolvedValue(true);
    const drop = jest.spyOn(controller, "dropStash").mockResolvedValue(true);
    const commit = gitCommit("abcdef1234");
    git.onCommitAction(commit, "checkout-commit");
    expect(checkout).toHaveBeenCalledWith("abcdef1234");
    git.onCommitAction(commit, "branch-here");
    expect(setBranchForm).toHaveBeenLastCalledWith({
      mode: "create",
      fromHash: "abcdef1234",
      baseLabel: "abcdef12",
    });
    git.onCommitAction(commit, "copy-hash");
    expect(Clipboard.setStringAsync).toHaveBeenLastCalledWith("abcdef1234");
    git.onCommitAction(stash, "stash-apply");
    git.onCommitAction(stash, "stash-pop");
    expect(apply).toHaveBeenCalledWith("stash@{0}");
    expect(pop).toHaveBeenCalledWith("stash@{0}");
    git.onCommitAction(stash, "stash-branch");
    expect(setBranchForm).toHaveBeenLastCalledWith({
      mode: "create",
      fromHash: "",
      baseLabel: "stash@{0}",
      stash: "stash@{0}",
    });
    git.onCommitAction(stash, "stash-copy");
    expect(Clipboard.setStringAsync).toHaveBeenLastCalledWith("stash@{0}");
    git.onCommitAction(stash, "stash-drop");
    expect(drop).not.toHaveBeenCalled();
    expect(lastAlert().message).toBe(
      "Drop stash entry stash@{0}? This permanently removes the stashed changes.",
    );
    lastAlert().press("Drop");
    expect(drop).toHaveBeenCalledWith("stash@{0}");
  });
});
