/** Prompt bubbles: text, mentions, in-place selection and queued steers. */
import React, { useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  Keyboard,
  Platform,
  Pressable,
  Share,
  Text,
  TextInput,
  View,
  useWindowDimensions,
} from "react-native";
import { formatSendTime } from "@opencuria/chat-core/sendLater";
import { NativeContextMenu } from "../../ui/ContextMenu";
import { useTheme } from "../../ui/theme";
import { ChatMarkdown } from "../ChatMarkdown";
import { PromptImages, PromptParagraph } from "../PromptContent";
import { promptLayout, type PromptLayout } from "../promptBlocks";
import { composerDisplay } from "../composer/composerDisplay";
import { imageMentionMarkdown } from "../chatGallery";

import type { OpenFile } from "./ChatMessages.types";
import type { ChatMediaResolver } from "../useWorkspaceMedia";
import {
  HANDLE_SLOP,
  MENU_DISMISS_MS,
  PromptSelectionContext,
  SelectionTouch,
  USER_BUBBLE_RADIUS,
  USER_BUBBLE_SHARE,
  styles,
} from "./transcriptShared";

/**
 * Text of a prompt. Mentions are chips in the flow of their paragraph, as in
 * the webapp; pictures it mentions show as `PromptImages` below the bubble.
 */
export function UserMessageContent({
  markdown,
  layout,
  resolveMedia,
  onOpenFile,
  mediaVisible = true,
  mediaScopeKey,
  selectable,
  testID = "chat-user-message-content",
}: {
  markdown: string;
  /** `promptLayout(markdown)`, when the host already has it. */
  layout?: PromptLayout | undefined;
  resolveMedia?: ChatMediaResolver | undefined;
  onOpenFile?: OpenFile | undefined;
  mediaVisible?: boolean;
  mediaScopeKey?: string | number | undefined;
  /** Native text selection (default); off inside a bubble with a menu. */
  selectable?: boolean;
  testID?: string;
}): React.JSX.Element {
  const blocks = useMemo(
    () => (layout ?? promptLayout(markdown)).blocks,
    [layout, markdown],
  );
  return (
    <View testID={testID} style={styles.userMessageContent}>
      {blocks.map((block, index) =>
        block.kind === "paragraph" ? (
          <PromptParagraph
            key={`paragraph:${String(index)}`}
            runs={block.runs}
            onOpenFile={onOpenFile}
          />
        ) : (
          <ChatMarkdown
            key={`markdown:${String(index)}`}
            markdown={block.markdown}
            variant="prompt"
            selectable={selectable}
            mediaVisible={mediaVisible}
            mediaScopeKey={mediaScopeKey}
            resolveMedia={resolveMedia}
            onOpenFile={onOpenFile}
          />
        ),
      )}
    </View>
  );
}

/**
 * A sent prompt's bubble. Holding it lifts it with a haptic tick and opens
 * its actions under the time it was sent, as in native messengers.
 */
export function PromptBubble({
  messageId,
  text,
  sentAt,
  onCopy,
  onEdit,
  children,
}: React.PropsWithChildren<{
  messageId: string;
  /** The prompt as sent: copied, shared and offered for selection. */
  text: string | null;
  sentAt?: string | null | undefined;
  onCopy: () => void;
  /** Hidden when undefined. */
  onEdit?: (() => void) | undefined;
}>): React.JSX.Element {
  const { theme } = useTheme();
  const window = useWindowDimensions();
  // iOS hosts the bubble at its own size, so its width cap is in points:
  // first the window less the transcript padding, then its measured row.
  const [rowWidth, setRowWidth] = useState(() => window.width - 32);
  const [selecting, setSelecting] = useState(false);
  const bubble = useRef<View>(null);
  const bubbleWidth = useRef<number | undefined>(undefined);
  const selectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const activeSelection = useContext(PromptSelectionContext);
  const shown = useMemo(() => (text ? composerDisplay(text).text : ""), [text]);
  useEffect(
    () => () => {
      if (selectTimer.current) clearTimeout(selectTimer.current);
    },
    [],
  );
  useEffect(() => {
    if (!selecting) return;
    const end = () => {
      setSelecting(false);
    };
    const touchedAt: SelectionTouch = (x, y) => {
      bubble.current?.measure((_x, _y, width, height, left, top) => {
        const inside =
          x >= left - HANDLE_SLOP &&
          x <= left + width + HANDLE_SLOP &&
          y >= top - HANDLE_SLOP &&
          y <= top + height + HANDLE_SLOP;
        if (!inside) end();
      });
    };
    activeSelection.current = touchedAt;
    const keyboard = Keyboard.addListener("keyboardWillShow", end);
    return () => {
      keyboard.remove();
      if (activeSelection.current === touchedAt) activeSelection.current = null;
    };
  }, [activeSelection, selecting]);
  const select = (action: string) => {
    if (action === "copy") onCopy();
    else if (action === "edit") {
      // The composer only takes focus once the iOS menu is gone.
      if (Platform.OS === "ios")
        selectTimer.current = setTimeout(() => onEdit?.(), MENU_DISMISS_MS);
      else onEdit?.();
    } else if (action === "select") {
      // The text view only keeps its selection once the menu is gone.
      selectTimer.current = setTimeout(() => {
        setSelecting(true);
      }, MENU_DISMISS_MS);
    } else if (action === "share" && text)
      void Share.share({ message: text }).catch(() => undefined);
  };
  const bubbleStyle = [
    styles.userBubble,
    {
      backgroundColor: theme.userBubble,
      maxWidth: Math.floor(rowWidth * USER_BUBBLE_SHARE),
    },
  ];
  return (
    <View
      style={styles.promptRow}
      onLayout={(event) => {
        setRowWidth(event.nativeEvent.layout.width);
      }}
    >
      {selecting ? (
        // Out of the menu, so holding the text adjusts the selection.
        <View
          ref={bubble}
          style={[bubbleStyle, { width: bubbleWidth.current }]}
        >
          <SelectedPrompt
            text={shown}
            onDeselect={() => {
              setSelecting(false);
            }}
            testID={`chat-select-text-${messageId}`}
          />
        </View>
      ) : (
        <NativeContextMenu
          label={(sentAt && formatSendTime(sentAt)) || "Your message"}
          fitContent
          previewRadius={USER_BUBBLE_RADIUS}
          actions={[
            {
              id: "copy",
              title: "Copy",
              symbol: "doc.on.doc",
              disabled: !text,
            },
            ...(onEdit
              ? [{ id: "edit", title: "Edit", symbol: "pencil" }]
              : []),
            // Android cannot select a text view's text for the user.
            ...(Platform.OS === "ios"
              ? [
                  {
                    id: "select",
                    title: "Select text",
                    symbol: "selection.pin.in.out",
                    disabled: !text,
                  },
                ]
              : []),
            {
              id: "share",
              title: "Share",
              symbol: "square.and.arrow.up",
              disabled: !text,
            },
          ]}
          onSelect={select}
        >
          {(showMenu) => (
            // iOS presents the menu itself; Android opens it on this long press.
            <Pressable
              testID={`chat-message-menu-${messageId}`}
              accessibilityLabel={`Your message: ${text ?? ""}`}
              onLongPress={showMenu}
              onLayout={(event) => {
                bubbleWidth.current = event.nativeEvent.layout.width;
              }}
              style={bubbleStyle}
            >
              {children}
            </Pressable>
          )}
        </NativeContextMenu>
      )}
    </View>
  );
}

/**
 * A prompt's text selected in place: a read-only native text view that
 * selects everything at first, with the system's handles and edit menu
 * (Copy, Look Up, Translate, Share).
 */
function SelectedPrompt({
  text,
  onDeselect,
  testID,
}: {
  text: string;
  /** The reader cleared the selection, e.g. by tapping the text. */
  onDeselect: () => void;
  testID?: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  // Selects all once; afterwards the handles own the selection.
  const [initial, setInitial] = useState<
    { start: number; end: number } | undefined
  >({ start: 0, end: text.length });
  const ranged = useRef(false);
  return (
    <TextInput
      testID={testID}
      value={text}
      editable={false}
      multiline
      scrollEnabled={false}
      // Native, unlike focus(), which skips read-only fields.
      autoFocus
      selection={initial}
      onSelectionChange={({ nativeEvent: { selection } }) => {
        if (selection.end > selection.start) {
          ranged.current = true;
          setInitial(undefined);
        } else if (ranged.current) onDeselect();
      }}
      style={[styles.selectText, { color: theme.text }]}
    />
  );
}

/** A message the user sent while the agent worked, inside its turn. */
export function SteerBubble({
  partId,
  markdown,
  resolveMedia,
  onOpenFile,
  mediaVisible,
  mediaScopeKey,
}: {
  partId: string;
  markdown: string;
  resolveMedia?: ChatMediaResolver | undefined;
  onOpenFile?: OpenFile | undefined;
  mediaVisible: boolean;
  mediaScopeKey?: string | number | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  const layout = useMemo(() => promptLayout(markdown), [markdown]);
  return (
    <View testID={`chat-steer-${partId}`} style={styles.steerRow}>
      <View
        style={[styles.userBubble, { backgroundColor: theme.surfaceMuted }]}
      >
        <UserMessageContent
          markdown={markdown}
          layout={layout}
          mediaScopeKey={mediaScopeKey}
          mediaVisible={mediaVisible}
          resolveMedia={resolveMedia}
          onOpenFile={onOpenFile}
          testID={`chat-steer-content-${partId}`}
        />
      </View>
      {layout.images.length ? (
        <PromptImages
          images={layout.images}
          resolveMedia={resolveMedia}
          mediaVisible={mediaVisible}
          mediaScopeKey={mediaScopeKey}
          testID={`chat-steer-images-${partId}`}
        />
      ) : null}
      <Text style={[styles.steerCaption, { color: theme.subtleText }]}>
        Sent while working
      </Text>
    </View>
  );
}

export function MentionImage({
  path,
  name,
  resolveMedia,
  mediaVisible,
  mediaScopeKey,
}: {
  path: string;
  name: string;
  resolveMedia?: ChatMediaResolver | undefined;
  mediaVisible: boolean;
  mediaScopeKey?: string | number | undefined;
}): React.JSX.Element {
  return (
    <ChatMarkdown
      markdown={imageMentionMarkdown(path, name)}
      resolveMedia={resolveMedia}
      mediaVisible={mediaVisible}
      mediaScopeKey={mediaScopeKey}
    />
  );
}
