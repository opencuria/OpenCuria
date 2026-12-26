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
import type { HarnessPart } from "@opencuria/chat-core/harness";
import { steerSkills } from "@opencuria/chat-core/messageSkills";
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
import { PromptSkills } from "./PromptSkills";
import {
  HANDLE_SLOP,
  MENU_DISMISS_MS,
  PromptSelectionContext,
  SkillsContext,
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

/** Whether a page point lies on a frame or within reach of its handles. */
function nearFrame(
  point: { x: number; y: number },
  frame: { left: number; top: number; width: number; height: number },
): boolean {
  return (
    point.x >= frame.left - HANDLE_SLOP &&
    point.x <= frame.left + frame.width + HANDLE_SLOP &&
    point.y >= frame.top - HANDLE_SLOP &&
    point.y <= frame.top + frame.height + HANDLE_SLOP
  );
}

/**
 * The prompt's text selected in place: it ends when the transcript is
 * touched beside the bubble or the keyboard comes up.
 */
function useInPlaceSelection(bubble: React.RefObject<View | null>) {
  const [selecting, setSelecting] = useState(false);
  const selection = useContext(PromptSelectionContext);
  useEffect(() => {
    if (!selecting) return;
    const end = () => {
      setSelecting(false);
    };
    // `measure` reports x, y, width, height, then the page offset.
    const stop = selection.listen((x, y) => {
      bubble.current?.measure((...frame: number[]) => {
        const [, , width = 0, height = 0, left = 0, top = 0] = frame;
        if (!nearFrame({ x, y }, { left, top, width, height })) end();
      });
    });
    const keyboard = Keyboard.addListener("keyboardWillShow", end);
    return () => {
      keyboard.remove();
      stop();
    };
  }, [selection, selecting, bubble]);
  return { selecting, setSelecting };
}

/** Runs a menu action once the iOS menu is gone; cleared on unmount. */
function useAfterMenu() {
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  return (run: () => void) => {
    timer.current = setTimeout(run, MENU_DISMISS_MS);
  };
}

/** Copy, Edit (when allowed), Select text (iOS only) and Share. */
function promptActions(hasText: boolean, editable: boolean) {
  return [
    { id: "copy", title: "Copy", symbol: "doc.on.doc", disabled: !hasText },
    ...(editable ? [{ id: "edit", title: "Edit", symbol: "pencil" }] : []),
    // Android cannot select a text view's text for the user.
    ...(Platform.OS === "ios"
      ? [
          {
            id: "select",
            title: "Select text",
            symbol: "selection.pin.in.out",
            disabled: !hasText,
          },
        ]
      : []),
    {
      id: "share",
      title: "Share",
      symbol: "square.and.arrow.up",
      disabled: !hasText,
    },
  ];
}

interface PromptBubbleProps {
  messageId: string;
  /** The prompt as sent: copied, shared and offered for selection. */
  text: string | null;
  sentAt?: string | null | undefined;
  onCopy: () => void;
  /** Hidden when undefined. */
  onEdit?: (() => void) | undefined;
}

/** The bubble's menu actions; editing and selecting wait for the menu. */
function useMenuSelect(
  { text, onCopy, onEdit }: PromptBubbleProps,
  startSelecting: () => void,
) {
  const afterMenu = useAfterMenu();
  return (action: string) => {
    if (action === "copy") onCopy();
    else if (action === "edit") {
      // The composer only takes focus once the iOS menu is gone.
      if (Platform.OS === "ios") afterMenu(() => onEdit?.());
      else onEdit?.();
    } else if (action === "select")
      // The text view only keeps its selection once the menu is gone.
      afterMenu(startSelecting);
    else if (action === "share" && text)
      void Share.share({ message: text }).catch(() => undefined);
  };
}

/**
 * A sent prompt's bubble. Holding it lifts it with a haptic tick and opens
 * its actions under the time it was sent, as in native messengers.
 */
export function PromptBubble(
  props: React.PropsWithChildren<PromptBubbleProps>,
): React.JSX.Element {
  const { messageId, text, sentAt, onEdit, children } = props;
  const { theme } = useTheme();
  const window = useWindowDimensions();
  // iOS hosts the bubble at its own size, so its width cap is in points:
  // first the window less the transcript padding, then its measured row.
  const [rowWidth, setRowWidth] = useState(() => window.width - 32);
  const [bubbleWidth, setBubbleWidth] = useState<number | undefined>();
  const bubble = useRef<View>(null);
  const { selecting, setSelecting } = useInPlaceSelection(bubble);
  const select = useMenuSelect(props, () => {
    setSelecting(true);
  });
  const shown = useMemo(() => (text ? composerDisplay(text).text : ""), [text]);
  const bubbleStyle = [
    styles.userBubble,
    {
      backgroundColor: theme.userBubble,
      maxWidth: Math.floor(rowWidth * USER_BUBBLE_SHARE),
    },
  ];
  const sentLabel = sentAt ? formatSendTime(sentAt) : "";
  return (
    <View
      style={styles.promptRow}
      onLayout={(event) => {
        setRowWidth(event.nativeEvent.layout.width);
      }}
    >
      {selecting ? (
        // Out of the menu, so holding the text adjusts the selection.
        <View ref={bubble} style={[bubbleStyle, { width: bubbleWidth }]}>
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
          label={sentLabel || "Your message"}
          fitContent
          previewRadius={USER_BUBBLE_RADIUS}
          actions={promptActions(Boolean(text), Boolean(onEdit))}
          onSelect={select}
        >
          {(showMenu) => (
            // iOS presents the menu itself; Android opens it on this long press.
            <Pressable
              testID={`chat-message-menu-${messageId}`}
              accessibilityLabel={`Your message: ${text ?? ""}`}
              onLongPress={showMenu}
              onLayout={(event) => {
                setBubbleWidth(event.nativeEvent.layout.width);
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
  part,
  resolveMedia,
  onOpenFile,
  mediaVisible,
  mediaScopeKey,
}: {
  part: HarnessPart;
  resolveMedia?: ChatMediaResolver | undefined;
  onOpenFile?: OpenFile | undefined;
  mediaVisible: boolean;
  mediaScopeKey?: string | number | undefined;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { id: partId, output: markdown } = part;
  const layout = useMemo(() => promptLayout(markdown), [markdown]);
  const skills = steerSkills(part, useContext(SkillsContext));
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
      <PromptSkills skills={skills} testID={`chat-steer-skills-${partId}`} />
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
