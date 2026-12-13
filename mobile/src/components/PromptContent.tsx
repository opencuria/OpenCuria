import React, { useContext, useMemo, useState } from "react";
import {
  ActivityIndicator,
  Linking,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { Image } from "expo-image";
import { Sparkles } from "lucide-react-native";
import type {
  ComposerFileToken,
  ComposerToken,
} from "@opencuria/chat-core/composerTokens";
import { workspaceRelativePath } from "@opencuria/chat-core/harnessMentions";
import { resolveWorkspaceLinkPath } from "@opencuria/chat-core/workspaceFileRefs";
import { NativeAction } from "../ui/controls";
import { useTheme, type OpenCuriaTheme } from "../ui/theme";
import { WorkspaceFileIcon } from "./WorkspaceFileIcon";
import { galleryFor, type MediaGallery } from "./chatGallery";
import { isSafeExternalUrl, type MarkdownMedia } from "./markdownMedia";
import { MediaPlaceholder } from "./MediaPlaceholder";
import { MediaGalleryContext, MediaViewer } from "./MediaViewer";
import {
  placeholderState,
  useWorkspaceMedia,
  type ChatMediaResolver,
  type WorkspaceMediaState,
} from "./useWorkspaceMedia";
import type { PromptRun } from "./promptBlocks";
import { shortFileName } from "./composer/composerDisplay";

/** Type of the prompt text; chips are sized against it. */
const PROMPT_FONT = 17;
const PROMPT_LINE = 26;

/**
 * A prompt paragraph laid out natively, so mention chips flow with its text
 * like the webapp's badges.
 */
export function PromptParagraph({
  runs,
  onOpenFile,
  testID,
}: {
  runs: PromptRun[];
  onOpenFile?: ((path: string) => void) | undefined;
  testID?: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  const openLink = (href: string) => {
    const path = resolveWorkspaceLinkPath(href);
    if (path) onOpenFile?.(path);
    else if (isSafeExternalUrl(href))
      void Linking.openURL(href).catch(() => undefined);
  };
  return (
    <Text testID={testID} style={[styles.paragraph, { color: theme.text }]}>
      {runs.map((run, index) =>
        run.kind === "mention" ? (
          <MentionChip
            key={`mention:${String(index)}`}
            token={run.token}
            onOpenFile={onOpenFile}
          />
        ) : (
          <Text
            key={`text:${String(index)}`}
            {...linkPress(run.href, openLink)}
            style={runStyle(run, theme)}
          >
            {run.text}
          </Text>
        ),
      )}
    </Text>
  );
}

type TextRun = Extract<PromptRun, { kind: "text" }>;

/** A linked run opens its target when pressed. */
function linkPress(
  href: string | undefined,
  open: (href: string) => void,
): { onPress?: () => void } {
  if (!href) return {};
  return {
    onPress: () => {
      open(href);
    },
  };
}

/** Underline for links, strike-through for deletions, both when both. */
function decoration(
  run: TextRun,
): "underline" | "line-through" | "underline line-through" | null {
  if (run.strike) return run.href ? "underline line-through" : "line-through";
  return run.href ? "underline" : null;
}

function runStyle(run: TextRun, theme: OpenCuriaTheme) {
  const line = decoration(run);
  return [
    run.strong && styles.strong,
    run.em && styles.em,
    line && { textDecorationLine: line },
    run.code && [styles.code, { backgroundColor: theme.codeBackground }],
  ];
}

/** The webapp's mention badge: file icon and name, or the agent. */
function MentionChip({
  token,
  onOpenFile,
}: {
  token: ComposerToken;
  onOpenFile?: ((path: string) => void) | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  const file = token.kind === "file";
  const chip = (
    <>
      {file ? (
        <WorkspaceFileIcon path={token.path} size={14} />
      ) : (
        <Sparkles size={13} color={theme.primary} />
      )}
      <Text
        style={[styles.chipLabel, { color: file ? theme.text : theme.primary }]}
      >
        {file ? shortFileName(token.name) : `@agent:${token.name}`}
      </Text>
    </>
  );
  const style = [
    styles.chip,
    { backgroundColor: theme.surface, borderColor: theme.border },
  ];
  return file && onOpenFile ? (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={`Open file ${workspaceRelativePath(token.path)}`}
      onPress={() => {
        onOpenFile(token.path);
      }}
      style={({ pressed }) => [style, pressed && styles.pressed]}
      testID="prompt-mention-file"
    >
      {chip}
    </Pressable>
  ) : (
    <View
      accessibilityLabel={
        file ? workspaceRelativePath(token.path) : `Agent ${token.name}`
      }
      style={style}
      testID={file ? "prompt-mention-file" : "prompt-mention-agent"}
    >
      {chip}
    </View>
  );
}

/** A thumbnail's file icon and name, while it cannot show the picture. */
function ThumbnailName({
  path,
  label,
}: {
  path: string;
  label: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <>
      <WorkspaceFileIcon path={path} size={16} />
      <Text
        numberOfLines={1}
        style={[styles.thumbnailLabel, { color: theme.mutedText }]}
      >
        {label}
      </Text>
    </>
  );
}

interface ThumbnailProps {
  path: string;
  item: MarkdownMedia;
  state: WorkspaceMediaState | undefined;
  loading: boolean;
  media: Pick<
    ReturnType<typeof useWorkspaceMedia>,
    "retry" | "request" | "reportDisplayError"
  >;
  onOpen: () => void;
}

/** One picture: shown, its preview to load, a retry or loading. */
function PromptThumbnail({
  path,
  item,
  state,
  loading,
  media,
  onOpen,
}: ThumbnailProps): React.JSX.Element {
  const { theme } = useTheme();
  const frame = [
    styles.thumbnail,
    { backgroundColor: theme.surfaceMuted, borderColor: theme.border },
  ];
  if (state?.status === "ready")
    return (
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={`Open image preview ${item.label}`}
        onPress={onOpen}
        style={frame}
      >
        <Image
          source={{ uri: state.uri }}
          contentFit="cover"
          style={styles.thumbnailImage}
          accessibilityLabel={item.label}
          onError={() => {
            media.reportDisplayError(path);
          }}
        />
      </NativeAction>
    );
  const placeholder = placeholderState(state);
  if (placeholder)
    return (
      <MediaPlaceholder
        state={placeholder}
        kind="image"
        label={item.label}
        fit="cover"
        compact
        onLoad={() => {
          media.request(path);
        }}
        style={frame}
      />
    );
  if (state?.status === "failed")
    return (
      <NativeAction
        accessibilityRole="button"
        accessibilityLabel={`Retry loading ${item.label}`}
        onPress={() => {
          media.retry(path);
        }}
        style={[frame, styles.thumbnailFallback]}
      >
        <ThumbnailName path={path} label={item.label} />
      </NativeAction>
    );
  return (
    <View
      accessibilityLabel={`Loading ${item.label}`}
      style={[frame, styles.thumbnailFallback]}
    >
      {loading ? (
        <ActivityIndicator color={theme.subtleText} />
      ) : (
        <ThumbnailName path={path} label={item.label} />
      )}
    </View>
  );
}

/**
 * Thumbnails of the pictures a prompt mentions, below its bubble as in the
 * webapp. A tap opens the chat's gallery.
 */
export function PromptImages({
  images,
  resolveMedia,
  mediaVisible = true,
  mediaScopeKey,
  testID = "prompt-images",
}: {
  images: ComposerFileToken[];
  resolveMedia?: ChatMediaResolver | undefined;
  mediaVisible?: boolean;
  mediaScopeKey?: string | number | undefined;
  testID?: string;
}): React.JSX.Element {
  const scope = String(mediaScopeKey ?? "");
  const entries = useMemo(
    () =>
      images.map((image) => ({
        path: image.path,
        item: {
          kind: "image",
          path: image.path,
          label: image.name,
        } satisfies MarkdownMedia,
      })),
    [images],
  );
  const items = useMemo(() => entries.map((entry) => entry.item), [entries]);
  const paths = useMemo(() => images.map((image) => image.path), [images]);
  const media = useWorkspaceMedia({
    paths,
    resolve: resolveMedia,
    scope,
    active: mediaVisible,
  });
  const openChatGallery = useContext(MediaGalleryContext);
  const [gallery, setGallery] = useState<MediaGallery | null>(null);
  return (
    <View testID={testID} style={styles.images}>
      {entries.map(({ path, item }) => (
        <PromptThumbnail
          key={path}
          path={path}
          item={item}
          state={media.media[path]}
          loading={Boolean(resolveMedia) && mediaVisible}
          media={media}
          onOpen={() => {
            if (openChatGallery) openChatGallery(item, items);
            else setGallery(galleryFor(item, [], items));
          }}
        />
      ))}
      {gallery ? (
        <MediaViewer
          gallery={gallery}
          resolveMedia={resolveMedia}
          scope={scope}
          onClose={() => {
            setGallery(null);
          }}
        />
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  paragraph: { fontSize: PROMPT_FONT, lineHeight: PROMPT_LINE },
  strong: { fontWeight: "600" },
  em: { fontStyle: "italic" },
  code: { fontFamily: "monospace", fontSize: 15 },
  // Inline views sit on the baseline; the nudge centers the chip on the text.
  // Sized by its short label: the text layout wraps it as one word.
  chip: {
    height: 24,
    flexDirection: "row",
    alignItems: "center",
    gap: 5,
    paddingHorizontal: 7,
    borderRadius: 7,
    borderWidth: StyleSheet.hairlineWidth,
    transform: [{ translateY: 5 }],
  },
  pressed: { opacity: 0.6 },
  chipLabel: { fontSize: 14, lineHeight: 18, fontWeight: "500" },
  images: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "flex-end",
    gap: 6,
  },
  thumbnail: {
    width: 88,
    height: 66,
    borderRadius: 12,
    borderWidth: StyleSheet.hairlineWidth,
    overflow: "hidden",
  },
  thumbnailImage: { width: "100%", height: "100%" },
  thumbnailFallback: {
    alignItems: "center",
    justifyContent: "center",
    gap: 4,
    paddingHorizontal: 6,
  },
  thumbnailLabel: { fontSize: 10, maxWidth: "100%" },
});
