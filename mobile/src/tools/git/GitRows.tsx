/** Rows of the Git panel: changed files and commits with graph and ref badges. */
import React, { memo } from "react";
import { Platform, Pressable, StyleSheet, Text, View } from "react-native";
import Svg, { Circle, Path } from "react-native-svg";
import * as Clipboard from "expo-clipboard";
import { Archive, GitBranch, Minus, Plus, Undo2 } from "lucide-react-native";
import { formatTimeAgo } from "@opencuria/chat-core/conversationGroups";
import { GIT_STATUS_LABELS } from "@opencuria/chat-core/gitModel";
import type { GitRefGroup } from "@opencuria/chat-core/gitRefGroups";
import type { GitCommit, GitFileChange } from "@opencuria/chat-core/gitTypes";
import { NativeContextMenu } from "../../ui/ContextMenu";
import { NativeMenu, type NativeMenuAction } from "../../ui/NativeMenu";
import { useTheme, type OpenCuriaTheme } from "../../ui/theme";
import { WorkspaceFileIcon } from "../../components/WorkspaceFileIcon";
import {
  branchActiveForeground,
  branchColor,
  dirName,
  fileName,
  statusColor,
} from "./gitStyle";
import type { GraphRow } from "./graphRows";

export const ROW_HEIGHT = 36;
export const GRAPH_GRID_X = 14;
export const GRAPH_OFFSET_X = 14;
export const GRAPH_MIN_GRID_X = 8;
/** The graph column never takes more than this many points. */
export const GRAPH_MAX_WIDTH = 132;
const NODE_RADIUS = 4.5;

/** Compact inline action in a list row (stage, unstage, discard). */
export function RowAction({
  label,
  disabled,
  onPress,
  children,
  testID,
}: React.PropsWithChildren<{
  label: string;
  disabled?: boolean;
  onPress: () => void;
  testID?: string;
}>) {
  const { theme } = useTheme();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      accessibilityState={{ disabled: Boolean(disabled) }}
      disabled={disabled}
      onPress={onPress}
      hitSlop={4}
      android_ripple={{
        color: theme.controlFill,
        borderless: true,
        radius: 18,
      }}
      style={({ pressed }) => [
        styles.rowAction,
        { opacity: disabled ? 0.4 : pressed ? 0.5 : 1 },
      ]}
      testID={testID}
    >
      {children}
    </Pressable>
  );
}

interface ChangeHandlers {
  onOpen: () => void;
  onStage: () => void;
  onUnstage: () => void;
  onDiscard: () => void;
}

/** The context menu of a change: open, stage or unstage, discard, copy. */
function changeActions(
  staged: boolean,
  conflicted: boolean,
  busy: boolean,
): NativeMenuAction[] {
  const unstage: NativeMenuAction = {
    id: "unstage",
    title: "Unstage Changes",
    symbol: "minus",
    disabled: busy,
  };
  const stageAndDiscard: NativeMenuAction[] = [
    { id: "stage", title: "Stage Changes", symbol: "plus", disabled: busy },
    {
      id: "discard",
      title: "Discard Changes",
      symbol: "arrow.uturn.backward",
      destructive: true,
      disabled: busy,
    },
  ];
  const sideActions = staged ? [unstage] : conflicted ? [] : stageAndDiscard;
  return [
    { id: "open", title: "Open Changes", symbol: "doc.text.magnifyingglass" },
    ...sideActions,
    { id: "copy", title: "Copy Path", symbol: "doc.on.doc" },
  ];
}

/** The inline actions of a change: unstage, or discard and stage. */
function ChangeRowActions({
  staged,
  conflicted,
  busy,
  handlers,
}: {
  staged: boolean;
  conflicted: boolean;
  busy: boolean;
  handlers: ChangeHandlers;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  if (staged)
    return (
      <RowAction
        label="Unstage Changes"
        disabled={busy}
        onPress={handlers.onUnstage}
        testID="git-unstage-file"
      >
        <Minus size={17} color={theme.mutedText} />
      </RowAction>
    );
  if (conflicted) return null;
  return (
    <>
      <RowAction
        label="Discard Changes"
        disabled={busy}
        onPress={handlers.onDiscard}
        testID="git-discard-file"
      >
        <Undo2 size={16} color={theme.mutedText} />
      </RowAction>
      <RowAction
        label="Stage Changes"
        disabled={busy}
        onPress={handlers.onStage}
        testID="git-stage-file"
      >
        <Plus size={17} color={theme.mutedText} />
      </RowAction>
    </>
  );
}

function ChangeName({ path }: { path: string }): React.JSX.Element {
  const { theme } = useTheme();
  const folder = dirName(path);
  return (
    <Text
      numberOfLines={1}
      ellipsizeMode="tail"
      style={[styles.changeName, { color: theme.text }]}
    >
      {fileName(path)}
      {folder ? (
        <Text style={{ color: theme.subtleText }}>{`  ${folder}`}</Text>
      ) : null}
    </Text>
  );
}

export const ChangeRow = memo(function ChangeRow({
  change,
  side,
  width,
  busy,
  ...handlers
}: {
  change: GitFileChange;
  side: "staged" | "unstaged";
  width: number;
  busy: boolean;
} & ChangeHandlers) {
  const { theme } = useTheme();
  const staged = side === "staged";
  const conflicted = change.conflict !== null;
  const selectHandlers: Partial<Record<string, () => void>> = {
    open: handlers.onOpen,
    stage: handlers.onStage,
    unstage: handlers.onUnstage,
    discard: handlers.onDiscard,
    copy: () => void Clipboard.setStringAsync(change.path),
  };
  return (
    <NativeContextMenu
      label={change.path}
      actions={changeActions(staged, conflicted, busy)}
      onSelect={(id) => selectHandlers[id]?.()}
    >
      {(showMenu) => (
        <Pressable
          accessibilityRole="button"
          accessibilityLabel={`${change.path}, ${GIT_STATUS_LABELS[change.status]}`}
          accessibilityHint="Shows the changes"
          onPress={handlers.onOpen}
          onLongPress={showMenu}
          android_ripple={{ color: theme.controlFill }}
          style={({ pressed }) => [
            styles.changeRow,
            { width },
            pressed && Platform.OS === "ios"
              ? { backgroundColor: theme.controlFill }
              : null,
          ]}
          testID={staged ? "git-staged-file" : "git-changed-file"}
        >
          <WorkspaceFileIcon path={change.path} size={18} />
          <ChangeName path={change.path} />
          <ChangeRowActions
            staged={staged}
            conflicted={conflicted}
            busy={busy}
            handlers={handlers}
          />
          <Text
            style={[
              styles.status,
              { color: statusColor(theme, change.status) },
            ]}
          >
            {change.status}
          </Text>
        </Pressable>
      )}
    </NativeContextMenu>
  );
});

const GraphCell = memo(function GraphCell({
  row,
  width,
}: {
  row: GraphRow | undefined;
  width: number;
}) {
  const { theme } = useTheme();
  if (!row) return <View style={{ width }} />;
  const node = row.node;
  return (
    <Svg
      width={width}
      height={ROW_HEIGHT}
      style={{ width, height: ROW_HEIGHT }}
    >
      {row.paths.map((path, index) => (
        <React.Fragment key={index}>
          <Path
            d={path.d}
            stroke={theme.background}
            strokeOpacity={0.75}
            strokeWidth={4}
            fill="none"
          />
          <Path
            d={path.d}
            stroke={branchColor(theme, path.colour)}
            strokeWidth={2}
            fill="none"
          />
        </React.Fragment>
      ))}
      {node ? (
        <Circle
          cx={node.cx}
          cy={ROW_HEIGHT / 2}
          r={NODE_RADIUS}
          fill={
            node.current ? theme.background : branchColor(theme, node.colour)
          }
          stroke={branchColor(theme, node.colour)}
          strokeWidth={node.current ? 2 : 1}
        />
      ) : null}
    </Svg>
  );
});

function StashBadge({ selector }: { selector: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      pointerEvents="none"
      style={[
        styles.badge,
        styles.stashBadge,
        { borderColor: theme.subtleText },
      ]}
    >
      <Archive size={11} color={theme.mutedText} />
      <Text style={[styles.badgeText, { color: theme.mutedText }]}>
        {selector.replace(/^stash/, "")}
      </Text>
    </View>
  );
}

interface CommitRowProps {
  commit: GitCommit;
  width: number;
  graph: GraphRow | undefined;
  graphWidth: number;
  groups: GitRefGroup[];
  isHead: boolean;
  actions: NativeMenuAction[];
  branchActions: (group: GitRefGroup) => NativeMenuAction[];
  onBranchAction: (id: string) => void;
  onAction: (id: string) => void;
  onPress: () => void;
}

/** Stash and branch badges, then the commit message. */
function CommitBody({
  commit,
  groups,
  colour,
  isHead,
  branchActions,
  onBranchAction,
}: Pick<
  CommitRowProps,
  "commit" | "groups" | "isHead" | "branchActions" | "onBranchAction"
> & { colour: number }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.commitBody} pointerEvents="box-none">
      {commit.stash ? <StashBadge selector={commit.stash.selector} /> : null}
      {groups.map((group) => (
        <RefBadge
          key={group.key}
          group={group}
          colour={colour}
          actions={group.isHead ? [] : branchActions(group)}
          onAction={onBranchAction}
        />
      ))}
      <View style={styles.commitMessageBox} pointerEvents="none">
        <Text
          numberOfLines={1}
          ellipsizeMode="tail"
          style={[
            styles.commitMessage,
            { color: theme.text },
            isHead && styles.bold,
          ]}
        >
          {commit.message}
        </Text>
      </View>
    </View>
  );
}

/** A stash's node is drawn hollow, like the current commit's. */
function rowGraph(commit: GitCommit, graph: GraphRow | undefined) {
  return commit.stash && graph?.node
    ? { ...graph, node: { ...graph.node, current: true } }
    : graph;
}

export const CommitRow = memo(function CommitRow(props: CommitRowProps) {
  const { commit, graph, onPress } = props;
  const { theme } = useTheme();
  const time = formatTimeAgo(commit.timestamp);
  return (
    <NativeContextMenu
      label={commit.stash?.selector ?? commit.hash.slice(0, 8)}
      actions={props.actions}
      onSelect={props.onAction}
    >
      {(showMenu) => (
        // Badges open their own menus, so the row press sits behind the
        // content instead of wrapping it.
        <View style={[styles.commitRow, { width: props.width }]}>
          <Pressable
            accessibilityRole="button"
            accessibilityLabel={`${commit.message}, ${commit.author}, ${time}`}
            accessibilityHint="Shows the commit details"
            onPress={onPress}
            onLongPress={showMenu}
            android_ripple={{ color: theme.controlFill }}
            style={({ pressed }) => [
              StyleSheet.absoluteFill,
              pressed && Platform.OS === "ios"
                ? { backgroundColor: theme.controlFill }
                : null,
            ]}
            testID="git-graph-row"
          />
          <View pointerEvents="none">
            <GraphCell row={rowGraph(commit, graph)} width={props.graphWidth} />
          </View>
          <CommitBody {...props} colour={graph?.node?.colour ?? 0} />
          <View pointerEvents="none" style={styles.dateBox}>
            <Text
              numberOfLines={1}
              style={[styles.date, { color: theme.subtleText }]}
            >
              {time}
            </Text>
          </View>
        </View>
      )}
    </NativeContextMenu>
  );
});

function badgeStyle(theme: OpenCuriaTheme, group: GitRefGroup, colour: number) {
  if (!group.local)
    return {
      borderColor: theme.border,
      color: theme.mutedText,
      backgroundColor: "transparent",
    };
  const color = branchColor(theme, colour);
  if (group.local.current)
    return {
      borderColor: color,
      color: branchActiveForeground(theme),
      backgroundColor: color,
    };
  return { borderColor: color, color, backgroundColor: `${color}1F` };
}

function RefBadge({
  group,
  colour,
  actions,
  onAction,
}: {
  group: GitRefGroup;
  colour: number;
  actions: NativeMenuAction[];
  onAction: (id: string) => void;
}) {
  const { theme } = useTheme();
  const style = badgeStyle(theme, group, colour);
  const label = group.local?.name ?? group.remotes[0]?.full ?? group.key;
  const badge = (
    <View
      style={[
        styles.badge,
        {
          borderColor: style.borderColor,
          backgroundColor: style.backgroundColor,
        },
      ]}
    >
      <GitBranch size={11} color={style.color} />
      <Text
        numberOfLines={1}
        style={[
          styles.badgeText,
          { color: style.color },
          group.local?.current && styles.bold,
        ]}
      >
        {label}
      </Text>
      {group.local
        ? group.remotes.map((chip) => (
            <Text
              key={chip.full}
              style={[
                styles.remoteChip,
                { color: style.color, borderLeftColor: `${style.color}66` },
              ]}
            >
              {chip.remote}
            </Text>
          ))
        : null}
    </View>
  );
  if (!actions.length) return <View pointerEvents="none">{badge}</View>;
  return (
    <NativeMenu
      label={label}
      actions={actions}
      onSelect={onAction}
      style={styles.badgeMenu}
      testID={`git-branch-tag-${label}`}
    >
      {badge}
    </NativeMenu>
  );
}

const styles = StyleSheet.create({
  bold: { fontWeight: "600" },
  rowAction: {
    width: 36,
    height: 36,
    alignItems: "center",
    justifyContent: "center",
  },
  changeRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    minHeight: 44,
    paddingLeft: 18,
    paddingRight: 12,
  },
  changeName: { flex: 1, flexShrink: 1, minWidth: 0, fontSize: 15 },
  status: { width: 16, textAlign: "center", fontSize: 12, fontWeight: "700" },
  commitRow: {
    flexDirection: "row",
    alignItems: "center",
    height: ROW_HEIGHT,
    paddingRight: 12,
  },
  commitBody: {
    flex: 1,
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
    minWidth: 0,
    overflow: "hidden",
  },
  commitMessageBox: { flex: 1, minWidth: 40 },
  commitMessage: { fontSize: 14 },
  dateBox: { flexShrink: 0, marginLeft: 8 },
  date: { fontSize: 12, fontVariant: ["tabular-nums"] },
  badge: {
    flexDirection: "row",
    alignItems: "center",
    gap: 3,
    height: 20,
    borderRadius: 6,
    borderWidth: 1,
    paddingHorizontal: 5,
    maxWidth: 140,
    overflow: "hidden",
  },
  stashBadge: { borderStyle: "dashed" },
  badgeText: { fontSize: 11, flexShrink: 1 },
  remoteChip: {
    fontSize: 11,
    fontWeight: "500",
    fontStyle: "italic",
    borderLeftWidth: 1,
    paddingLeft: 4,
    marginLeft: 2,
  },
  badgeMenu: { flexShrink: 1 },
});
