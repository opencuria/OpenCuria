import React, { useState } from "react";
import {
  ActivityIndicator,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import * as Clipboard from "expo-clipboard";
import type {
  GitCommit,
  GitCommitDetails,
  GitCommitFile,
} from "@opencuria/chat-core/gitTypes";
import { Button } from "../../ui/controls";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import { useTheme } from "../../ui/theme";
import { WorkspaceFileIcon } from "../../components/WorkspaceFileIcon";
import { ToolDetailSheet } from "../ToolDetailSheet";
import { GitDiffSheet, type GitDiffTarget } from "./GitDiffSheet";
import { dirName, fileName, statusColor } from "./gitStyle";

/** The text unless it is missing or empty, else the fallback. */
function textOr(text: string | null | undefined, fallback: string): string {
  return typeof text === "string" && text !== "" ? text : fallback;
}

/** Subject and body, from the loaded details where they have them. */
function commitText(commit: GitCommit, details: GitCommitDetails | null) {
  return {
    subject: textOr(details?.message, commit.message),
    body: (details?.body ?? commit.body ?? "").trim(),
  };
}

function formatDate(iso: string | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
      });
}

/** The commit's details; the last ones stay while they reload. */
function useShownDetails(
  commit: GitCommit | null,
  loaded: GitCommitDetails | null,
): GitCommitDetails | null {
  const [last, setLast] = useState<GitCommitDetails | null>(null);
  if (loaded && loaded !== last) setLast(loaded);
  if (loaded) return loaded;
  return commit && last?.hash === commit.hash ? last : null;
}

/** The diff opened above the sheet; closed when another commit is shown. */
function useFileDiff(hash: string | undefined) {
  const [diff, setDiff] = useState<GitDiffTarget | null>(null);
  const [diffHash, setDiffHash] = useState(hash);
  if (hash !== diffHash) {
    setDiffHash(hash);
    setDiff(null);
  }
  return [diff, setDiff] as const;
}

function ChangeStats({
  additions,
  deletions,
}: {
  additions: number;
  deletions: number;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Text style={styles.stats}>
      <Text style={{ color: statusColor(theme, "A") }}>+{additions}</Text>{" "}
      <Text style={{ color: statusColor(theme, "D") }}>−{deletions}</Text>
    </Text>
  );
}

function CommitMeta({
  commit,
  details,
}: {
  commit: GitCommit;
  details: GitCommitDetails | null;
}): React.JSX.Element {
  const { theme } = useTheme();
  const email = commit.authorEmail ? ` <${commit.authorEmail}>` : "";
  const committer = details?.committer;
  const parents = commit.parents;
  return (
    <View style={[styles.meta, { borderColor: theme.border }]}>
      <MetaRow label="Author" value={`${commit.author}${email}`} />
      <MetaRow
        label="Date"
        value={formatDate(textOr(details?.authorDate, commit.timestamp))}
      />
      {committer && committer !== commit.author ? (
        <MetaRow label="Committer" value={committer} />
      ) : null}
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Copy commit hash"
        onPress={() => void Clipboard.setStringAsync(commit.hash)}
      >
        <MetaRow label="Commit" value={commit.hash} mono />
      </Pressable>
      {parents.length ? (
        <MetaRow
          label={parents.length > 1 ? "Parents" : "Parent"}
          value={parents.map((hash) => hash.slice(0, 8)).join(", ")}
          mono
        />
      ) : null}
    </View>
  );
}

function filesTitle(details: GitCommitDetails | null, count: number): string {
  if (!details) return "FILES CHANGED";
  return count === 1 ? "1 FILE CHANGED" : `${String(count)} FILES CHANGED`;
}

function CommitFileRow({
  file,
  onPress,
}: {
  file: GitCommitFile;
  onPress: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const renamed = file.oldPath !== file.newPath;
  const detail = renamed
    ? `${file.oldPath} → ${file.newPath}`
    : dirName(file.newPath);
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={`Show changes in ${file.newPath}`}
      onPress={onPress}
      android_ripple={{ color: theme.controlFill }}
      style={({ pressed }) => [
        styles.file,
        pressed && { backgroundColor: theme.controlFill },
      ]}
      testID="git-commit-file"
    >
      <WorkspaceFileIcon path={file.newPath} size={18} />
      <View style={styles.fileText}>
        <Text
          numberOfLines={1}
          style={[styles.fileName, { color: theme.text }]}
        >
          {fileName(file.newPath)}
        </Text>
        {detail ? (
          <Text
            numberOfLines={1}
            style={[styles.fileDir, { color: theme.subtleText }]}
          >
            {detail}
          </Text>
        ) : null}
      </View>
      <ChangeStats additions={file.additions} deletions={file.deletions} />
      <Text style={[styles.status, { color: statusColor(theme, file.status) }]}>
        {file.status}
      </Text>
    </Pressable>
  );
}

/** Changed files, or loading / the error until the first details arrive. */
function CommitFiles({
  details,
  loading,
  error,
  onRetry,
  onOpen,
}: {
  details: GitCommitDetails | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onOpen: (file: GitCommitFile) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  if (!details && loading)
    return (
      <ActivityIndicator color={theme.subtleText} style={{ marginTop: 16 }} />
    );
  if (!details && error)
    return (
      <View style={{ gap: 10 }}>
        <Text style={{ color: theme.danger }}>{error}</Text>
        <Button
          title="Try again"
          compact
          onPress={onRetry}
          style={{ alignSelf: "flex-start" }}
        />
      </View>
    );
  return (
    <>
      {(details?.fileChanges ?? []).map((file) => (
        <CommitFileRow
          key={`${file.oldPath}->${file.newPath}`}
          file={file}
          onPress={() => {
            onOpen(file);
          }}
        />
      ))}
    </>
  );
}

const sum = (files: GitCommitFile[], field: "additions" | "deletions") =>
  files.reduce((total, file) => total + file[field], 0);

/**
 * Commit summary and changed files. Tapping a file opens its diff above this
 * sheet (presented from it, as iOS presents one sheet per presenter). While
 * the details reload, e.g. after a checkout, the last ones stay visible.
 */
export function GitCommitSheet({
  commit,
  details: loadedDetails,
  loading,
  error,
  actions,
  onAction,
  onRetry,
  fileDiff,
  onClose,
}: {
  commit: GitCommit | null;
  details: GitCommitDetails | null;
  loading: boolean;
  error: string | null;
  actions: NativeMenuAction[];
  onAction: (id: string) => void;
  onRetry: () => void;
  /** Diff of one changed file of this commit. */
  fileDiff: (commit: GitCommit, file: GitCommitFile) => GitDiffTarget;
  onClose: () => void;
}): React.JSX.Element | null {
  const { theme } = useTheme();
  const [diff, setDiff] = useFileDiff(commit?.hash);
  const details = useShownDetails(commit, loadedDetails);
  if (!commit) return null;
  const { subject, body } = commitText(commit, details);
  const files = details?.fileChanges ?? [];
  return (
    <ToolDetailSheet
      visible
      onClose={onClose}
      title={commit.stash ? commit.stash.selector : commit.hash.slice(0, 8)}
      subtitle={commit.author}
      actions={actions}
      onAction={onAction}
      testID="git-commit-sheet"
    >
      <ScrollView contentContainerStyle={styles.content}>
        <Text selectable style={[styles.subject, { color: theme.text }]}>
          {subject}
        </Text>
        {body ? (
          <Text selectable style={[styles.body, { color: theme.text }]}>
            {body}
          </Text>
        ) : null}
        <CommitMeta commit={commit} details={details} />
        <View style={styles.filesHeader}>
          <Text style={[styles.section, { color: theme.mutedText }]}>
            {filesTitle(details, files.length)}
          </Text>
          {files.length ? (
            <ChangeStats
              additions={sum(files, "additions")}
              deletions={sum(files, "deletions")}
            />
          ) : null}
        </View>
        <CommitFiles
          details={details}
          loading={loading}
          error={error}
          onRetry={onRetry}
          onOpen={(file) => {
            setDiff(fileDiff(commit, file));
          }}
        />
      </ScrollView>
      <GitDiffSheet
        target={diff}
        onClose={() => {
          setDiff(null);
        }}
      />
    </ToolDetailSheet>
  );
}

function MetaRow({
  label,
  value,
  mono,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  const { theme } = useTheme();
  return (
    <View style={styles.metaRow}>
      <Text style={[styles.metaLabel, { color: theme.mutedText }]}>
        {label}
      </Text>
      <Text
        selectable
        numberOfLines={2}
        style={[styles.metaValue, { color: theme.text }, mono && styles.mono]}
      >
        {value}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  content: { padding: 20, gap: 12, paddingBottom: 48 },
  subject: { fontSize: 18, fontWeight: "600", lineHeight: 24 },
  body: { fontSize: 15, lineHeight: 21 },
  meta: {
    borderTopWidth: StyleSheet.hairlineWidth,
    borderBottomWidth: StyleSheet.hairlineWidth,
    paddingVertical: 8,
    gap: 6,
  },
  metaRow: { flexDirection: "row", gap: 12 },
  metaLabel: { width: 84, fontSize: 13 },
  metaValue: { flex: 1, fontSize: 13 },
  mono: {
    fontFamily: Platform.OS === "ios" ? "Menlo" : "monospace",
    fontSize: 12,
  },
  filesHeader: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginTop: 4,
  },
  section: { fontSize: 12, fontWeight: "600", letterSpacing: 0.4 },
  stats: { fontSize: 12, fontVariant: ["tabular-nums"] },
  file: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    minHeight: 48,
    paddingHorizontal: 4,
    borderRadius: 10,
  },
  fileText: { flex: 1, minWidth: 0 },
  fileName: { fontSize: 15 },
  fileDir: { fontSize: 12 },
  status: { width: 14, textAlign: "center", fontSize: 12, fontWeight: "700" },
});
