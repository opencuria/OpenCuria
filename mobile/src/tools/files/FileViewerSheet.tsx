import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ActivityIndicator,
  Alert,
  ScrollView,
  StyleSheet,
  Text,
  View,
  type LayoutChangeEvent,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
} from "react-native";
import { useVideoPlayer, VideoView } from "expo-video";
import * as Clipboard from "expo-clipboard";
import * as Sharing from "expo-sharing";
import { previewLines, type Size } from "@opencuria/chat-core/visualRecording";
import type {
  VisualSurface,
  VisualSurfaceSpec,
} from "@opencuria/chat-core/visualRecorder";
import { ChatMarkdown } from "../../components/ChatMarkdown";
import type { ChatMediaResolver } from "../../components/useWorkspaceMedia";
import { errorMessage } from "@opencuria/client/failures";
import { Button } from "../../ui/controls";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import { useTheme } from "../../ui/theme";
import { useRecordingSurface } from "../../voice/useRecordingSurface";
import { ToolDetailSheet } from "../ToolDetailSheet";
import { delimiterFor, isImagePath, parseDelimited } from "./fileContent";
import {
  LOADING,
  defaultMode,
  immediateContent,
  loadContent,
  previewable,
  textView,
  type Content,
  type ContentSource,
  type Mode,
  type ViewerMedia,
} from "./fileViewerContent";
import { ImagePreview, SvgPreview } from "./ImagePreview";
import { hasNativePdfView, PdfPreview } from "./PdfPreview";
import { SourceView } from "./SourceView";

/** Source wrap preference for this app session. */
let wrapSource = false;

/**
 * Lines a rendered preview shows, estimated while it scrolls, for a
 * recording's `surface`.
 */
function usePreviewView(surface: VisualSurface | null, lineCount: number) {
  const metrics = useRef({ offset: 0, viewport: 0, content: 0 });
  const report = useCallback(() => {
    surface?.view(previewLines(metrics.current, lineCount));
  }, [lineCount, surface]);
  useEffect(() => {
    if (surface) report();
  }, [report, surface]);
  return {
    onScroll: (event: NativeSyntheticEvent<NativeScrollEvent>) => {
      metrics.current.offset = event.nativeEvent.contentOffset.y;
      report();
    },
    onLayout: (event: LayoutChangeEvent) => {
      metrics.current.viewport = event.nativeEvent.layout.height;
      report();
    },
    onContentSizeChange: (_width: number, height: number) => {
      metrics.current.content = height;
      report();
    },
    scrollEventThrottle: 100,
  };
}

/** One load of a file: another file, source or attempt is another request. */
interface Request extends ContentSource {
  path: string | null;
  attempt: number;
}

/**
 * The file's content, loaded per request; a newer request (or closing)
 * releases what an older one pinned. `fail` shows an error found later
 * (e.g. by the PDF view).
 */
function useFileContent(request: Request) {
  const { path, media } = request;
  const immediate = path
    ? immediateContent(path, media, hasNativePdfView())
    : null;
  const [loaded, setLoaded] = useState<{
    request: Request;
    content: Content;
  } | null>(null);
  const load = immediate === null ? path : null;
  useEffect(() => {
    if (!load) return;
    let live = true;
    let release: (() => void) | undefined;
    void loadContent(load, request).then((result) => {
      if (!live) {
        result.release?.();
        return;
      }
      release = result.release;
      setLoaded({ request, content: result.content });
    });
    return () => {
      live = false;
      release?.();
    };
  }, [load, request]);
  const content =
    immediate ?? (loaded?.request === request ? loaded.content : LOADING);
  const fail = (message: string) => {
    setLoaded({
      request,
      content: { phase: "error", message, shareable: true },
    });
  };
  return { content, fail };
}

/** The view mode, back to the file's default with every new request. */
function useMode(request: Request) {
  const [chosen, setChosen] = useState<{ request: Request; mode: Mode } | null>(
    null,
  );
  const mode =
    chosen?.request === request ? chosen.mode : defaultMode(request.path ?? "");
  const setMode = (next: Mode) => {
    setChosen({ request, mode: next });
  };
  return [mode, setMode] as const;
}

/** The image's own pixel size, once loaded (per file). */
function useImageSize(path: string | null) {
  const [size, setSize] = useState<{ path: string | null; size: Size } | null>(
    null,
  );
  const setImageSize = useCallback(
    (next: Size) => {
      setSize({ path, size: next });
    },
    [path],
  );
  return [size?.path === path ? size.size : null, setImageSize] as const;
}

/** What a running recording sees of this file. */
function recordingSpec(
  path: string | null,
  view: { lines: string[] | null; shows: string | null },
  image: { content: Content; size: Size | null },
): VisualSurfaceSpec | null {
  if (!path) return null;
  const { lines, shows } = view;
  if (lines && shows)
    return shows === "source"
      ? { kind: "file", path, lines }
      : { kind: "file", path, lines, approximate: true };
  if (image.content.phase === "image" && image.size)
    return { kind: "image", path, ...image.size };
  return null;
}

/** Shares the file (a PDF on screen is already downloaded). */
async function shareFile(
  media: ViewerMedia | null,
  { path, name, content }: { path: string; name: string; content: Content },
): Promise<void> {
  if (!media) return;
  try {
    const opened =
      content.phase === "pdf"
        ? { uri: content.uri, mimeType: "application/pdf" }
        : await media.openFile(path);
    if (await Sharing.isAvailableAsync())
      await Sharing.shareAsync(opened.uri, {
        mimeType: opened.mimeType,
        dialogTitle: name,
      });
  } catch (error) {
    Alert.alert("Can't share file", errorMessage(error, "Please try again."));
  }
}

/** What the viewer's menu needs to know. */
interface ActionState {
  path: string;
  mode: Mode;
  wrap: boolean;
  text: string | null;
  truncated: boolean;
  canMention: boolean;
  canShare: boolean;
}

function modeActions({ path, mode }: ActionState): NativeMenuAction[] {
  if (!previewable(path) || isImagePath(path)) return [];
  const table = delimiterFor(path) !== null;
  return [
    {
      id: "preview",
      title: table ? "Table" : "Preview",
      symbol: table ? "tablecells" : "eye",
      selected: mode === "preview",
    },
    {
      id: "source",
      title: "Source",
      symbol: "doc.text",
      selected: mode === "source",
    },
  ];
}

/** Preview/Source, word wrap, mention, copy and share. */
function fileActions(state: ActionState): NativeMenuAction[] {
  const actions = modeActions(state);
  if (state.mode === "source" && state.text !== null)
    actions.push({
      id: "wrap",
      title: "Word wrap",
      symbol: "text.alignleft",
      selected: state.wrap,
    });
  if (state.canMention)
    actions.push({ id: "mention", title: "Mention in chat", symbol: "at" });
  actions.push({ id: "copy-path", title: "Copy path", symbol: "doc.on.doc" });
  if (state.text !== null)
    actions.push({
      id: "copy-contents",
      title: state.truncated ? "Copy preview" : "Copy contents",
      symbol: "doc.on.clipboard",
    });
  if (state.canShare)
    actions.push({
      id: "share",
      title: "Share",
      symbol: "square.and.arrow.up",
    });
  return actions;
}

/** The file a viewer shows and what it can do with it. */
interface FileView {
  path: string;
  name: string;
  content: Content;
  mode: Mode;
  wrap: boolean;
  lines: string[] | null;
  surface: VisualSurface | null;
  shows: string | null;
  preview: ReturnType<typeof usePreviewView>;
  resolveMedia: ChatMediaResolver | undefined;
  bottomInset: number;
  share: (() => void) | null;
  retry: () => void;
  fail: (message: string) => void;
  onImageSize: (size: Size) => void;
}

function FileError({
  view,
  content,
}: {
  view: FileView;
  content: Extract<Content, { phase: "error" }>;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { share } = view;
  return (
    <View style={styles.center}>
      <Text style={[styles.title, { color: theme.text }]}>
        File unavailable
      </Text>
      <Text style={[styles.detail, { color: theme.mutedText }]}>
        {content.message}
      </Text>
      {content.shareable && share ? (
        <Button
          title="Share"
          symbol="square.and.arrow.up"
          compact
          onPress={share}
          style={styles.centered}
        />
      ) : (
        <Button
          title="Try again"
          compact
          onPress={view.retry}
          style={styles.centered}
        />
      )}
    </View>
  );
}

function PartialNotice(): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <View
      style={[
        styles.notice,
        { backgroundColor: theme.surfaceMuted, borderColor: theme.border },
      ]}
    >
      <Text style={[styles.noticeTitle, { color: theme.text }]}>
        Partial file
      </Text>
      <Text style={[styles.noticeText, { color: theme.mutedText }]}>
        Preview limited to the first 1 MB.
      </Text>
    </View>
  );
}

/** A text file as Markdown, a table, an SVG or highlighted source. */
function TextBody({
  view,
  file,
}: {
  view: FileView;
  file: Extract<Content, { phase: "text" }>["file"];
}): React.JSX.Element {
  const { path, bottomInset } = view;
  const notice = file.truncated ? <PartialNotice /> : null;
  const shown = textView(path, view.mode);
  const delimiter = delimiterFor(path);
  if (shown === "markdown")
    return (
      <ScrollView
        {...view.preview}
        contentContainerStyle={[
          styles.markdown,
          { paddingBottom: bottomInset + 32 },
        ]}
      >
        {notice}
        <ChatMarkdown markdown={file.text} resolveMedia={view.resolveMedia} />
      </ScrollView>
    );
  if (shown === "table" && delimiter)
    return (
      <>
        {notice}
        <DelimitedTable
          rows={parseDelimited(file.text, delimiter)}
          bottomInset={bottomInset}
          scroll={view.preview}
        />
      </>
    );
  if (shown === "svg")
    return (
      <View style={styles.center}>
        <SvgPreview xml={file.text} />
      </View>
    );
  return (
    <View style={styles.fill}>
      {notice}
      <SourceView
        path={path}
        contents={file.text}
        lines={view.lines ?? undefined}
        wrap={view.wrap}
        bottomInset={bottomInset}
        surface={view.shows === "source" ? view.surface : null}
      />
    </View>
  );
}

/** The viewer's content for each phase. */
function FileBody({ view }: { view: FileView }): React.JSX.Element {
  const { theme } = useTheme();
  const { content } = view;
  switch (content.phase) {
    case "loading":
      return (
        <View style={styles.center}>
          <ActivityIndicator color={theme.subtleText} />
        </View>
      );
    case "error":
      return <FileError view={view} content={content} />;
    case "video":
      return <VideoPreview uri={content.uri} />;
    case "pdf":
      return (
        <PdfPreview
          uri={content.uri}
          name={view.name}
          bottomInset={view.bottomInset}
          onError={view.fail}
        />
      );
    case "image":
      return (
        <ImagePreview
          uri={content.uri}
          name={view.name}
          surface={view.surface}
          onSize={view.onImageSize}
        />
      );
    case "text":
      return <TextBody view={view} file={content.file} />;
  }
}

/** Pictures in a Markdown file load like those in the chat. */
function useMarkdownMedia(media: ViewerMedia | null) {
  return useMemo<ChatMediaResolver | undefined>(
    () =>
      media
        ? Object.assign((target: string) => media.resolvePinned(target), {
            describe: (target: string) => media.describe(target),
          })
        : undefined,
    [media],
  );
}

export interface FileViewerSheetProps extends ContentSource {
  /** Workspace path of the file shown. */
  file: string | null;
  bottomInset: number;
  onInsertIntoChat?: ((text: string) => void) | undefined;
  onClose: () => void;
}

/** The file, its view state and the recording's view of it. */
function useFileView(props: FileViewerSheetProps) {
  const { client, workspaceId, media, file: path } = props;
  const [attempt, setAttempt] = useState(0);
  const request = useMemo(
    () => ({ client, workspaceId, media, path, attempt }),
    [client, workspaceId, media, path, attempt],
  );
  const { content, fail } = useFileContent(request);
  const [mode, setMode] = useMode(request);
  const [wrap, setWrap] = useState(wrapSource);
  const [imageSize, onImageSize] = useImageSize(path);
  const text = content.phase === "text" ? content.file.text : null;
  const lines = useMemo(
    () => (text === null ? null : text.split(/\r?\n/)),
    [text],
  );
  const shown = path && lines ? textView(path, mode) : null;
  const shows = shown === "svg" ? null : shown;
  const surface = useRecordingSurface(
    recordingSpec(path, { lines, shows }, { content, size: imageSize }),
  );
  const preview = usePreviewView(
    shows === "markdown" || shows === "table" ? surface : null,
    lines?.length ?? 0,
  );
  return {
    ...{ path, content, fail, mode, setMode, wrap, setWrap, text, lines },
    ...{ shows, surface, preview, onImageSize },
    retry: () => {
      setAttempt((value) => value + 1);
    },
  };
}

/**
 * File viewer like t3code's file screen: highlighted source, Markdown, table
 * and media previews, Preview/Source, word wrap, copy and share actions.
 * While a recording runs, what it shows joins it: lines of source (with the
 * line under a finger), estimated lines of a rendered preview, an image's
 * pixels.
 */
export function FileViewerSheet(
  props: FileViewerSheetProps,
): React.JSX.Element | null {
  const { media, onInsertIntoChat } = props;
  const state = useFileView(props);
  const resolveMedia = useMarkdownMedia(media);
  const { path, content, text } = state;
  if (!path) return null;
  const name = path.split("/").pop() ?? path;
  const folder = path.slice(0, path.length - name.length - 1) || "/";
  const share = media
    ? () => void shareFile(media, { path, name, content })
    : null;
  const run: Record<string, () => void> = {
    preview: () => {
      state.setMode("preview");
    },
    source: () => {
      state.setMode("source");
    },
    wrap: () => {
      wrapSource = !state.wrap;
      state.setWrap(!state.wrap);
    },
    mention: () => {
      onInsertIntoChat?.(`@file:${path} `);
    },
    "copy-path": () => void Clipboard.setStringAsync(path),
    "copy-contents": () => {
      if (text !== null) void Clipboard.setStringAsync(text);
    },
    share: () => {
      share?.();
    },
  };
  const view: FileView = {
    ...state,
    ...{ path, name, resolveMedia, share },
    bottomInset: props.bottomInset,
  };
  return (
    <ToolDetailSheet
      visible
      onClose={props.onClose}
      title={name}
      subtitle={folder.replace(/^\/workspace\/?/, "") || "workspace"}
      actions={fileActions({
        ...{ path, mode: state.mode, wrap: state.wrap, text },
        truncated: content.phase === "text" && content.file.truncated,
        canMention: Boolean(onInsertIntoChat),
        canShare: media !== null,
      })}
      onAction={(id) => {
        run[id]?.();
      }}
      testID="file-viewer"
    >
      <FileBody view={view} />
    </ToolDetailSheet>
  );
}

function VideoPreview({ uri }: { uri: string }): React.JSX.Element {
  const player = useVideoPlayer(uri, (instance) => {
    instance.play();
  });
  return (
    <VideoView
      player={player}
      nativeControls
      contentFit="contain"
      style={{ flex: 1 }}
      testID="file-video"
    />
  );
}

const MAX_TABLE_COLUMNS = 40;

function DelimitedTable({
  rows,
  bottomInset,
  scroll,
}: {
  rows: string[][];
  bottomInset: number;
  /** Vertical scroll handlers, e.g. a recording's view of the rows. */
  scroll?: Partial<React.ComponentProps<typeof ScrollView>>;
}): React.JSX.Element {
  const { theme } = useTheme();
  const columns = Math.min(
    MAX_TABLE_COLUMNS,
    rows.reduce((max, row) => Math.max(max, row.length), 0),
  );
  return (
    <ScrollView horizontal bounces={false}>
      <ScrollView
        {...scroll}
        contentContainerStyle={{ paddingBottom: bottomInset + 24 }}
      >
        {rows.map((row, rowIndex) => (
          <View
            key={rowIndex}
            style={[
              styles.tableRow,
              {
                borderColor: theme.border,
                backgroundColor:
                  rowIndex === 0 ? theme.surfaceMuted : undefined,
              },
            ]}
          >
            {Array.from({ length: columns }, (_, column) => (
              <Text
                key={column}
                numberOfLines={2}
                style={[
                  styles.cell,
                  { color: theme.text, borderColor: theme.border },
                  rowIndex === 0 && styles.headerCell,
                ]}
              >
                {row[column] ?? ""}
              </Text>
            ))}
          </View>
        ))}
      </ScrollView>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1 },
  centered: { alignSelf: "center" },
  center: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: 10,
    padding: 32,
  },
  title: { fontSize: 17, fontWeight: "600" },
  detail: { fontSize: 14, textAlign: "center" },
  markdown: { padding: 20 },
  notice: {
    margin: 12,
    padding: 12,
    borderRadius: 12,
    borderWidth: StyleSheet.hairlineWidth,
    gap: 2,
  },
  noticeTitle: { fontSize: 14, fontWeight: "600" },
  noticeText: { fontSize: 13 },
  tableRow: {
    flexDirection: "row",
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  cell: {
    width: 140,
    paddingHorizontal: 10,
    paddingVertical: 8,
    fontSize: 13,
    borderRightWidth: StyleSheet.hairlineWidth,
  },
  headerCell: { fontWeight: "600" },
});
