import React, { useEffect, useMemo, useState } from "react";
import {
  ActivityIndicator,
  FlatList,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";
import * as Clipboard from "expo-clipboard";
import type { PinnedWorkspaceMedia } from "../../platform/media";
import { errorMessage } from "@opencuria/client/failures";
import { Button } from "../../ui/controls";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import { useTheme, type OpenCuriaTheme } from "../../ui/theme";
import { isImagePath, isSvgPath } from "../files/fileContent";
import { resolveHighlightLanguage } from "../files/highlightLanguage";
import { ImagePreview, SvgPreview } from "../files/ImagePreview";
import { highlightedTokens } from "../files/HighlightedTokens";
import { tokenizeCode, type HighlightedToken } from "../files/highlights";
import { ToolDetailSheet } from "../ToolDetailSheet";
import { diffColors, dirName, fileName } from "./gitStyle";
import {
  buildLineDiff,
  exceedsDiffLimit,
  type DiffRow,
  type LineDiff,
} from "./lineDiff";

const MONO = Platform.OS === "ios" ? "Menlo" : "monospace";
const ROW_HEIGHT = 20;
/** Word wrap preference for this app session. */
let wrapLines = false;

export interface GitDiffTarget {
  path: string;
  /** Second header line, e.g. "Staged" or a short commit hash. */
  label: string;
  load: () => Promise<{ original: string; modified: string }>;
  /** The new side of a raster image, cached on the device; null when deleted. */
  loadImage: () => Promise<PinnedWorkspaceMedia | null>;
  /** Extra actions (stage, discard …) above the shared ones. */
  actions?: NativeMenuAction[];
  onAction?: (id: string) => void;
}

type State =
  | { phase: "loading" }
  | { phase: "error"; message: string }
  | { phase: "large"; modified: string }
  | { phase: "image"; uri: string | null }
  | { phase: "ready"; diff: LineDiff; original: string; modified: string };

const failure = (error: unknown): State => ({
  phase: "error",
  message: errorMessage(error, "Failed to load diff"),
});

/** Loads the new side of an image; returns what releases it again. */
function loadImageDiff(
  target: GitDiffTarget,
  settle: (state: State) => void,
  isLive: () => boolean,
): () => void {
  let release: (() => void) | undefined;
  target
    .loadImage()
    .then((pinned) => {
      if (!isLive()) {
        pinned?.release();
        return;
      }
      release = pinned
        ? () => {
            pinned.release();
          }
        : undefined;
      settle({ phase: "image", uri: pinned?.uri ?? null });
    })
    .catch((error: unknown) => {
      settle(failure(error));
    });
  return () => release?.();
}

function loadTextDiff(
  target: GitDiffTarget,
  settle: (state: State) => void,
  isLive: () => boolean,
): void {
  target
    .load()
    .then(({ original, modified }) => {
      if (!isLive()) return;
      settle(
        exceedsDiffLimit(original, modified)
          ? { phase: "large", modified }
          : {
              phase: "ready",
              diff: buildLineDiff(original, modified),
              original,
              modified,
            },
      );
    })
    .catch((error: unknown) => {
      settle(failure(error));
    });
}

/** The diff of the target, loaded again on every attempt. */
function useDiffContent(target: GitDiffTarget | null, attempt: number): State {
  const [result, setResult] = useState<{
    target: GitDiffTarget;
    attempt: number;
    state: State;
  } | null>(null);
  useEffect(() => {
    if (!target) return;
    let live = true;
    const isLive = () => live;
    const settle = (state: State) => {
      if (live) setResult({ target, attempt, state });
    };
    let release: (() => void) | undefined;
    if (isImagePath(target.path))
      release = loadImageDiff(target, settle, isLive);
    else loadTextDiff(target, settle, isLive);
    return () => {
      live = false;
      release?.();
    };
  }, [target, attempt]);
  const current = result?.target === target && result.attempt === attempt;
  return current ? result.state : { phase: "loading" };
}

/** SVG preview or source; every new target or attempt starts on the preview. */
function usePreview(target: GitDiffTarget | null, attempt: number) {
  const [preview, setPreview] = useState(true);
  const [shown, setShown] = useState({ target, attempt });
  if (shown.target !== target || shown.attempt !== attempt) {
    setShown({ target, attempt });
    setPreview(true);
  }
  return [preview, setPreview] as const;
}

/** The new SVG markup to preview ("" when deleted), or null to show text. */
function svgPreviewXml(
  target: GitDiffTarget,
  preview: boolean,
  state: State,
): string | null {
  if (!isSvgPath(target.path) || !preview) return null;
  // An SVG preview needs only the new markup, so it works above the diff limit.
  return state.phase === "ready" || state.phase === "large"
    ? state.modified
    : null;
}

function diffActions(input: {
  target: GitDiffTarget;
  preview: boolean;
  wrap: boolean;
  showsText: boolean;
}): NativeMenuAction[] {
  const { target, preview, wrap } = input;
  const svg: NativeMenuAction[] = isSvgPath(target.path)
    ? [
        { id: "preview", title: "Preview", symbol: "eye", selected: preview },
        {
          id: "source",
          title: "Source",
          symbol: "doc.text",
          selected: !preview,
        },
      ]
    : [];
  const text: NativeMenuAction[] = input.showsText
    ? [
        {
          id: "wrap",
          title: "Word wrap",
          symbol: "text.word.spacing",
          selected: wrap,
        },
      ]
    : [];
  return [
    ...svg,
    ...(target.actions ?? []),
    ...text,
    { id: "copy-path", title: "Copy path", symbol: "doc.on.doc" },
  ];
}

function diffSubtitle(target: GitDiffTarget, state: State): string {
  const folder = dirName(target.path);
  const counts =
    state.phase === "ready" && !state.diff.identical
      ? ` · +${String(state.diff.additions)} −${String(state.diff.deletions)}`
      : "";
  return `${target.label}${folder ? ` · ${folder}` : ""}${counts}`;
}

function CenteredMessage({ text }: { text: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.center}>
      <Text style={[styles.message, { color: theme.mutedText }]}>{text}</Text>
    </View>
  );
}

function DiffError({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={styles.center}>
      <Text style={[styles.message, { color: theme.mutedText }]}>
        {message}
      </Text>
      <Button
        title="Try again"
        compact
        onPress={onRetry}
        style={{ alignSelf: "center" }}
      />
    </View>
  );
}

const DELETED_IMAGE = "This image was deleted.";

/** What the sheet shows for the loaded state. */
function DiffBody({
  state,
  path,
  svgXml,
  wrap,
  onRetry,
}: {
  state: State;
  path: string;
  svgXml: string | null;
  wrap: boolean;
  onRetry: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  if (state.phase === "loading")
    return (
      <View style={styles.center}>
        <ActivityIndicator color={theme.subtleText} />
      </View>
    );
  if (state.phase === "error")
    return <DiffError message={state.message} onRetry={onRetry} />;
  if (svgXml !== null)
    return svgXml ? (
      <View style={styles.center}>
        <SvgPreview xml={svgXml} />
      </View>
    ) : (
      <CenteredMessage text={DELETED_IMAGE} />
    );
  if (state.phase === "large")
    return (
      <CenteredMessage text="This file is too large to compare on a phone." />
    );
  if (state.phase === "image")
    return state.uri ? (
      <ImagePreview uri={state.uri} name={fileName(path)} />
    ) : (
      <CenteredMessage text={DELETED_IMAGE} />
    );
  if (state.diff.identical)
    return (
      <CenteredMessage
        text={state.diff.empty ? "Empty file" : "No textual changes"}
      />
    );
  return (
    <DiffView
      path={path}
      rows={state.diff.rows}
      original={state.original}
      modified={state.modified}
      wrap={wrap}
    />
  );
}

/**
 * Unified diff of one file side in a native sheet (no WebView, no Monaco).
 * Images show their new version; SVGs also offer the textual diff as Source.
 */
export function GitDiffSheet({
  target,
  onClose,
}: {
  target: GitDiffTarget | null;
  onClose: () => void;
}): React.JSX.Element | null {
  const [wrap, setWrap] = useState(wrapLines);
  const [attempt, setAttempt] = useState(0);
  const state = useDiffContent(target, attempt);
  const [preview, setPreview] = usePreview(target, attempt);
  if (!target) return null;
  const svgXml = svgPreviewXml(target, preview, state);
  const handlers: Partial<Record<string, () => void>> = {
    preview: () => {
      setPreview(true);
    },
    source: () => {
      setPreview(false);
    },
    wrap: () => {
      wrapLines = !wrap;
      setWrap(!wrap);
    },
    "copy-path": () => void Clipboard.setStringAsync(target.path),
  };
  return (
    <ToolDetailSheet
      visible
      onClose={onClose}
      title={fileName(target.path)}
      subtitle={diffSubtitle(target, state)}
      actions={diffActions({
        target,
        preview,
        wrap,
        showsText: state.phase === "ready" && svgXml === null,
      })}
      onAction={(id) => {
        const handle = handlers[id];
        if (handle) handle();
        else target.onAction?.(id);
      }}
      testID="git-diff-sheet"
    >
      <DiffBody
        state={state}
        path={target.path}
        svgXml={svgXml}
        wrap={wrap}
        onRetry={() => {
          setAttempt((value) => value + 1);
        }}
      />
    </ToolDetailSheet>
  );
}

const tabsAsSpaces = (text: string) => text.replace(/\t/g, "  ");

/** Background, marker and marker color of a line by its kind. */
function lineLook(kind: DiffRow["kind"], theme: OpenCuriaTheme) {
  const colors = diffColors(theme);
  if (kind === "add")
    return {
      background: colors.addBackground,
      marker: "+",
      markerColor: colors.addMarker,
    };
  if (kind === "del")
    return {
      background: colors.delBackground,
      marker: "−",
      markerColor: colors.delMarker,
    };
  return { background: undefined, marker: " ", markerColor: theme.subtleText };
}

function GapRow({ hidden }: { hidden: number }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View style={[styles.gap, { backgroundColor: theme.surfaceMuted }]}>
      <Text style={[styles.gapText, { color: theme.subtleText }]}>
        {hidden === 1
          ? "1 unchanged line"
          : `${String(hidden)} unchanged lines`}
      </Text>
    </View>
  );
}

function DiffLine({
  row,
  tokens,
  gutter,
  wrap,
}: {
  row: DiffRow;
  tokens: readonly HighlightedToken[] | undefined;
  gutter: number;
  wrap: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  const look = lineLook(row.kind, theme);
  const number = [styles.number, { width: gutter, color: theme.subtleText }];
  return (
    <View style={[styles.row, { backgroundColor: look.background }]}>
      <Text style={number}>{row.oldNo ?? ""}</Text>
      <Text style={number}>{row.newNo ?? ""}</Text>
      <Text style={[styles.marker, { color: look.markerColor }]}>
        {look.marker}
      </Text>
      <Text
        selectable
        numberOfLines={wrap ? undefined : 1}
        style={[styles.code, { color: theme.text }, wrap ? styles.wrap : null]}
      >
        {highlightedTokens(tokens, theme.text, tabsAsSpaces) ??
          (tabsAsSpaces(row.text) || " ")}
      </Text>
    </View>
  );
}

function DiffView({
  path,
  rows,
  original,
  modified,
  wrap,
}: {
  path: string;
  rows: DiffRow[];
  original: string;
  modified: string;
  wrap: boolean;
}): React.JSX.Element {
  const { theme } = useTheme();
  // Both sides are highlighted once; deleted lines take the old side's tokens.
  const sides = useMemo(() => {
    const language = resolveHighlightLanguage(path);
    return {
      old: tokenizeCode(original, language),
      new: tokenizeCode(modified, language),
    };
  }, [modified, original, path]);
  const tokensFor = (row: DiffRow): readonly HighlightedToken[] | undefined =>
    row.kind === "del"
      ? sides.old.highlightLine((row.oldNo ?? 0) - 1, theme.scheme)
      : sides.new.highlightLine((row.newNo ?? 0) - 1, theme.scheme);
  const gutter = useMemo(() => {
    let max = 1;
    for (const row of rows) max = Math.max(max, row.oldNo ?? 0, row.newNo ?? 0);
    return String(max).length * 7.5 + 10;
  }, [rows]);
  const list = (
    <FlatList
      data={rows}
      keyExtractor={(row) => row.key}
      renderItem={({ item }) =>
        item.kind === "gap" ? (
          <GapRow hidden={item.hidden ?? 0} />
        ) : (
          <DiffLine
            row={item}
            tokens={tokensFor(item)}
            gutter={gutter}
            wrap={wrap}
          />
        )
      }
      initialNumToRender={60}
      maxToRenderPerBatch={60}
      windowSize={12}
      contentContainerStyle={styles.listContent}
      testID="git-diff-rows"
    />
  );
  if (wrap) return list;
  return (
    <ScrollView
      horizontal
      bounces={false}
      contentContainerStyle={{ minWidth: "100%" }}
    >
      <View style={{ minWidth: 1200 }}>{list}</View>
    </ScrollView>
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
  message: { fontSize: 15, textAlign: "center" },
  listContent: { paddingVertical: 8, paddingBottom: 48 },
  row: {
    flexDirection: "row",
    minHeight: ROW_HEIGHT,
    alignItems: "flex-start",
  },
  number: {
    fontFamily: MONO,
    fontSize: 11,
    lineHeight: ROW_HEIGHT,
    textAlign: "right",
    paddingRight: 4,
  },
  marker: {
    fontFamily: MONO,
    fontSize: 12,
    lineHeight: ROW_HEIGHT,
    width: 16,
    textAlign: "center",
  },
  code: {
    fontFamily: MONO,
    fontSize: 12,
    lineHeight: ROW_HEIGHT,
    paddingRight: 16,
  },
  wrap: { flex: 1 },
  gap: { paddingVertical: 6, paddingHorizontal: 16 },
  gapText: { fontSize: 12, fontStyle: "italic" },
});
