import React, {
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import {
  ActivityIndicator,
  FlatList,
  RefreshControl,
  StyleSheet,
  View,
  useWindowDimensions,
} from "react-native";
import type { GitController } from "@opencuria/chat-core/gitController";
import {
  bulkUnstagedGitPaths,
  commitDetailsKey,
  stagedGitChanges,
  unstagedGitChanges,
} from "@opencuria/chat-core/gitModel";
import { selectedGitRepo } from "@opencuria/chat-core/gitSnapshot";
import type { GitCommit, GitCommitFile } from "@opencuria/chat-core/gitTypes";
import { useTheme } from "../../ui/theme";
import type { WorkspaceToolProps } from "../types";
import { GitBranchSheet, type GitBranchForm } from "./GitBranchSheet";
import { GitCommitSheet } from "./GitCommitSheet";
import { GitDiffSheet, type GitDiffTarget } from "./GitDiffSheet";
import { gitControllerFor, type GitClient } from "./gitController";
import {
  GitListHeader,
  GitListRow,
  GitPlaceholder,
  type GitRowContext,
} from "./gitPanelParts";
import { gitListItems, useGitGraph } from "./gitPanelModel";
import { useGitActions, type GitMedia } from "./useGitActions";

/**
 * The panel needs only the Git parts of the client and the media cache's
 * pinning of streamed files.
 */
type GitPanelProps = Omit<WorkspaceToolProps, "client" | "media"> & {
  client: GitClient;
  media: GitMedia | null;
};

/** The workspace's Git controller, polling while the panel is shown. */
function useGitController(
  client: GitClient,
  workspaceId: string,
  active: boolean,
) {
  const controller = useMemo(
    () => gitControllerFor(client, workspaceId),
    [client, workspaceId],
  );
  const state = useSyncExternalStore(
    controller.subscribe,
    controller.getSnapshot,
  );
  useEffect(() => {
    controller.setVisible(active);
  }, [active, controller]);
  useEffect(
    () => () => {
      controller.setVisible(false);
    },
    [controller],
  );
  return { controller, state };
}

/** Fetch and refresh, with the pull-to-refresh spinner meanwhile. */
function useRefresh(controller: GitController) {
  const [refreshing, setRefreshing] = useState(false);
  const refresh = () => {
    setRefreshing(true);
    void controller.fetchAndRefresh().finally(() => {
      setRefreshing(false);
    });
  };
  return { refreshing, refresh };
}

/** The open commit, kept while a reload drops it from the visible history. */
function useSheetCommit(
  commits: GitCommit[],
  hash: string | null,
): GitCommit | null {
  const [last, setLast] = useState<GitCommit | null>(null);
  const found = hash ? (commits.find((c) => c.hash === hash) ?? null) : null;
  if (found && found !== last) setLast(found);
  if (!hash) return null;
  return found ?? (last?.hash === hash ? last : null);
}

function submitBranchForm(
  controller: GitController,
  form: GitBranchForm | null,
  name: string,
  checkout: boolean,
): Promise<boolean> {
  if (!form) return Promise.resolve(false);
  if (form.mode === "rename") return controller.renameBranch(form.branch, name);
  if (form.stash) return controller.createBranchFromStash(form.stash, name);
  return controller.createBranch(name, form.fromHash, checkout);
}

/** Everything the panel shows: list rows, their context and the sheets. */
function useGitPanel({
  client,
  workspaceId,
  active,
  media,
}: Pick<GitPanelProps, "client" | "workspaceId" | "active" | "media">) {
  const { controller, state } = useGitController(client, workspaceId, active);
  const repo = selectedGitRepo(state);
  const busy = state.busyOperation !== null;
  const changes = useMemo(
    () => ({
      staged: stagedGitChanges(repo),
      unstaged: unstagedGitChanges(repo),
    }),
    [repo],
  );
  const bulkPaths = useMemo(() => bulkUnstagedGitPaths(repo), [repo]);
  const detailsPending = Boolean(
    repo && state.detailsLoading[repo.path] && !state.repoDetails[repo.path],
  );
  const [open, setOpen] = useState({ staged: true, unstaged: true });
  const [filter, setFilter] = useState<string | null>(null);
  const [diff, setDiff] = useState<GitDiffTarget | null>(null);
  const [branchForm, setBranchForm] = useState<GitBranchForm | null>(null);
  const { width: windowWidth } = useWindowDimensions();
  const [listWidth, setListWidth] = useState(windowWidth);
  const graph = useGitGraph(repo, filter);
  const isDetached = repo?.currentBranch === null;
  const isUnborn = !repo || repo.commits.length === 0 || repo.headHash === null;
  const actions = useGitActions({
    controller,
    media,
    unstaged: changes.unstaged,
    repo,
    busy,
    isDetached,
    isUnborn,
    setDiff,
    setBranchForm,
  });
  const shown = repo !== null && !detailsPending;
  const items = useMemo(
    () =>
      shown
        ? gitListItems({ changes, open, commits: graph.commits, isUnborn })
        : [],
    [changes, graph.commits, isUnborn, open, shown],
  );
  const context: GitRowContext = {
    controller,
    repo,
    busy,
    listWidth,
    changes,
    bulkPaths,
    open,
    toggle: (side) => {
      setOpen((current) => ({ ...current, [side]: !current[side] }));
    },
    graph,
    isDetached,
    isUnborn,
    actions,
    setFilter,
    setBranchForm,
  };
  return {
    ...{ controller, state, repo, items, context, detailsPending, graph },
    ...{ diff, setDiff, branchForm, setBranchForm, setListWidth },
  };
}

type GitPanelState = ReturnType<typeof useGitPanel>;

/** The diff, commit details and branch sheets of the panel. */
function GitPanelSheets({
  panel,
}: {
  panel: GitPanelState;
}): React.JSX.Element {
  const { controller, state, repo, context, branchForm } = panel;
  const { actions } = context;
  const hash = state.expandedCommitHash;
  const commit = useSheetCommit(panel.graph.commits, hash);
  const key = repo && hash ? commitDetailsKey(repo.path, hash) : "";
  return (
    <>
      <GitDiffSheet
        target={panel.diff}
        onClose={() => {
          panel.setDiff(null);
        }}
      />
      <GitCommitSheet
        commit={commit}
        details={key ? (state.commitDetails[key] ?? null) : null}
        loading={Boolean(key && state.commitDetailsLoading[key])}
        error={key ? (state.commitDetailsError[key] ?? null) : null}
        actions={commit ? actions.commitActions(commit) : []}
        onAction={(id) => {
          if (!commit) return;
          if (id === "branch-here" || id === "stash-branch")
            controller.closeCommitDetails();
          actions.onCommitAction(commit, id);
        }}
        onRetry={() => {
          if (hash) void controller.ensureCommitDetails(hash);
        }}
        fileDiff={(row: GitCommit, file: GitCommitFile) => ({
          path: file.newPath,
          label: row.hash.slice(0, 8),
          load: () =>
            controller.commitDiff(row.hash, file.newPath, file.oldPath),
          loadImage: () =>
            actions.pinNewImage(file.newPath, { hash: row.hash }),
        })}
        onClose={() => {
          controller.closeCommitDetails();
        }}
      />
      <GitBranchSheet
        form={branchForm}
        busy={context.busy}
        onClose={() => {
          panel.setBranchForm(null);
        }}
        onSubmit={(name, checkout) =>
          submitBranchForm(controller, branchForm, name, checkout)
        }
      />
    </>
  );
}

/**
 * The webapp Git tab with native controls: repository and branch header,
 * commit box with Commit / Commit & Push and the suggested remote action,
 * Staged Changes and Changes, then the commit graph (vscode-git-graph lanes,
 * branch/remote/stash badges with their actions). Diffs and commit details
 * open in native sheets.
 */
export function GitPanel({
  client,
  workspaceId,
  active,
  media,
  bottomInset,
}: GitPanelProps): React.JSX.Element {
  const { theme } = useTheme();
  const panel = useGitPanel({ client, workspaceId, active, media });
  const { controller, state, repo, context } = panel;
  const { refreshing, refresh } = useRefresh(controller);
  if (!state.repos.length)
    return <GitPlaceholder state={state} controller={controller} />;
  return (
    <View
      style={styles.root}
      onLayout={({ nativeEvent }) => {
        panel.setListWidth(nativeEvent.layout.width);
      }}
      testID="side-panel-git"
    >
      <FlatList
        data={panel.items}
        keyExtractor={(item) => item.key}
        renderItem={({ item }) => <GitListRow item={item} context={context} />}
        ListHeaderComponent={
          <GitListHeader
            state={state}
            context={context}
            detailsPending={panel.detailsPending}
            loading={refreshing || context.busy}
            onRefresh={refresh}
          />
        }
        keyboardShouldPersistTaps="handled"
        keyboardDismissMode="on-drag"
        onEndReachedThreshold={0.6}
        onEndReached={() => {
          if (repo?.hasMore)
            void controller.loadMoreHistory(
              panel.graph.activeFilter ?? undefined,
            );
        }}
        refreshControl={
          <RefreshControl refreshing={refreshing} onRefresh={refresh} />
        }
        ListFooterComponent={
          state.historyLoading ? (
            <ActivityIndicator style={styles.footer} color={theme.subtleText} />
          ) : null
        }
        contentContainerStyle={{ paddingBottom: bottomInset + 72 }}
        initialNumToRender={30}
        windowSize={11}
        testID="git-list"
      />
      <GitPanelSheets panel={panel} />
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1 },
  footer: { padding: 16 },
});
