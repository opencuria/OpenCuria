import { Alert } from "react-native";
import * as Clipboard from "expo-clipboard";
import type { GitRefGroup } from "@opencuria/chat-core/gitRefGroups";
import type { GitController } from "@opencuria/chat-core/gitController";
import type {
  GitCommit,
  GitFileChange,
  GitRepo,
} from "@opencuria/chat-core/gitTypes";
import type { MediaCache } from "../../platform/media";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import type { GitBranchForm } from "./GitBranchSheet";
import type { GitDiffTarget } from "./GitDiffSheet";

/** Where the panel streams changed images to show them. */
export type GitMedia = Pick<MediaCache, "pinLink">;

/** What the Git panel's menus and confirmations act on. */
interface GitActionContext {
  controller: GitController;
  media: GitMedia | null;
  unstaged: GitFileChange[];
  repo: GitRepo | null;
  busy: boolean;
  isDetached: boolean;
  isUnborn: boolean;
  setDiff: (target: GitDiffTarget | null) => void;
  setBranchForm: (form: GitBranchForm | null) => void;
}

type ImageSide = { staged: boolean } | { hash: string };

/** The new version of a changed image, streamed into the media cache. */
async function pinNewImage(
  { controller, media }: GitActionContext,
  path: string,
  side: ImageSide,
) {
  if (!media) throw new Error("Images need a connected workspace.");
  const link = await controller.newFileLink(path, side);
  return link ? media.pinLink(link) : null;
}

function diffLabel(change: GitFileChange, isStaged: boolean): string {
  if (isStaged) return "Staged";
  return change.unstaged === "untracked" ? "Untracked" : "Working tree";
}

function workingDiffActions(
  change: GitFileChange,
  isStaged: boolean,
): NativeMenuAction[] {
  if (isStaged)
    return [{ id: "unstage", title: "Unstage changes", symbol: "minus" }];
  if (change.conflict) return [];
  return [
    { id: "stage", title: "Stage changes", symbol: "plus" },
    {
      id: "discard",
      title: "Discard changes",
      symbol: "arrow.uturn.backward",
      destructive: true,
    },
  ];
}

/** Closes the diff once an action on it succeeded. */
function closeDiffIfDone(context: GitActionContext, run: Promise<boolean>) {
  void run.then((ok) => {
    if (ok) context.setDiff(null);
  });
}

function openWorkingDiff(
  context: GitActionContext,
  change: GitFileChange,
  side: "staged" | "unstaged",
) {
  const { controller } = context;
  const isStaged = side === "staged";
  const handlers: Partial<Record<string, () => void>> = {
    unstage: () => {
      closeDiffIfDone(context, controller.unstage(change.path));
    },
    stage: () => {
      closeDiffIfDone(context, controller.stage(change.path));
    },
    discard: () => {
      confirmDiscard(context, [change.path], () => {
        context.setDiff(null);
      });
    },
  };
  context.setDiff({
    path: change.path,
    label: diffLabel(change, isStaged),
    load: () => controller.workingDiff(change.path, change.oldPath, isStaged),
    loadImage: () => pinNewImage(context, change.path, { staged: isStaged }),
    actions: workingDiffActions(change, isStaged),
    onAction: (id) => handlers[id]?.(),
  });
}

function discardDetail(paths: string[], unstaged: GitFileChange[]): string {
  if (paths.length === 1)
    return `Are you sure you want to discard changes in ${paths[0] ?? ""}?`;
  const untracked = unstaged.filter(
    (c) => paths.includes(c.path) && c.unstaged === "untracked",
  ).length;
  const deleted =
    untracked === 1
      ? "1 untracked file"
      : `${String(untracked)} untracked files`;
  return `Are you sure you want to discard changes in ${String(paths.length)} files?${
    untracked ? ` ${deleted} will be deleted.` : ""
  }`;
}

function confirmDiscard(
  context: GitActionContext,
  paths: string[],
  after?: () => void,
) {
  const { controller } = context;
  const many = paths.length > 1;
  Alert.alert(
    many ? "Discard all changes" : "Discard changes",
    `${discardDetail(paths, context.unstaged)} This cannot be undone.`,
    [
      { text: "Cancel", style: "cancel" },
      {
        text: many ? "Discard All" : "Discard",
        style: "destructive",
        onPress: () => {
          const run = many
            ? controller.discardAll(paths)
            : controller.discard(paths[0] ?? "");
          void run.then((ok) => {
            if (ok) after?.();
          });
        },
      },
    ],
  );
}

function localBranchActions(
  { busy, isDetached }: GitActionContext,
  name: string,
  current: boolean,
): NativeMenuAction[] {
  const cannotMerge = current || isDetached || busy;
  return [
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
      disabled: cannotMerge,
    },
    {
      id: `merge-current:${name}`,
      title: `Merge Current into '${name}'`,
      symbol: "arrow.triangle.merge",
      disabled: cannotMerge,
    },
  ];
}

function branchActions(
  context: GitActionContext,
  group: GitRefGroup,
): NativeMenuAction[] {
  const local = group.local
    ? localBranchActions(context, group.local.name, group.local.current)
    : [];
  const remotes = group.remotes.flatMap((chip): NativeMenuAction[] => [
    {
      id: `checkout-remote:${chip.full}`,
      title: group.local ? `Checkout tracking '${chip.full}'` : "Checkout",
      symbol: "arrow.down.circle",
      disabled: context.busy,
    },
    {
      id: `copy:${chip.full}`,
      title: group.local ? `Copy '${chip.full}'` : "Copy name",
      symbol: "doc.on.doc",
    },
  ]);
  return [...local, ...remotes];
}

function confirmDeleteBranch({ controller }: GitActionContext, name: string) {
  Alert.alert(
    "Delete branch",
    `Delete local branch ${name}? Only fully merged branches can be safely deleted (git branch -d). Unmerged work cannot be deleted from here.`,
    [
      { text: "Cancel", style: "cancel" },
      {
        text: "Delete",
        style: "destructive",
        onPress: () => {
          void controller.deleteBranch(name);
        },
      },
    ],
  );
}

function confirmMerge(
  { controller, repo }: GitActionContext,
  name: string,
  intoCurrent: boolean,
) {
  const current = repo?.currentBranch ?? "";
  const [source, target] = intoCurrent ? [name, current] : [current, name];
  Alert.alert(
    "Merge branch",
    `Merge ${source} into ${target}. Uses fast-forward when possible, otherwise creates a merge commit on ${target}.`,
    [
      { text: "Cancel", style: "cancel" },
      {
        text: "Merge",
        onPress: () => {
          void (intoCurrent
            ? controller.mergeIntoCurrent(name)
            : controller.mergeCurrentInto(name));
        },
      },
    ],
  );
}

type BranchHandler = (context: GitActionContext, name: string) => void;

const BRANCH_ACTIONS: Partial<Record<string, BranchHandler>> = {
  checkout: ({ controller }, name) => {
    void controller.checkoutBranch(name);
  },
  rename: ({ setBranchForm }, name) => {
    setBranchForm({ mode: "rename", branch: name });
  },
  delete: confirmDeleteBranch,
  "merge-into": (context, name) => {
    confirmMerge(context, name, true);
  },
  "merge-current": (context, name) => {
    confirmMerge(context, name, false);
  },
  "checkout-remote": ({ controller }, name) => {
    void controller.checkoutRemoteBranch(name);
  },
  copy: (_context, name) => {
    void Clipboard.setStringAsync(name);
  },
};

function runBranchAction(context: GitActionContext, id: string) {
  const [kind = "", ...rest] = id.split(":");
  BRANCH_ACTIONS[kind]?.(context, rest.join(":"));
}

function commitActions(
  row: GitCommit,
  { busy, isUnborn }: GitActionContext,
): NativeMenuAction[] {
  if (!row.stash)
    return [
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
  return [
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
  ];
}

function confirmDropStash({ controller }: GitActionContext, selector: string) {
  Alert.alert(
    "Drop stash",
    `Drop stash entry ${selector}? This permanently removes the stashed changes.`,
    [
      { text: "Cancel", style: "cancel" },
      {
        text: "Drop",
        style: "destructive",
        onPress: () => {
          void controller.dropStash(selector);
        },
      },
    ],
  );
}

type CommitHandler = (
  context: GitActionContext,
  row: GitCommit,
  selector: string,
) => void;

const COMMIT_ACTIONS: Partial<Record<string, CommitHandler>> = {
  "checkout-commit": ({ controller }, row) => {
    void controller.checkoutCommit(row.hash);
  },
  "branch-here": ({ setBranchForm }, row) => {
    setBranchForm({
      mode: "create",
      fromHash: row.hash,
      baseLabel: row.hash.slice(0, 8),
    });
  },
  "copy-hash": (_context, row) => {
    void Clipboard.setStringAsync(row.hash);
  },
  "stash-apply": ({ controller }, _row, selector) => {
    void controller.applyStash(selector);
  },
  "stash-pop": ({ controller }, _row, selector) => {
    void controller.popStash(selector);
  },
  "stash-branch": ({ setBranchForm }, _row, selector) => {
    setBranchForm({
      mode: "create",
      fromHash: "",
      baseLabel: selector,
      stash: selector,
    });
  },
  "stash-copy": (_context, _row, selector) => {
    void Clipboard.setStringAsync(selector);
  },
  "stash-drop": (context, _row, selector) => {
    confirmDropStash(context, selector);
  },
};

/**
 * Menus and confirmations of the Git panel: diffs of working changes,
 * discarding, branch and commit (or stash) actions.
 */
export function useGitActions(context: GitActionContext) {
  return {
    pinNewImage: (path: string, side: ImageSide) =>
      pinNewImage(context, path, side),
    openWorkingDiff: (change: GitFileChange, side: "staged" | "unstaged") => {
      openWorkingDiff(context, change, side);
    },
    confirmDiscard: (paths: string[], after?: () => void) => {
      confirmDiscard(context, paths, after);
    },
    branchActions: (group: GitRefGroup) => branchActions(context, group),
    onBranchAction: (id: string) => {
      runBranchAction(context, id);
    },
    commitActions: (row: GitCommit) => commitActions(row, context),
    onCommitAction: (row: GitCommit, id: string) => {
      COMMIT_ACTIONS[id]?.(context, row, row.stash?.selector ?? "");
    },
  };
}
