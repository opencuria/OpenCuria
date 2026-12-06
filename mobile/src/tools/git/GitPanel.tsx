import React, {
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import {
  ActivityIndicator,
  FlatList,
  RefreshControl,
  StyleSheet,
  Text,
  View,
  useWindowDimensions,
} from "react-native";
import {
  computeGitGraphLayout,
  filterReachableCommits,
} from "@opencuria/chat-core/gitGraph";
import {
  bulkUnstagedGitPaths,
  commitDetailsKey,
  currentGitBranch,
  gitRefTagsByHash,
  stagedGitChanges,
  unstagedGitChanges,
} from "@opencuria/chat-core/gitModel";
import {
  groupRefTags,
  type GitRefGroup,
} from "@opencuria/chat-core/gitRefGroups";
import { selectedGitRepo } from "@opencuria/chat-core/gitSnapshot";
import { insertStashCommits } from "@opencuria/chat-core/gitStash";
import type {
  GitCommit,
  GitCommitFile,
  GitFileChange,
} from "@opencuria/chat-core/gitTypes";
import { Button } from "../../ui/controls";
import { useTheme } from "../../ui/theme";
import type { WorkspaceToolProps } from "../types";
import { GitBranchSheet, type GitBranchForm } from "./GitBranchSheet";
import { GitCommitSheet } from "./GitCommitSheet";
import { GitDiffSheet, type GitDiffTarget } from "./GitDiffSheet";
import { buildGraphRows, graphColumnWidth, graphLaneCount } from "./graphRows";

import {
  ChangeRow,
  CommitRow,
  GRAPH_GRID_X,
  GRAPH_MAX_WIDTH,
  GRAPH_MIN_GRID_X,
  GRAPH_OFFSET_X,
  ROW_HEIGHT,
} from "./GitRows";
import { gitControllerFor } from "./gitController";
import { GitCommitBox } from "./GitCommitBox";
import { useGitActions } from "./useGitActions";
import { ChangesGroupRow, GraphHeader, RepositoryRow } from "./GitSections";

type Item =
  | { type: "changes-group"; key: string; side: "staged" | "unstaged" }
  | {
      type: "change";
      key: string;
      side: "staged" | "unstaged";
      change: GitFileChange;
    }
  | { type: "empty"; key: string; text: string }
  | { type: "graph-header"; key: string }
  | { type: "commit"; key: string; commit: GitCommit; index: number }
  | { type: "graph-empty"; key: string; text: string };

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
}: WorkspaceToolProps): React.JSX.Element {
  const { theme } = useTheme();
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

  const repo = selectedGitRepo(state);
  const branch = currentGitBranch(repo);
  const busy = state.busyOperation !== null;
  const staged = useMemo(() => stagedGitChanges(repo), [repo]);
  const unstaged = useMemo(() => unstagedGitChanges(repo), [repo]);
  const bulkPaths = useMemo(() => bulkUnstagedGitPaths(repo), [repo]);
  const detailsPending = Boolean(
    repo && state.detailsLoading[repo.path] && !state.repoDetails[repo.path],
  );

  const [stagedOpen, setStagedOpen] = useState(true);
  const [changesOpen, setChangesOpen] = useState(true);
  const [filter, setFilter] = useState<string | null>(null);
  const [diff, setDiff] = useState<GitDiffTarget | null>(null);
  const [branchForm, setBranchForm] = useState<GitBranchForm | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  // Rows size to the list explicitly: native context-menu hosts must never
  // let a long path or message push the row's trailing actions off screen.
  const { width: windowWidth } = useWindowDimensions();
  const [listWidth, setListWidth] = useState(windowWidth);

  // -- graph ------------------------------------------------------------------
  const activeFilter = repo?.branches.some((b) => b.name === filter)
    ? filter
    : null;
  const commits = useMemo(() => {
    if (!repo) return [];
    let base = repo.commits;
    if (activeFilter) {
      const tip = repo.branches.find((b) => b.name === activeFilter)?.tipHash;
      if (tip) base = filterReachableCommits(repo.commits, tip);
    }
    return insertStashCommits(base, repo.stashes ?? []);
  }, [activeFilter, repo]);
  const layout = useMemo(
    () => computeGitGraphLayout(commits, { headHash: repo?.headHash ?? null }),
    [commits, repo?.headHash],
  );
  const lanes = graphLaneCount(layout);
  const gridX = Math.max(
    GRAPH_MIN_GRID_X,
    Math.min(
      GRAPH_GRID_X,
      (GRAPH_MAX_WIDTH - 2 * GRAPH_OFFSET_X) / Math.max(1, lanes - 1),
    ),
  );
  const geometry = useMemo(
    () => ({ rowHeight: ROW_HEIGHT, gridX, offsetX: GRAPH_OFFSET_X }),
    [gridX],
  );
  const graphRows = useMemo(
    () => buildGraphRows(layout, geometry),
    [geometry, layout],
  );
  const graphWidth = Math.min(
    GRAPH_MAX_WIDTH,
    graphColumnWidth(lanes, geometry),
  );
  const refGroups = useMemo(() => {
    const map = new Map<string, GitRefGroup[]>();
    for (const [hash, tags] of gitRefTagsByHash(repo))
      map.set(hash, groupRefTags(tags, repo?.remotes ?? []));
    return map;
  }, [repo]);
  const isDetached = repo?.currentBranch === null;
  const isUnborn = !repo || repo.commits.length === 0 || repo.headHash === null;

  const {
    pinNewImage,
    openWorkingDiff,
    confirmDiscard,
    branchActions,
    onBranchAction,
    commitActions,
    onCommitAction,
  } = useGitActions({
    controller,
    media,
    unstaged,
    repo,
    busy,
    isDetached,
    isUnborn,
    setDiff,
    setBranchForm,
  });
  const ahead = branch?.ahead ?? 0;
  const behind = branch?.behind ?? 0;
  const refresh = async () => {
    setRefreshing(true);
    try {
      await controller.fetchAndRefresh();
    } finally {
      setRefreshing(false);
    }
  };

  const commitHash = state.expandedCommitHash;
  const openCommit = (hash: string) => void controller.openCommitDetails(hash);
  // Keep the open commit even if a reload drops it from the visible history.
  const lastSheetCommit = useRef<GitCommit | null>(null);
  const sheetCommit = commitHash
    ? (commits.find((c) => c.hash === commitHash) ??
      (lastSheetCommit.current?.hash === commitHash
        ? lastSheetCommit.current
        : null))
    : null;
  if (sheetCommit) lastSheetCommit.current = sheetCommit;
  const sheetKey =
    repo && commitHash ? commitDetailsKey(repo.path, commitHash) : "";

  // -- list -----------------------------------------------------------------------
  const items = useMemo<Item[]>(() => {
    const list: Item[] = [];
    if (!repo || detailsPending) return list;
    list.push({ type: "changes-group", key: "group-staged", side: "staged" });
    if (stagedOpen) {
      for (const change of staged)
        list.push({
          type: "change",
          key: `s:${change.path}`,
          side: "staged",
          change,
        });
      if (!staged.length)
        list.push({
          type: "empty",
          key: "empty-staged",
          text: "No staged changes",
        });
    }
    list.push({
      type: "changes-group",
      key: "group-changes",
      side: "unstaged",
    });
    if (changesOpen) {
      for (const change of unstaged)
        list.push({
          type: "change",
          key: `u:${change.path}`,
          side: "unstaged",
          change,
        });
      if (!unstaged.length)
        list.push({ type: "empty", key: "empty-changes", text: "No changes" });
    }
    list.push({ type: "graph-header", key: "graph-header" });
    if (!commits.length)
      list.push({
        type: "graph-empty",
        key: "graph-empty",
        text: isUnborn
          ? "No commits yet — commit something to start the history"
          : "No commits to show",
      });
    commits.forEach((row, index) =>
      list.push({ type: "commit", key: `c:${row.hash}`, commit: row, index }),
    );
    return list;
  }, [
    changesOpen,
    commits,
    detailsPending,
    isUnborn,
    repo,
    staged,
    stagedOpen,
    unstaged,
  ]);

  const renderItem = ({ item }: { item: Item }) => {
    switch (item.type) {
      case "changes-group": {
        const isStaged = item.side === "staged";
        const open = isStaged ? stagedOpen : changesOpen;
        const count = isStaged ? staged.length : unstaged.length;
        return (
          <ChangesGroupRow
            isStaged={isStaged}
            open={open}
            count={count}
            busy={busy}
            onToggle={() => {
              isStaged ? setStagedOpen(!open) : setChangesOpen(!open);
            }}
            onUnstageAll={
              isStaged && staged.length
                ? () => void controller.unstageAll()
                : undefined
            }
            onDiscardAll={
              !isStaged && bulkPaths.length
                ? () => {
                    confirmDiscard([...bulkPaths]);
                  }
                : undefined
            }
            onStageAll={
              !isStaged && bulkPaths.length
                ? () => void controller.stageAll()
                : undefined
            }
          />
        );
      }
      case "change":
        return (
          <ChangeRow
            change={item.change}
            side={item.side}
            width={listWidth}
            busy={busy}
            onOpen={() => {
              openWorkingDiff(item.change, item.side);
            }}
            onStage={() => void controller.stage(item.change.path)}
            onUnstage={() => void controller.unstage(item.change.path)}
            onDiscard={() => {
              confirmDiscard([item.change.path]);
            }}
          />
        );
      case "empty":
        return (
          <Text style={[styles.emptyRow, { color: theme.subtleText }]}>
            {item.text}
          </Text>
        );
      case "graph-header":
        return (
          <GraphHeader
            repo={repo}
            activeFilter={activeFilter}
            onFilter={setFilter}
            createDisabled={isUnborn || busy}
            onCreateBranch={() => {
              setBranchForm({
                mode: "create",
                fromHash: repo?.headHash ?? "",
                baseLabel: repo?.currentBranch ?? "HEAD",
              });
            }}
          />
        );
      case "graph-empty":
        return (
          <Text style={[styles.graphEmpty, { color: theme.subtleText }]}>
            {item.text}
          </Text>
        );
      case "commit": {
        const row = item.commit;
        const groups = refGroups.get(row.hash) ?? [];
        return (
          <CommitRow
            commit={row}
            width={listWidth}
            graph={graphRows[item.index]}
            graphWidth={graphWidth}
            groups={
              isDetached && row.hash === repo?.headHash
                ? [
                    {
                      key: "head:HEAD",
                      local: { name: "HEAD", current: true },
                      remotes: [],
                      isHead: true,
                    },
                    ...groups,
                  ]
                : groups
            }
            isHead={row.hash === repo?.headHash}
            actions={commitActions(row)}
            branchActions={branchActions}
            onBranchAction={onBranchAction}
            onAction={(id) => {
              onCommitAction(row, id);
            }}
            onPress={() => {
              openCommit(row.hash);
            }}
          />
        );
      }
    }
  };

  // -- states -----------------------------------------------------------------------
  if (
    !state.repos.length &&
    (state.loading || (!state.loaded && !state.error))
  ) {
    return (
      <View style={styles.center} testID="git-loading">
        <ActivityIndicator color={theme.subtleText} />
      </View>
    );
  }
  if (!state.repos.length) {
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
          onPress={() => void controller.refresh()}
          style={{ alignSelf: "center" }}
          testID="git-retry"
        />
      </View>
    );
  }

  const header = (
    <View>
      <RepositoryRow
        state={state}
        repo={repo}
        ahead={ahead}
        behind={behind}
        loading={refreshing || busy}
        onSelectRepo={(id) => {
          controller.selectRepo(id);
        }}
        onRefresh={() => void refresh()}
      />

      {detailsPending ? null : (
        <GitCommitBox
          controller={controller}
          state={state}
          repo={repo}
          staged={staged}
          unstaged={unstaged}
          bulkPaths={bulkPaths}
          busy={busy}
          isDetached={isDetached}
        />
      )}
      {detailsPending ? (
        <View style={styles.detailsLoading} testID="git-details-loading">
          <ActivityIndicator color={theme.subtleText} />
        </View>
      ) : null}
    </View>
  );

  return (
    <View
      style={styles.root}
      onLayout={({ nativeEvent }) => {
        setListWidth(nativeEvent.layout.width);
      }}
      testID="side-panel-git"
    >
      <FlatList
        data={items}
        keyExtractor={(item) => item.key}
        renderItem={renderItem}
        ListHeaderComponent={header}
        keyboardShouldPersistTaps="handled"
        keyboardDismissMode="on-drag"
        onEndReachedThreshold={0.6}
        onEndReached={() => {
          if (repo?.hasMore)
            void controller.loadMoreHistory(activeFilter ?? undefined);
        }}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => void refresh()}
          />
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
      <GitDiffSheet
        target={diff}
        onClose={() => {
          setDiff(null);
        }}
      />
      <GitCommitSheet
        commit={sheetCommit}
        details={sheetKey ? (state.commitDetails[sheetKey] ?? null) : null}
        loading={Boolean(sheetKey && state.commitDetailsLoading[sheetKey])}
        error={sheetKey ? (state.commitDetailsError[sheetKey] ?? null) : null}
        actions={sheetCommit ? commitActions(sheetCommit) : []}
        onAction={(id) => {
          if (!sheetCommit) return;
          if (id === "branch-here" || id === "stash-branch")
            controller.closeCommitDetails();
          onCommitAction(sheetCommit, id);
        }}
        onRetry={() =>
          commitHash && void controller.ensureCommitDetails(commitHash)
        }
        fileDiff={(row: GitCommit, file: GitCommitFile) => ({
          path: file.newPath,
          label: row.hash.slice(0, 8),
          load: () =>
            controller.commitDiff(row.hash, file.newPath, file.oldPath),
          loadImage: () => pinNewImage(file.newPath, { hash: row.hash }),
        })}
        onClose={() => {
          controller.closeCommitDetails();
        }}
      />
      <GitBranchSheet
        form={branchForm}
        busy={busy}
        onClose={() => {
          setBranchForm(null);
        }}
        onSubmit={(name, checkout) => {
          const form = branchForm;
          if (!form) return Promise.resolve(false);
          if (form.mode === "rename")
            return controller.renameBranch(form.branch, name);
          if (form.stash)
            return controller.createBranchFromStash(form.stash, name);
          return controller.createBranch(name, form.fromHash, checkout);
        }}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1 },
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
  footer: { padding: 16 },
});
