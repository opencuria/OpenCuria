import React, {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ActivityIndicator,
  Linking,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { Image } from "expo-image";
import { VideoView, useVideoPlayer } from "expo-video";
import { EnrichedMarkdownText } from "react-native-enriched-markdown";

import { resolveWorkspaceLinkPath } from "@opencuria/chat-core/workspaceFileRefs";
import remend from "remend";
import { NativeAction } from "../ui/controls";
import { useTheme } from "../ui/theme";
import { useLatest } from "../ui/useLatest";
import { galleryFor, type MediaGallery } from "./chatGallery";
import {
  chatMarkdownStyle,
  type ChatMarkdownVariant,
} from "./chatMarkdownStyle";
import {
  isSafeExternalUrl,
  splitMarkdownMedia,
  type MarkdownMedia,
  type MarkdownPiece,
} from "./markdownMedia";
import { MediaPlaceholder } from "./MediaPlaceholder";
import { MediaGalleryContext, MediaViewer } from "./MediaViewer";
import {
  placeholderState,
  useWorkspaceMedia,
  type ChatMediaResolver,
  type WorkspaceMediaState,
} from "./useWorkspaceMedia";

export interface ChatMarkdownProps {
  markdown: string;
  streaming?: boolean;
  /** `quiet` is smaller, muted text for expanded tool and reasoning details. */
  variant?: ChatMarkdownVariant;
  resolveMedia?: ChatMediaResolver | undefined;
  /** Changes with the host media-cache scope (workspace/account/server). */
  mediaScopeKey?: string | number | undefined;
  /** Parent list viewability gate; offscreen rows do not fetch workspace media. */
  mediaVisible?: boolean;
  onOpenFile?: ((workspacePath: string) => void) | undefined;
  /** Native text selection; off where holding the text opens a menu. */
  selectable?: boolean | undefined;
  testID?: string;
}

/**
 * The text to draw: while streaming, the latest text at most every 50 ms;
 * otherwise the text itself.
 */
function useThrottledText(markdown: string, streaming: boolean): string {
  const latest = useLatest(markdown);
  const [streamText, setStreamText] = useState(markdown);
  if (!streaming && streamText !== markdown) setStreamText(markdown);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (!streaming || timer.current) return;
    timer.current = setTimeout(() => {
      timer.current = null;
      setStreamText(latest());
    }, 50);
  }, [markdown, streaming, latest]);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  return streaming ? streamText : markdown;
}

/**
 * Pictures open in the transcript's gallery of the whole chat; elsewhere
 * (e.g. a Markdown file) the pictures of this text page through on their
 * own. A new media scope closes that gallery.
 */
function useImageGallery(pieces: MarkdownPiece[], scope: string) {
  const images = useMemo(
    () =>
      pieces.flatMap((piece) =>
        piece.kind === "media" && piece.media.kind === "image"
          ? [piece.media]
          : [],
      ),
    [pieces],
  );
  const openChatGallery = useContext(MediaGalleryContext);
  const [gallery, setGallery] = useState<{
    scope: string;
    gallery: MediaGallery;
  } | null>(null);
  const openImage = useCallback(
    (image: MarkdownMedia) => {
      if (openChatGallery) openChatGallery(image, images);
      else setGallery({ scope, gallery: galleryFor(image, [], images) });
    },
    [images, openChatGallery, scope],
  );
  const current = gallery?.scope === scope ? gallery.gallery : null;
  const close = useCallback(() => {
    setGallery(null);
  }, []);
  return { gallery: current, openImage, close };
}

/** Opens workspace links as files and safe web links in the browser. */
function linkHandler(onOpenFile: ((path: string) => void) | undefined) {
  return ({ url }: { url: string }) => {
    const path = resolveWorkspaceLinkPath(url);
    if (path) {
      onOpenFile?.(path);
      return;
    }
    if (!isSafeExternalUrl(url)) return;
    void Linking.openURL(url).catch(() => undefined);
  };
}

/** Render GFM natively; workspace media is loaded only for visible chat rows. */
export function ChatMarkdown({
  markdown,
  streaming = false,
  variant = "body",
  resolveMedia,
  mediaScopeKey = "",
  mediaVisible = true,
  onOpenFile,
  selectable = true,
  testID,
}: ChatMarkdownProps): React.JSX.Element {
  const { theme } = useTheme();
  const text = useThrottledText(markdown, streaming);
  // remend drops a still-incomplete image, so partial paths are never read.
  const source = useMemo(
    () => (streaming ? remend(text) : text),
    [text, streaming],
  );
  const pieces = useMemo(() => splitMarkdownMedia(source), [source]);
  const paths = useMemo(
    () =>
      pieces.flatMap((piece) =>
        piece.kind === "media" && piece.media.path ? [piece.media.path] : [],
      ),
    [pieces],
  );
  const scope = String(mediaScopeKey);
  const workspaceMedia = useWorkspaceMedia({
    paths,
    resolve: resolveMedia,
    scope,
    active: mediaVisible,
  });
  const { gallery, openImage, close } = useImageGallery(pieces, scope);
  const markdownStyle = useMemo(
    () => chatMarkdownStyle(theme, variant),
    [theme, variant],
  );
  const onLinkPress = linkHandler(onOpenFile);

  return (
    <View testID={testID} style={styles.root}>
      {pieces.map((piece, index) =>
        piece.kind === "markdown" ? (
          <EnrichedMarkdownText
            key={`markdown-${String(index)}`}
            flavor="github"
            markdown={piece.text}
            markdownStyle={markdownStyle}
            onLinkPress={onLinkPress}
            enableTaskListItemToggle={false}
            selectable={selectable}
          />
        ) : (
          <InlineMedia
            key={`media-${String(index)}`}
            media={piece.media}
            workspace={workspaceMedia}
            resolvable={Boolean(resolveMedia)}
            active={mediaVisible}
            onOpen={() => {
              openImage(piece.media);
            }}
          />
        ),
      )}
      {gallery ? (
        <MediaViewer
          gallery={gallery}
          resolveMedia={resolveMedia}
          scope={scope}
          onClose={close}
        />
      ) : null}
    </View>
  );
}

type WorkspaceMedia = ReturnType<typeof useWorkspaceMedia>;

/** The caption below inline media. */
function MediaLabel({ label }: { label: string }): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Text
      numberOfLines={1}
      style={[styles.mediaLabel, { color: theme.subtleText }]}
    >
      {label}
    </Text>
  );
}

/** A loaded picture opens the preview; a loaded video plays inline. */
function ReadyMedia({
  media,
  uri,
  onOpen,
  onDisplayError,
}: {
  media: MarkdownMedia;
  uri: string;
  onOpen: () => void;
  onDisplayError: () => void;
}): React.JSX.Element {
  if (media.kind === "video")
    return <NativeVideoCard uri={uri} label={media.label} />;
  return (
    <NativeAction
      accessibilityRole="button"
      accessibilityLabel={`Open image preview ${media.label}`}
      onPress={onOpen}
      style={styles.inlineImageButton}
    >
      <Image
        source={{ uri }}
        contentFit="contain"
        style={styles.inlineImage}
        accessibilityLabel={media.label}
        {...(media.path ? { onError: onDisplayError } : {})}
      />
      <MediaLabel label={media.label} />
    </NativeAction>
  );
}

/** A failed file offers a retry; otherwise a spinner while it loads. */
function PendingMedia({
  media,
  failed,
  active,
  onRetry,
}: {
  media: MarkdownMedia;
  failed: boolean;
  active: boolean;
  onRetry: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const video = media.kind === "video";
  const card = video ? styles.inlineVideoCard : styles.inlineImageButton;
  const frame = [
    video ? styles.inlineVideo : styles.inlineImage,
    styles.placeholder,
    { backgroundColor: theme.surfaceMuted },
  ];
  if (failed)
    return (
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={`Retry loading ${media.label}`}
        onPress={onRetry}
        style={card}
      >
        <View style={frame}>
          <Text style={[styles.placeholderText, { color: theme.mutedText }]}>
            {video ? "Video unavailable" : "Image unavailable"}
          </Text>
          <Text style={[styles.placeholderText, { color: theme.subtleText }]}>
            Tap to retry
          </Text>
        </View>
        <MediaLabel label={media.label} />
      </NativeAction>
    );
  return (
    <View accessibilityLabel={`Loading ${media.label}`} style={card}>
      <View style={frame}>
        {active ? <ActivityIndicator color={theme.subtleText} /> : null}
      </View>
      <MediaLabel label={media.label} />
    </View>
  );
}

/** Media that waits offscreen or for a tap, at its loaded size. */
function WaitingMedia({
  media,
  state,
  onLoad,
}: {
  media: MarkdownMedia;
  state: NonNullable<ReturnType<typeof placeholderState>>;
  onLoad: () => void;
}): React.JSX.Element {
  const video = media.kind === "video";
  return (
    <View style={video ? styles.inlineVideoCard : styles.inlineImageButton}>
      <MediaPlaceholder
        state={state}
        kind={video ? "video" : "image"}
        label={media.label}
        onLoad={onLoad}
        style={video ? styles.inlineVideo : styles.inlineImage}
      />
      <MediaLabel label={media.label} />
    </View>
  );
}

/** The load state of a piece: workspace files from the cache, URLs ready. */
function mediaState(
  media: MarkdownMedia,
  loaded: WorkspaceMedia["media"],
): WorkspaceMediaState | undefined {
  return media.path
    ? loaded[media.path]
    : { status: "ready", uri: media.uri ?? "" };
}

/**
 * One inline picture or video. Loading, offscreen and failed media keep the
 * loaded size, so rows do not jump when files arrive or are released.
 */
function InlineMedia({
  media,
  workspace,
  resolvable,
  active,
  onOpen,
}: {
  media: MarkdownMedia;
  workspace: WorkspaceMedia;
  /** Without a resolver (e.g. answered questions) workspace media shows its label. */
  resolvable: boolean;
  active: boolean;
  onOpen: () => void;
}): React.JSX.Element {
  const state = mediaState(media, workspace.media);
  const path = media.path;
  const onPath = (run: (path: string) => void) => () => {
    if (path) run(path);
  };
  if (state?.status === "ready" && state.uri)
    return (
      <ReadyMedia
        media={media}
        uri={state.uri}
        onOpen={onOpen}
        onDisplayError={onPath(workspace.reportDisplayError)}
      />
    );
  if (path && !resolvable)
    return (
      <View style={styles.inlineImageButton}>
        <MediaLabel label={media.label} />
      </View>
    );
  const placeholder = placeholderState(state);
  if (placeholder)
    return (
      <WaitingMedia
        media={media}
        state={placeholder}
        onLoad={onPath(workspace.request)}
      />
    );
  return (
    <PendingMedia
      media={media}
      failed={state?.status === "failed"}
      active={active}
      onRetry={onPath(workspace.retry)}
    />
  );
}

function NativeVideoCard({
  uri,
  label,
}: {
  uri: string;
  label: string;
}): React.JSX.Element {
  const player = useVideoPlayer(uri, (instance) => {
    instance.loop = false;
  });
  return (
    <View accessibilityLabel={`Video ${label}`} style={styles.inlineVideoCard}>
      <VideoView
        player={player}
        nativeControls
        contentFit="contain"
        style={styles.inlineVideo}
        accessibilityLabel={label}
      />
      <Text numberOfLines={1} style={styles.videoLabel}>
        {label}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  root: { minWidth: 0 },
  inlineImageButton: {
    minHeight: 44,
    alignSelf: "flex-start",
    maxWidth: "100%",
    gap: 5,
    paddingVertical: 4,
  },
  inlineImage: { width: 260, maxWidth: "100%", height: 220, borderRadius: 14 },
  inlineVideoCard: { width: "100%", maxWidth: 480, gap: 5, paddingVertical: 4 },
  inlineVideo: {
    width: "100%",
    height: 240,
    borderRadius: 14,
    backgroundColor: "#000000",
  },
  placeholder: { alignItems: "center", justifyContent: "center", gap: 4 },
  placeholderText: { fontSize: 13, textAlign: "center" },
  mediaLabel: { fontSize: 12 },
  videoLabel: { color: "#858590", fontSize: 12 },
  fileLabel: { minHeight: 44, justifyContent: "center" },
});
