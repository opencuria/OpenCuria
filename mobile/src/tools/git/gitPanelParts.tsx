import React from "react";
import { ActivityIndicator, StyleSheet, Text, View } from "react-native";
import type { GitController } from "@opencuria/chat-core/gitController";
import { currentGitBranch } from "@opencuria/chat-core/gitModel";
import type { GitSnapshot } from "@opencuria/chat-core/gitSnapshot";
import type { GitFileChange, GitRepo } from "@opencuria/chat-core/gitTypes";
import { Button } from "../../ui/controls";
import { useTheme } from "../../ui/theme";
import type { GitBranchForm } from "./GitBranchSheet";
import { GitCommitBox } from "./GitCommitBox";
import { commitBadges, type GitGraph, type GitListItem } from "./gitPanelModel";
import { ChangeRow, CommitRow } from "./GitRows";
import { ChangesGroupRow, GraphHeader, RepositoryRow } from "./GitSections";
import type { useGitActions } from "./useGitActions";

type Side = "staged" | "unstaged";

/** What the rows of the Git list act on. */
export interface GitRowContext {
  controller: GitController;
  repo: GitRepo | null;
  busy: boolean;
  /** Rows size to the list: long paths never push their actions away. */
  listWidth: number;
  changes: Record<Side, GitFileChange[]>;
  bulkPaths: readonly string[];
  open: Record<Side, boolean>;
  toggle: (side: Side) => void;
  graph: GitGraph;
  isDetached: boolean;
  isUnborn: boolean;
  actions: ReturnType<typeof useGitActions>;
  setFilter: (branch: string | null) => void;
  setBranchForm: (form: GitBranchForm | null) => void;
}

function ChangesGroupItem({
  side,
  context,
}: {
  side: Side;
  context: GitRowContext;
}): React.JSX.Element {
  const { controller, bulkPaths } = context;
  const isStaged = side === "staged";
  const canBulk = !isStaged && bulkPaths.length > 0;
  return (
    <ChangesGroupRow
      isStaged={isStaged}
      open={context.open[side]}
      count={context.changes[side].length}
      busy={context.busy}
      onToggle={() => {
        context.toggle(side);
      }}
      onUnstageAll={
        isStaged && context.changes.staged.length
          ? () => {
              void controller.unstageAll();
            }
          : undefined
      }
      onDiscardAll={
        canBulk
          ? () => {
              context.actions.confirmDiscard([...bulkPaths]);
            }
          : undefined
      }
      onStageAll={
        canBulk
          ? () => {
              void controller.stageAll();
            }
          : undefined
      }
    />
  );
}

function ChangeItem({
  item,
  context,
}: {
  item: Extract<GitListItem, { type: "change" }>;
  context: GitRowContext;
}): React.JSX.Element {
  const { controller, actions } = context;
  const path = item.change.path;
  return (
    <ChangeRow
      change={item.change}
      side={item.side}
      width={context.listWidth}
      busy={context.busy}
      onOpen={() => {
        actions.openWorkingDiff(item.change, item.side);
      }}
      onStage={() => {
        void controller.stage(path);
      }}
      onUnstage={() => {
        void controller.unstage(path);
      }}
      onDiscard={() => {
        actions.confirmDiscard([path]);
      }}
    />
  );
}

function GraphHeaderItem({
  context,
}: {
  context: GitRowContext;
}): React.JSX.Element {
  const { repo } = context;
  return (
    <GraphHeader
      repo={repo}
      activeFilter={context.graph.activeFilter}
      onFilter={context.setFilter}
      createDisabled={context.isUnborn || context.busy}
      onCreateBranch={() => {
        context.setBranchForm({
          mode: "create",
          fromHash: repo?.headHash ?? "",
          baseLabel: repo?.currentBranch ?? "HEAD",
        });
      }}
    />
  );
}

function CommitItem({
  item,
  context,
}: {
  item: Extract<GitListItem, { type: "commit" }>;
  context: GitRowContext;
}): React.JSX.Element {
  const { actions, graph, repo } = context;
  const commit = item.commit;
  const headHash = repo?.headHash ?? null;
  return (
    <CommitRow
      commit={commit}
      width={context.listWidth}
      graph={graph.rows[item.index]}
      graphWidth={graph.width}
      groups={commitBadges(graph, commit, context.isDetached ? headHash : null)}
      isHead={commit.hash === headHash}
      actions={actions.commitActions(commit)}
      branchActions={actions.branchActions}
      onBranchAction={actions.onBranchAction}
      onAction={(id) => {
        actions.onCommitAction(commit, id);
      }}
      onPress={() => {
        void context.controller.openCommitDetails(commit.hash);
      }}
    />
  );
}

/** One row of the Git list. */
export function GitListRow({
  item,
  context,
}: {
  item: GitListItem;
  context: GitRowContext;
}): React.JSX.Element {
  const { theme } = useTheme();
  switch (item.type) {
    case "changes-group":
      return <ChangesGroupItem side={item.side} context={context} />;
    case "change":
      return <ChangeItem item={item} context={context} />;
    case "empty":
      return (
        <Text style={[styles.emptyRow, { color: theme.subtleText }]}>
          {item.text}
        </Text>
      );
    case "graph-header":
      return <GraphHeaderItem context={context} />;
    case "graph-empty":
      return (
        <Text style={[styles.graphEmpty, { color: theme.subtleText }]}>
          {item.text}
        </Text>
      );
    case "commit":
      return <CommitItem item={item} context={context} />;
  }
}

/** Loading, or no repository (with the error, if any); null once loaded. */
export function GitPlaceholder({
  state,
  controller,
}: {
  state: GitSnapshot;
  controller: GitController;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (state.repos.length) return null;
  if (state.loading || (!state.loaded && !state.error))
    return (
      <View style={styles.center} testID="git-loading">
        <ActivityIndicator color={theme.subtleText} />
      </View>
    );
  return (
    <View
      style={styles.center}
      testID={state.error ? "git-error" : "git-empty"}
    >
      <Text
        style={[
          styles.centerText,
          { color: state.error ? theme.danger : theme.mutedText },
        ]}
      >
        {state.error ?? "No git repositories found in this workspace."}
      </Text>
      <Button
        title={state.error ? "Retry" : "Refresh"}
        compact
        onPress={() => {
          void controller.refresh();
        }}
        style={{ alignSelf: "center" }}
        testID="git-retry"
      />
    </View>
  );
}

/** Repository row, then the commit box once the repository's details are in. */
export function GitListHeader({
  state,
  context,
  detailsPending,
  loading,
  onRefresh,
}: {
  state: GitSnapshot;
  context: GitRowContext;
  detailsPending: boolean;
  loading: boolean;
  onRefresh: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { controller, repo } = context;
  const branch = currentGitBranch(repo);
  return (
    <View>
      <RepositoryRow
        state={state}
        repo={repo}
        ahead={branch?.ahead ?? 0}
        behind={branch?.behind ?? 0}
        loading={loading}
        onSelectRepo={(id) => {
          controller.selectRepo(id);
        }}
        onRefresh={onRefresh}
      />
      {detailsPending ? (
        <View style={styles.detailsLoading} testID="git-details-loading">
          <ActivityIndicator color={theme.subtleText} />
        </View>
      ) : (
        <GitCommitBox
          controller={controller}
          state={state}
          repo={repo}
          staged={context.changes.staged}
          unstaged={context.changes.unstaged}
          bulkPaths={context.bulkPaths}
          busy={context.busy}
          isDetached={context.isDetached}
        />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  center: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: 12,
    padding: 32,
  },
  centerText: { fontSize: 15, textAlign: "center" },
  detailsLoading: { paddingVertical: 32, alignItems: "center" },
  emptyRow: { paddingHorizontal: 40, paddingVertical: 8, fontSize: 13 },
  graphEmpty: { textAlign: "center", padding: 24, fontSize: 13 },
});
