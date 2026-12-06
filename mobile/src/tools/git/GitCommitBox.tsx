import React, { useRef, useState, type RefObject } from "react";
import { Alert, StyleSheet, View, type TextInput } from "react-native";
import { ArrowDownUp, ArrowUp, Sparkles } from "lucide-react-native";
import { currentGitBranch } from "@opencuria/chat-core/gitModel";
import type { GitController } from "@opencuria/chat-core/gitController";
import type { GitSnapshot } from "@opencuria/chat-core/gitSnapshot";
import type { GitFileChange, GitRepo } from "@opencuria/chat-core/gitTypes";
import { ComposerEditor } from "../../components/composer/ComposerEditor";
import { ComposerSurface } from "../../ui/ComposerSurface";
import { ComposerAction } from "../../ui/ComposerAction";
import { NativeContextMenu } from "../../ui/ContextMenu";
import { Banner } from "../../ui/primitives";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import { useTheme } from "../../ui/theme";
import { gitActionButton } from "./gitActionButton";

import { commitDrafts } from "./gitController";

/** What the source control actions may do now. */
interface CommitAbilities {
  merging: boolean;
  ahead: number;
  behind: number;
  hasUpstream: boolean;
  canCommit: boolean;
  canPush: boolean;
  canTrack: boolean;
}

/** Commits to push and pull, and whether the branch tracks a remote one. */
function trackingState(repo: GitRepo | null) {
  const branch = currentGitBranch(repo);
  return {
    ahead: branch?.ahead ?? 0,
    behind: branch?.behind ?? 0,
    hasUpstream: branch?.upstream != null,
  };
}

/** A merge in progress, and whether conflicts are left. */
function mergeState(repo: GitRepo | null) {
  return {
    merging: Boolean(repo?.mergeState.merging),
    conflicted: Boolean(
      repo?.changes.some((change) => change.conflict !== null),
    ),
  };
}

function commitAbilities(input: {
  repo: GitRepo | null;
  staged: GitFileChange[];
  bulkPaths: readonly string[];
  busy: boolean;
  isDetached: boolean;
}): CommitAbilities {
  const { repo, busy } = input;
  const tracking = trackingState(repo);
  const { merging, conflicted } = mergeState(repo);
  const hasWork =
    input.staged.length > 0 || input.bulkPaths.length > 0 || merging;
  const remote = !busy && !input.isDetached;
  return {
    ...tracking,
    merging,
    canCommit: !busy && !conflicted && hasWork,
    canPush: remote && (tracking.ahead > 0 || !tracking.hasUpstream),
    canTrack: remote && tracking.hasUpstream,
  };
}

const counted = (title: string, count: number) =>
  count ? `${title} (${String(count)})` : title;

/** The actions behind a long press on the source control button. */
function moreActions(
  can: CommitAbilities,
  isDetached: boolean,
): NativeMenuAction[] {
  return [
    {
      id: "commit",
      title: can.merging ? "Continue Merge" : "Commit",
      symbol: "arrow.up",
      disabled: !can.canCommit,
    },
    {
      id: "commit-push",
      title: "Commit & Push",
      symbol: "arrow.up.circle",
      disabled: !can.canCommit || isDetached,
    },
    {
      id: "commit-sync",
      title: "Commit & Sync",
      symbol: "arrow.triangle.2.circlepath.circle",
      disabled: !can.canCommit || isDetached || !can.hasUpstream,
    },
    {
      id: "push",
      title: can.hasUpstream ? counted("Push", can.ahead) : "Publish Branch",
      symbol: can.hasUpstream ? "arrow.up" : "icloud.and.arrow.up",
      disabled: !can.canPush,
    },
    {
      id: "pull",
      title: counted("Pull", can.behind),
      symbol: "arrow.down",
      disabled: !can.canTrack,
    },
    {
      id: "sync",
      title: "Sync",
      symbol: "arrow.up.arrow.down",
      disabled: !can.canTrack,
    },
  ];
}

type AfterCommit = "none" | "push" | "sync";

/** Stage everything if needed, commit, then push or sync if asked. */
async function stageAndCommit(input: {
  controller: GitController;
  message: string;
  stageFirst: boolean;
  then: AfterCommit;
  onCommitted: () => void;
}): Promise<void> {
  const { controller } = input;
  if (input.stageFirst && !(await controller.stageAll())) return;
  if (!(await controller.commit(input.message, input.then === "push"))) return;
  input.onCommitted();
  if (input.then === "sync") void controller.sync();
}

function confirmStageAll(commit: () => void) {
  Alert.alert(
    "There are no staged changes to commit.",
    "Would you like to stage all your changes and commit them directly?",
    [
      { text: "Cancel", style: "cancel" },
      { text: "Stage All & Commit", onPress: commit },
    ],
  );
}

function confirmMergeAbort(controller: GitController) {
  Alert.alert(
    "Abort merge?",
    "This discards the in-progress merge and restores the working tree to its state before the merge. Local merge changes will be lost.",
    [
      { text: "Cancel", style: "cancel" },
      {
        text: "Abort merge",
        style: "destructive",
        onPress: () => {
          void controller.mergeAbort();
        },
      },
    ],
  );
}

/** The commit message; it survives closing and reopening the sheet. */
function useCommitMessage(controller: GitController) {
  const [message, setMessageState] = useState(
    () => commitDrafts.get(controller) ?? "",
  );
  const setMessage = (value: string) => {
    commitDrafts.set(controller, value);
    setMessageState(value);
  };
  return [message, setMessage] as const;
}

interface GitCommitBoxProps {
  controller: GitController;
  state: GitSnapshot;
  repo: GitRepo | null;
  staged: GitFileChange[];
  unstaged: GitFileChange[];
  bulkPaths: readonly string[];
  busy: boolean;
  isDetached: boolean;
}

/**
 * Committing as VS Code does: an empty message asks for one; with nothing
 * staged it offers to stage every change first. Afterwards it optionally
 * pushes or syncs.
 */
function useCommitActions(
  props: GitCommitBoxProps,
  messageInput: RefObject<TextInput | null>,
) {
  const { controller, staged } = props;
  const [message, setMessage] = useCommitMessage(controller);
  const can = commitAbilities(props);
  const commit = (then: AfterCommit = "none") => {
    if (!can.canCommit) return;
    if (!message.trim()) {
      messageInput.current?.focus();
      return;
    }
    const stageFirst = !staged.length && !can.merging;
    const run = () => {
      void stageAndCommit({
        controller,
        message,
        stageFirst,
        then,
        onCommitted: () => {
          setMessage("");
        },
      });
    };
    if (stageFirst) confirmStageAll(run);
    else run();
  };
  const handlers: Partial<Record<string, () => void>> = {
    commit: () => {
      commit();
    },
    "commit-push": () => {
      commit("push");
    },
    "commit-sync": () => {
      commit("sync");
    },
    push: () => void controller.push(),
    pull: () => void controller.pull(),
    sync: () => void controller.sync(),
  };
  return {
    message,
    setMessage,
    commit,
    actions: moreActions(can, props.isDetached),
    select: (id: string) => handlers[id]?.(),
    generate: async () => {
      const generated = await controller.generateCommitMessage();
      if (generated) setMessage(generated);
    },
  };
}

/**
 * The commit box: message (kept while the sheet is closed), generated
 * messages, the suggested source control action (hold for more) and the
 * merge-in-progress banner.
 */
export function GitCommitBox(props: GitCommitBoxProps): React.JSX.Element {
  const { controller, state, repo, busy } = props;
  const { theme } = useTheme();
  const messageInput = useRef<TextInput>(null);
  const commits = useCommitActions(props, messageInput);
  const action = gitActionButton(repo, state.busyOperation);
  const runAction = () => {
    if (action.kind === "publish") void controller.push();
    else if (action.kind === "sync") void controller.sync();
    else commits.commit();
  };
  return (
    <View style={styles.commitBox}>
      <ComposerSurface>
        <ComposerEditor
          ref={messageInput}
          value={commits.message}
          onChangeText={commits.setMessage}
          placeholder={
            repo?.currentBranch
              ? `Message (commit on '${repo.currentBranch}')`
              : "Message (detached HEAD)"
          }
          placeholderTextColor={theme.subtleText}
          accessibilityLabel="Commit message"
          style={[styles.messageInput, { color: theme.text }]}
          testID="git-commit-message"
        />
        <View style={styles.actionRow}>
          <ComposerAction
            label="Generate commit message"
            icon={Sparkles}
            busy={state.generatingCommitMessage}
            disabled={busy || (!props.staged.length && !props.unstaged.length)}
            onPress={() => void commits.generate()}
            testID="git-generate-message"
          />
          <View style={styles.flex} />
          <NativeContextMenu
            label="Git actions"
            fitContent
            actions={commits.actions}
            onSelect={commits.select}
          >
            {(showMenu) => (
              <ComposerAction
                label={action.title}
                title={action.title}
                icon={action.kind === "sync" ? ArrowDownUp : ArrowUp}
                primary
                busy={action.running}
                disabled={!action.enabled}
                onPress={runAction}
                onLongPress={showMenu}
                accessibilityHint="Hold for more Git actions"
                testID="git-action"
              />
            )}
          </NativeContextMenu>
        </View>
      </ComposerSurface>
      {repo?.mergeState.merging ? (
        <Banner
          tone="warning"
          title="Merge in progress"
          message={`Resolve ${conflictCount(repo.changes)} then commit the result.`}
          actionLabel="Abort merge"
          onAction={
            busy
              ? undefined
              : () => {
                  confirmMergeAbort(controller);
                }
          }
          testID="git-merge-in-progress"
        />
      ) : null}
    </View>
  );
}

function conflictCount(changes: GitFileChange[]): string {
  const count = changes.filter((change) => change.conflict !== null).length;
  return count === 1 ? "1 conflict" : `${String(count)} conflicts`;
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  commitBox: {
    paddingHorizontal: 12,
    paddingTop: 4,
    paddingBottom: 6,
    gap: 10,
  },
  // The editor matches the chat composer's; its glass surface holds the action.
  messageInput: {
    minWidth: 0,
    minHeight: 36,
    maxHeight: 150,
    paddingHorizontal: 0,
    paddingVertical: 6,
    marginHorizontal: 12,
    marginTop: 6,
    fontSize: 17,
    lineHeight: 24,
  },
  actionRow: {
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
  },
});
