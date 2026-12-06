import { Alert } from "react-native";
import * as Clipboard from "expo-clipboard";
import type { GitRefGroup } from "@opencuria/chat-core/gitRefGroups";
import type { GitController } from "@opencuria/chat-core/gitController";
import type {
  GitCommit,
  GitFileChange,
  GitRepo,
} from "@opencuria/chat-core/gitTypes";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import type { WorkspaceToolProps } from "../types";
import type { GitBranchForm } from "./GitBranchSheet";
import type { GitDiffTarget } from "./GitDiffSheet";

/**
 * Menus and confirmations of the Git panel: diffs of working changes,
 * discarding, branch and commit (or stash) actions.
 */
export function useGitActions({
  controller,
  media,
  unstaged,
  repo,
  busy,
  isDetached,
  isUnborn,
  setDiff,
  setBranchForm,
}: {
  controller: GitController;
  media: WorkspaceToolProps["media"];
  unstaged: GitFileChange[];
  repo: GitRepo | null;
  busy: boolean;
  isDetached: boolean;
  isUnborn: boolean;
  setDiff: (target: GitDiffTarget | null) => void;
  setBranchForm: (form: GitBranchForm | null) => void;
}) {
  /** The new version of a changed image, streamed into the media cache. */
  const pinNewImage = async (
    path: string,
    side: { staged: boolean } | { hash: string },
  ) => {
    if (!media) throw new Error("Images need a connected workspace.");
    const link = await controller.newFileLink(path, side);
    return link ? media.pinLink(link) : null;
  };
  const openWorkingDiff = (
    change: GitFileChange,
    side: "staged" | "unstaged",
  ) => {
    const isStaged = side === "staged";
    setDiff({
      path: change.path,
      label: isStaged
        ? "Staged"
        : change.unstaged === "untracked"
          ? "Untracked"
          : "Working tree",
      load: () => controller.workingDiff(change.path, change.oldPath, isStaged),
      loadImage: () => pinNewImage(change.path, { staged: isStaged }),
      actions: isStaged
        ? [{ id: "unstage", title: "Unstage changes", symbol: "minus" }]
        : change.conflict
          ? []
          : [
              { id: "stage", title: "Stage changes", symbol: "plus" },
              {
                id: "discard",
                title: "Discard changes",
                symbol: "arrow.uturn.backward",
                destructive: true,
              },
            ],
      onAction: (id) => {
        if (id === "unstage")
          void controller
            .unstage(change.path)
            .then((ok) => ok && setDiff(null));
        else if (id === "stage")
          void controller.stage(change.path).then((ok) => ok && setDiff(null));
        else if (id === "discard")
          confirmDiscard([change.path], () => {
            setDiff(null);
          });
      },
    });
  };

  const confirmDiscard = (paths: string[], after?: () => void) => {
    const untracked = unstaged.filter(
      (c) => paths.includes(c.path) && c.unstaged === "untracked",
    ).length;
    const detail =
      paths.length === 1
        ? `Are you sure you want to discard changes in ${paths[0]}?`
        : `Are you sure you want to discard changes in ${String(paths.length)} files?${
            untracked
              ? ` ${untracked === 1 ? "1 untracked file" : `${String(untracked)} untracked files`} will be deleted.`
              : ""
          }`;
    Alert.alert(
      paths.length > 1 ? "Discard all changes" : "Discard changes",
      `${detail} This cannot be undone.`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: paths.length > 1 ? "Discard All" : "Discard",
          style: "destructive",
          onPress: () => {
            const run =
              paths.length > 1
                ? controller.discardAll(paths)
                : controller.discard(paths[0]!);
            void run.then((ok) => ok && after?.());
          },
        },
      ],
    );
  };
  const branchActions = (group: GitRefGroup): NativeMenuAction[] => {
    const actions: NativeMenuAction[] = [];
    if (group.local) {
      const name = group.local.name;
      const current = group.local.current;
      actions.push(
        {
          id: `checkout:${name}`,
          title: "Checkout",
          symbol: "checkmark",
          disabled: current || busy,
        },
        {
          id: `rename:${name}`,
          title: "Rename Branch",
          symbol: "pencil",
          disabled: busy,
        },
        {
          id: `delete:${name}`,
          title: "Delete Branch",
          symbol: "trash",
          destructive: true,
          disabled: current || busy,
        },
        {
          id: `merge-into:${name}`,
          title: "Merge into Current Branch",
          symbol: "arrow.triangle.merge",
          disabled: current || isDetached || busy,
        },
        {
          id: `merge-current:${name}`,
          title: `Merge Current into '${name}'`,
          symbol: "arrow.triangle.merge",
          disabled: current || isDetached || busy,
        },
      );
    }
    for (const chip of group.remotes) {
      actions.push(
        {
          id: `checkout-remote:${chip.full}`,
          title: group.local ? `Checkout tracking '${chip.full}'` : "Checkout",
          symbol: "arrow.down.circle",
          disabled: busy,
        },
        {
          id: `copy:${chip.full}`,
          title: group.local ? `Copy '${chip.full}'` : "Copy name",
          symbol: "doc.on.doc",
        },
      );
    }
    return actions;
  };
  const onBranchAction = (id: string) => {
    const [kind, ...rest] = id.split(":");
    const name = rest.join(":");
    const current = repo?.currentBranch ?? "";
    if (kind === "checkout") void controller.checkoutBranch(name);
    else if (kind === "rename") setBranchForm({ mode: "rename", branch: name });
    else if (kind === "delete")
      Alert.alert(
        "Delete branch",
        `Delete local branch ${name}? Only fully merged branches can be safely deleted (git branch -d). Unmerged work cannot be deleted from here.`,
        [
          { text: "Cancel", style: "cancel" },
          {
            text: "Delete",
            style: "destructive",
            onPress: () => void controller.deleteBranch(name),
          },
        ],
      );
    else if (kind === "merge-into" || kind === "merge-current") {
      const [source, target] =
        kind === "merge-into" ? [name, current] : [current, name];
      Alert.alert(
        "Merge branch",
        `Merge ${source} into ${target}. Uses fast-forward when possible, otherwise creates a merge commit on ${target}.`,
        [
          { text: "Cancel", style: "cancel" },
          {
            text: "Merge",
            onPress: () =>
              void (kind === "merge-into"
                ? controller.mergeIntoCurrent(name)
                : controller.mergeCurrentInto(name)),
          },
        ],
      );
    } else if (kind === "checkout-remote")
      void controller.checkoutRemoteBranch(name);
    else if (kind === "copy") void Clipboard.setStringAsync(name);
  };

  const commitActions = (row: GitCommit): NativeMenuAction[] =>
    row.stash
      ? [
          {
            id: "stash-apply",
            title: "Apply Stash",
            symbol: "checkmark",
            disabled: busy,
          },
          {
            id: "stash-pop",
            title: "Pop Stash",
            symbol: "tray.and.arrow.up",
            disabled: busy,
          },
          {
            id: "stash-branch",
            title: "Create Branch From Stash",
            symbol: "arrow.triangle.branch",
            disabled: busy,
          },
          { id: "stash-copy", title: "Copy Stash Name", symbol: "doc.on.doc" },
          {
            id: "stash-drop",
            title: "Drop Stash",
            symbol: "trash",
            destructive: true,
            disabled: busy,
          },
        ]
      : [
          {
            id: "checkout-commit",
            title: "Checkout Commit",
            symbol: "smallcircle.filled.circle",
            disabled: busy,
          },
          {
            id: "branch-here",
            title: "Create Branch Here",
            symbol: "arrow.triangle.branch",
            disabled: busy || isUnborn,
          },
          { id: "copy-hash", title: "Copy Commit Hash", symbol: "doc.on.doc" },
        ];
  const onCommitAction = (row: GitCommit, id: string) => {
    const selector = row.stash?.selector ?? "";
    if (id === "checkout-commit") void controller.checkoutCommit(row.hash);
    else if (id === "branch-here")
      setBranchForm({
        mode: "create",
        fromHash: row.hash,
        baseLabel: row.hash.slice(0, 8),
      });
    else if (id === "copy-hash") void Clipboard.setStringAsync(row.hash);
    else if (id === "stash-apply") void controller.applyStash(selector);
    else if (id === "stash-pop") void controller.popStash(selector);
    else if (id === "stash-branch")
      setBranchForm({
        mode: "create",
        fromHash: "",
        baseLabel: selector,
        stash: selector,
      });
    else if (id === "stash-copy") void Clipboard.setStringAsync(selector);
    else if (id === "stash-drop")
      Alert.alert(
        "Drop stash",
        `Drop stash entry ${selector}? This permanently removes the stashed changes.`,
        [
          { text: "Cancel", style: "cancel" },
          {
            text: "Drop",
            style: "destructive",
            onPress: () => void controller.dropStash(selector),
          },
        ],
      );
  };

  return {
    pinNewImage,
    openWorkingDiff,
    confirmDiscard,
    branchActions,
    onBranchAction,
    commitActions,
    onCommitAction,
  };
}
