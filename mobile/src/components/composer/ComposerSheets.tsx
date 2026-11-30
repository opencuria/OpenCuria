import React, { useEffect, useState } from "react";
import {
  ScrollView,
  StyleSheet,
  Text,
  View,
  type LayoutChangeEvent,
} from "react-native";
import Reanimated, { useAnimatedStyle } from "react-native-reanimated";
import { AtSign, FileText, Plus, Sparkles } from "lucide-react-native";
import type {
  ComposerSheet,
  NoticeSheetState,
} from "@opencuria/chat-core/composerSheets";
import type {
  HarnessPermissionRequest,
  HarnessPermissionResponse,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import type { MentionCandidate } from "@opencuria/chat-core/harnessMentions";
import {
  ComposerSheetPeek,
  ComposerSheetSurface,
  composerSheetsFloat,
} from "../../ui/ComposerSurface";
import { NativeAction } from "../../ui/primitives";
import { useTheme } from "../../ui/theme";
import { useChatLayout } from "../ChatLayout";

import { QuestionSheet, useQuestionDrafts } from "./QuestionSheet";
import { PermissionSheet } from "./PermissionSheet";
import { NoticeSheet, QueueSheet } from "./QueueSheet";

/** Pending agent gates; the host owns their transport and reports failures. */
export interface ComposerGates {
  questions: HarnessQuestionRequest[];
  permissions: HarnessPermissionRequest[];
  /** An answer to a pending question is on its way. */
  submitting?: boolean;
  /** A permission decision is on its way. */
  resolving?: boolean;
  onSubmitQuestion: (
    requestId: string,
    answers: string[],
  ) => void | Promise<void>;
  onSkipQuestion: (requestId: string) => void | Promise<void>;
  onResolvePermission: (
    requestId: string,
    response: HarnessPermissionResponse,
  ) => void | Promise<void>;
}

/** Actions on outgoing messages; the host owns their transport. */
export interface ComposerQueue {
  /** Messages queued for the running turn (FIFO). */
  steers: HarnessSteer[];
  /** Messages scheduled for later, earliest first. */
  scheduled: HarnessScheduledMessage[];
  /** False while the chat cannot take a message, e.g. a stopped workspace. */
  canSendNow?: boolean;
  /** Puts a queued message back into the composer. */
  onWithdrawSteer: (steerId: string) => void | Promise<void>;
  onSendNow: (messageId: string) => void | Promise<void>;
  onReschedule: (messageId: string, sendAt: Date) => void | Promise<void>;
  /** Puts a scheduled message back into the composer. */
  onEdit: (messageId: string) => void | Promise<void>;
  onDelete: (messageId: string) => void | Promise<void>;
}

/** The open chat's failed or stopped run (`runNotice`); the host dismisses it. */
export interface ComposerNotice {
  notice: NoticeSheetState | null;
  onDismiss?: (messageId: string) => void | Promise<void>;
}

export interface ComposerSheetStackProps {
  /** Ordered by `buildComposerSheets`; only the first sheet is interactive. */
  sheets: ComposerSheet[];
  gates?: ComposerGates;
  queue?: ComposerQueue;
  onDismissNotice?: ComposerNotice["onDismiss"];
  /** Opens a date and time picker for a scheduled message. */
  onChangeTime?: (message: HarnessScheduledMessage) => void;
  onSelectCandidate: (candidate: MentionCandidate) => void;
  testID?: string;
}

/**
 * An opaque sheet runs into the composer as in the webapp: its square lower
 * edge reaches under the composer (6pt core padding plus 8pt behind its
 * curve). A floating glass card keeps a gap instead (a negative overlap).
 */
const OVERLAP = composerSheetsFloat ? -8 : 14;
/** Visible edge of each sheet waiting beneath the top one. */
const PEEK = 7;
const MAX_PEEKS = 2;
const PEEK_HEIGHT = PEEK * (MAX_PEEKS + 1) + 22;
/**
 * Horizontal inset of a peek per level. Peeks above a translucent glass card
 * are clipped to their own edge, so they clear the card's rounded corners.
 */
function peekInset(depth: number): number {
  return composerSheetsFloat ? 10 + depth * 12 : depth * 9;
}
const NO_QUESTIONS: HarnessQuestionRequest[] = [];

/**
 * Sheet stack above the composer: tucked behind its top as in the webapp, or
 * a floating glass card where the composer is liquid glass. The top sheet is
 * interactive, lower ones peek out above it. The stack reports its height to
 * the chat layout, so the transcript stays scrollable above it, and it
 * shrinks with the keyboard. Question and permission sheets fold into their
 * header to free the transcript; a new request unfolds them.
 */
export function ComposerSheetStack({
  sheets,
  gates,
  queue,
  onDismissNotice,
  onChangeTime,
  onSelectCandidate,
  testID = "composer-sheet-stack",
}: ComposerSheetStackProps): React.JSX.Element {
  const { onSheetsHeight, sheetMaxHeight } = useChatLayout();
  const top = sheets[0];
  const peeks = Math.max(0, Math.min(sheets.length - 1, MAX_PEEKS));
  const key = top ? sheetKey(top) : null;
  const [collapsedKey, setCollapsedKey] = useState<string | null>(null);
  const collapsed = key !== null && collapsedKey === key;
  const drafts = useQuestionDrafts(gates?.questions ?? NO_QUESTIONS);
  const sizeStyle = useAnimatedStyle(() => ({
    maxHeight: sheetMaxHeight.value,
  }));

  const onLayout = (event: LayoutChangeEvent) =>
    onSheetsHeight(
      top ? Math.max(0, event.nativeEvent.layout.height - OVERLAP) : 0,
    );
  const toggleCollapsed = () =>
    setCollapsedKey((current) => (current === key ? null : key));

  let content: React.ReactNode = null;
  if (top?.kind === "mention" && top.mention)
    content = (
      <MentionSheet
        candidates={top.mention.candidates}
        onSelect={onSelectCandidate}
      />
    );
  else if (top?.kind === "question" && top.questions && gates)
    content = (
      <QuestionSheet
        requests={top.questions}
        drafts={drafts}
        submitting={Boolean(gates.submitting)}
        onSubmit={gates.onSubmitQuestion}
        onSkip={gates.onSkipQuestion}
        collapsed={collapsed}
        onToggleCollapsed={toggleCollapsed}
      />
    );
  else if (top?.kind === "permission" && top.permissions && gates)
    content = (
      <PermissionSheet
        requests={top.permissions}
        resolving={Boolean(gates.resolving)}
        onResolve={gates.onResolvePermission}
        collapsed={collapsed}
        onToggleCollapsed={toggleCollapsed}
      />
    );
  else if (top?.kind === "queue" && queue)
    content = (
      <QueueSheet
        steers={top.queue ?? []}
        scheduled={top.scheduled ?? []}
        queue={queue}
        onChangeTime={onChangeTime}
      />
    );
  else if (top?.kind === "notice" && top.notice)
    content = <NoticeSheet notice={top.notice} onDismiss={onDismissNotice} />;

  const shown = content !== null;
  // Without sheets the stack adds nothing, also before its next layout pass.
  useEffect(() => {
    if (!shown) onSheetsHeight(0);
  }, [onSheetsHeight, shown]);
  useEffect(() => () => onSheetsHeight(0), [onSheetsHeight]);

  return (
    <View
      testID={testID}
      collapsable={false}
      onLayout={onLayout}
      pointerEvents="box-none"
      style={content ? [styles.stack, { paddingTop: peeks * PEEK }] : undefined}
    >
      {content ? (
        <>
          {/* Farthest first, so nearer edges cover it. */}
          {sheets
            .slice(1, 1 + peeks)
            .map((sheet, index) => ({ sheet, depth: index + 1 }))
            .reverse()
            .map(({ sheet, depth }) => (
              <View
                key={sheet.kind}
                pointerEvents="none"
                testID="composer-sheet-peek"
                style={[
                  styles.peekSlot,
                  {
                    top: (peeks - depth) * PEEK,
                    left: peekInset(depth),
                    right: peekInset(depth),
                    // Glass shows what lies beneath it: only the edge stays.
                    height: composerSheetsFloat ? PEEK : PEEK_HEIGHT,
                  },
                ]}
              >
                <ComposerSheetPeek style={styles.peek} />
              </View>
            ))}
          <Reanimated.View style={[styles.top, sizeStyle]}>
            <ComposerSheetSurface style={styles.shrink}>
              <View
                testID="composer-sheet-top"
                style={[styles.shrink, styles.content]}
              >
                {content}
              </View>
            </ComposerSheetSurface>
          </Reanimated.View>
        </>
      ) : null}
    </View>
  );
}

/** The host reports failed resolutions; the sheet stays open for a retry. */

function sheetKey(sheet: ComposerSheet): string {
  const request = sheet.question ?? sheet.permission;
  return request ? `${sheet.kind}:${request.request_id}` : sheet.kind;
}

function MentionSheet({
  candidates,
  onSelect,
}: {
  candidates: MentionCandidate[];
  onSelect: (candidate: MentionCandidate) => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  const skills = candidates[0]?.kind === "skill";
  return (
    <View
      accessibilityLabel={`${skills ? "Skill" : "Context"} suggestions`}
      testID="composer-mention-sheet"
      style={styles.shrink}
    >
      <View style={styles.mentionTitle}>
        <Text style={[styles.mentionHeading, { color: theme.mutedText }]}>
          {skills ? "Skills" : "Add context"}
        </Text>
        <Text style={{ color: theme.subtleText, fontSize: 12 }}>
          Select to add
        </Text>
      </View>
      <ScrollView
        keyboardShouldPersistTaps="handled"
        scrollsToTop={false}
        style={[styles.shrink, { maxHeight: 192 }]}
      >
        {candidates.slice(0, 10).map((candidate) => (
          <NativeAction
            key={`${candidate.kind}:${candidate.insert}`}
            accessibilityRole="button"
            accessibilityLabel={`Add ${candidate.label}`}
            onPress={() => onSelect(candidate)}
            style={({ pressed }) => [
              styles.mentionItem,
              {
                backgroundColor: pressed ? theme.surfaceMuted : "transparent",
              },
            ]}
          >
            {candidate.kind === "skill" ? (
              <Sparkles size={16} color={theme.primary} />
            ) : candidate.kind === "agent" ? (
              <AtSign size={16} color={theme.primary} />
            ) : (
              <FileText size={16} color={theme.mutedText} />
            )}
            <Text
              numberOfLines={1}
              style={{ flex: 1, color: theme.text, fontSize: 14 }}
            >
              {candidate.label}
            </Text>
            <Plus size={16} color={theme.subtleText} />
          </NativeAction>
        ))}
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  stack: {
    marginHorizontal: composerSheetsFloat ? 0 : 10,
    marginBottom: -OVERLAP,
  },
  peekSlot: { position: "absolute", overflow: "hidden" },
  peek: { height: PEEK_HEIGHT },
  top: { minHeight: 0 },
  shrink: { flexShrink: 1, minHeight: 0 },
  content: { paddingTop: 4, paddingBottom: Math.max(OVERLAP, 0) + 12 },
  mentionTitle: {
    flexDirection: "row",
    justifyContent: "space-between",
    paddingHorizontal: 16,
    paddingTop: 10,
    paddingBottom: 6,
  },
  mentionHeading: { fontSize: 12, fontWeight: "600" },
  mentionItem: {
    minHeight: 46,
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    paddingHorizontal: 16,
  },
});
