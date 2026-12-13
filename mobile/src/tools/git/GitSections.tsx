import React from "react";
import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import {
  ArrowDown,
  ArrowUp,
  ChevronDown,
  ChevronRight,
  GitBranch,
  GitBranchPlus,
  Minus,
  Plus,
  RefreshCw,
  Undo2,
} from "lucide-react-native";
import type { GitRepo } from "@opencuria/chat-core/gitTypes";
import type { GitSnapshot } from "@opencuria/chat-core/gitSnapshot";
import { IconButton } from "../../ui/controls";
import { NativeMenu } from "../../ui/NativeMenu";
import { PickerPill } from "../../ui/PickerPill";
import { useTheme } from "../../ui/theme";

import { RowAction } from "./GitRows";

/** "Staged Changes" or "Changes": toggle, count and the bulk actions. */
export function ChangesGroupRow({
  isStaged,
  open,
  count,
  busy,
  onToggle,
  onUnstageAll,
  onDiscardAll,
  onStageAll,
}: {
  isStaged: boolean;
  open: boolean;
  count: number;
  busy: boolean;
  onToggle: () => void;
  /** Bulk actions; undefined hides them. */
  onUnstageAll?: (() => void) | undefined;
  onDiscardAll?: (() => void) | undefined;
  onStageAll?: (() => void) | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.groupRow}>
      <Pressable
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
        accessibilityLabel={`${isStaged ? "Staged Changes" : "Changes"}, ${String(count)}`}
        onPress={onToggle}
        style={styles.groupToggle}
        testID={isStaged ? "git-staged-trigger" : "git-changes-trigger"}
      >
        {open ? (
          <ChevronDown size={15} color={theme.mutedText} />
        ) : (
          <ChevronRight size={15} color={theme.mutedText} />
        )}
        <Text style={[styles.groupTitle, { color: theme.text }]}>
          {isStaged ? "Staged Changes" : "Changes"}
        </Text>
        <Text style={[styles.count, { color: theme.subtleText }]}>{count}</Text>
      </Pressable>
      {onUnstageAll ? (
        <RowAction
          label="Unstage All Changes"
          disabled={busy}
          onPress={onUnstageAll}
          testID="git-unstage-all"
        >
          <Minus size={17} color={theme.mutedText} />
        </RowAction>
      ) : null}
      {onDiscardAll ? (
        <RowAction
          label="Discard All Changes"
          disabled={busy}
          onPress={onDiscardAll}
          testID="git-discard-all"
        >
          <Undo2 size={16} color={theme.mutedText} />
        </RowAction>
      ) : null}
      {onStageAll ? (
        <RowAction
          label="Stage All Changes"
          disabled={busy}
          onPress={onStageAll}
          testID="git-stage-all"
        >
          <Plus size={17} color={theme.mutedText} />
        </RowAction>
      ) : null}
    </View>
  );
}

/** Branch filter of the commit graph and "Create branch". */
export function GraphHeader({
  repo,
  activeFilter,
  onFilter,
  createDisabled,
  onCreateBranch,
}: {
  repo: GitRepo | null;
  activeFilter: string | null;
  onFilter: (branch: string | null) => void;
  createDisabled: boolean;
  onCreateBranch: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      style={[
        styles.graphHeader,
        { backgroundColor: theme.background, borderColor: theme.border },
      ]}
    >
      <NativeMenu
        label="Show branch"
        actions={[
          {
            id: "",
            title: "All branches",
            selected: activeFilter === null,
          },
          ...(repo?.branches ?? []).map((b) => ({
            id: b.name,
            title: b.name,
            selected: activeFilter === b.name,
          })),
        ]}
        onSelect={(id) => {
          onFilter(id || null);
        }}
        style={styles.filterMenu}
        testID="git-graph-filter"
      >
        <View style={[styles.pill, { borderColor: theme.border }]}>
          <GitBranch size={14} color={theme.mutedText} />
          <Text
            numberOfLines={1}
            style={[styles.pillText, { color: theme.text }]}
          >
            {activeFilter ?? "All branches"}
          </Text>
          <ChevronDown size={14} color={theme.subtleText} />
        </View>
      </NativeMenu>
      <View style={styles.flex} />
      <IconButton
        label="Create branch"
        symbol="plus"
        icon={<GitBranchPlus size={18} color={theme.text} />}
        tone="quiet"
        disabled={createDisabled}
        onPress={onCreateBranch}
        testID="git-create-branch"
      />
    </View>
  );
}

/** Commits to push (up) or pull (down); nothing when there are none. */
function CommitCounter({
  count,
  direction,
}: {
  count: number;
  direction: "push" | "pull";
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (count <= 0) return null;
  const Arrow = direction === "push" ? ArrowUp : ArrowDown;
  return (
    <View
      style={styles.counter}
      accessible
      accessibilityLabel={`${String(count)} ${count === 1 ? "commit" : "commits"} to ${direction}`}
      testID={direction === "push" ? "git-ahead" : "git-behind"}
    >
      <Text style={[styles.counterText, { color: theme.mutedText }]}>
        {count}
      </Text>
      <Arrow size={13} color={theme.mutedText} />
    </View>
  );
}

/** The selected repository with its branch, and the repository menu. */
function RepositoryPicker({
  state,
  repo,
  onSelectRepo,
}: {
  state: GitSnapshot;
  repo: GitRepo | null;
  onSelectRepo: (id: string) => void;
}): React.JSX.Element {
  const branch = repo?.currentBranch;
  const name = repo?.name ?? "";
  return (
    <PickerPill
      value={name}
      detail={branch ?? repo?.headHash?.slice(0, 7)}
      accessibilityLabel={`Repository ${name}, ${
        branch ? `branch ${branch}` : "detached HEAD"
      }`}
      menu={{
        title: "Repository",
        actions: state.repos.map((item) => ({
          id: item.id,
          title: item.currentBranch
            ? `${item.name} (${item.currentBranch})`
            : item.name,
          selected: item.id === state.selectedRepoId,
        })),
        onSelect: onSelectRepo,
      }}
      style={styles.repoPicker}
      testID="git-repo-select"
    />
  );
}

/** Repository picker with branch, ahead/behind counters and fetch. */
export function RepositoryRow({
  state,
  repo,
  ahead,
  behind,
  loading,
  onSelectRepo,
  onRefresh,
}: {
  state: GitSnapshot;
  repo: GitRepo | null;
  ahead: number;
  behind: number;
  loading: boolean;
  onSelectRepo: (id: string) => void;
  onRefresh: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.repoRow}>
      <GitBranch size={16} color={theme.mutedText} />
      <RepositoryPicker state={state} repo={repo} onSelectRepo={onSelectRepo} />
      <CommitCounter count={ahead} direction="push" />
      <CommitCounter count={behind} direction="pull" />
      <View style={styles.flex} />
      {loading ? (
        <View
          style={styles.reload}
          accessible
          accessibilityLabel={
            state.busyOperation ? `Running ${state.busyOperation}` : "Loading"
          }
          testID="git-loading-indicator"
        >
          <ActivityIndicator size="small" color={theme.mutedText} />
        </View>
      ) : (
        <IconButton
          label="Fetch and refresh"
          symbol="arrow.clockwise"
          icon={<RefreshCw size={18} color={theme.mutedText} />}
          tone="quiet"
          onPress={onRefresh}
          testID="git-refresh"
        />
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  repoRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    minHeight: 48,
    paddingLeft: 18,
    paddingRight: 8,
  },
  repoPicker: { marginLeft: 2 },
  counter: { flexDirection: "row", alignItems: "center", marginLeft: 4 },
  counterText: { fontSize: 14, fontVariant: ["tabular-nums"] },
  reload: {
    width: 44,
    height: 44,
    alignItems: "center",
    justifyContent: "center",
  },
  groupRow: {
    flexDirection: "row",
    alignItems: "center",
    paddingLeft: 12,
    paddingRight: 8,
    minHeight: 40,
    marginTop: 6,
  },
  groupToggle: {
    flex: 1,
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    minHeight: 40,
  },
  groupTitle: { fontSize: 15, fontWeight: "600" },
  count: { fontSize: 13, fontVariant: ["tabular-nums"] },
  graphHeader: {
    flexDirection: "row",
    alignItems: "center",
    paddingLeft: 12,
    paddingRight: 8,
    minHeight: 48,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderBottomWidth: StyleSheet.hairlineWidth,
    marginTop: 12,
  },
  filterMenu: { minHeight: 36, maxWidth: "70%" },
  pill: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: 10,
    paddingHorizontal: 10,
    minHeight: 34,
  },
  pillText: { fontSize: 14, flexShrink: 1 },
});
