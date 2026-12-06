import React, { useRef, useState } from "react";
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

/**
 * The commit box: message (kept while the sheet is closed), generated
 * messages, the suggested source control action (hold for more) and the
 * merge-in-progress banner.
 */
export function GitCommitBox({
  controller,
  state,
  repo,
  staged,
  unstaged,
  bulkPaths,
  busy,
  isDetached,
}: {
  controller: GitController;
  state: GitSnapshot;
  repo: GitRepo | null;
  staged: GitFileChange[];
  unstaged: GitFileChange[];
  bulkPaths: readonly string[];
  busy: boolean;
  isDetached: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  const branch = currentGitBranch(repo);
  // The commit message survives closing and reopening the sheet.
  const [message, setMessageState] = useState(
    () => commitDrafts.get(controller) ?? "",
  );
  const setMessage = (value: string) => {
    commitDrafts.set(controller, value);
    setMessageState(value);
  };
  const messageInput = useRef<TextInput>(null);

  // -- source control action (tap to run, hold for more actions) ---------------
  const merging = Boolean(repo?.mergeState.merging);
  const action = gitActionButton(repo, state.busyOperation);
  const ahead = branch?.ahead ?? 0;
  const behind = branch?.behind ?? 0;
  const hasUpstream = branch?.upstream != null;
  const canCommit =
    !busy &&
    !repo?.changes.some((change) => change.conflict !== null) &&
    (staged.length > 0 || bulkPaths.length > 0 || merging);
  const canPush = !busy && !isDetached && (ahead > 0 || !hasUpstream);
  const canTrack = !busy && !isDetached && hasUpstream;

  /**
   * Commit as VS Code does: an empty message asks for one; with nothing
   * staged it offers to stage every change first. Afterwards it optionally
   * pushes or syncs.
   */
  const commit = (then: "none" | "push" | "sync" = "none") => {
    if (!canCommit) return;
    if (!message.trim()) {
      messageInput.current?.focus();
      return;
    }
    const run = async () => {
      if (!staged.length && !merging && !(await controller.stageAll())) return;
      if (!(await controller.commit(message, then === "push"))) return;
      setMessage("");
      if (then === "sync") void controller.sync();
    };
    if (staged.length || merging) void run();
    else
      Alert.alert(
        "There are no staged changes to commit.",
        "Would you like to stage all your changes and commit them directly?",
        [
          { text: "Cancel", style: "cancel" },
          { text: "Stage All & Commit", onPress: () => void run() },
        ],
      );
  };
  const runAction = () => {
    if (action.kind === "publish") void controller.push();
    else if (action.kind === "sync") void controller.sync();
    else commit();
  };
  const moreActions: NativeMenuAction[] = [
    {
      id: "commit",
      title: merging ? "Continue Merge" : "Commit",
      symbol: "arrow.up",
      disabled: !canCommit,
    },
    {
      id: "commit-push",
      title: "Commit & Push",
      symbol: "arrow.up.circle",
      disabled: !canCommit || isDetached,
    },
    {
      id: "commit-sync",
      title: "Commit & Sync",
      symbol: "arrow.triangle.2.circlepath.circle",
      disabled: !canCommit || isDetached || !hasUpstream,
    },
    {
      id: "push",
      title: hasUpstream
        ? `Push${ahead ? ` (${String(ahead)})` : ""}`
        : "Publish Branch",
      symbol: hasUpstream ? "arrow.up" : "icloud.and.arrow.up",
      disabled: !canPush,
    },
    {
      id: "pull",
      title: `Pull${behind ? ` (${String(behind)})` : ""}`,
      symbol: "arrow.down",
      disabled: !canTrack,
    },
    {
      id: "sync",
      title: "Sync",
      symbol: "arrow.up.arrow.down",
      disabled: !canTrack,
    },
  ];
  const onMoreAction = (id: string) => {
    if (id === "commit") commit();
    else if (id === "commit-push") commit("push");
    else if (id === "commit-sync") commit("sync");
    else if (id === "push") void controller.push();
    else if (id === "pull") void controller.pull();
    else if (id === "sync") void controller.sync();
  };
  const generate = async () => {
    const generated = await controller.generateCommitMessage();
    if (generated) setMessage(generated);
  };

  const confirmMergeAbort = () => {
    Alert.alert(
      "Abort merge?",
      "This discards the in-progress merge and restores the working tree to its state before the merge. Local merge changes will be lost.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Abort merge",
          style: "destructive",
          onPress: () => void controller.mergeAbort(),
        },
      ],
    );
  };

  return (
    <View style={styles.commitBox}>
      <ComposerSurface>
        <ComposerEditor
          ref={messageInput}
          value={message}
          onChangeText={setMessage}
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
            disabled={busy || (!staged.length && !unstaged.length)}
            onPress={() => void generate()}
            testID="git-generate-message"
          />
          <View style={styles.flex} />
          <NativeContextMenu
            label="Git actions"
            fitContent
            actions={moreActions}
            onSelect={onMoreAction}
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
          onAction={busy ? undefined : confirmMergeAbort}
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
