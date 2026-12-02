import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Pencil, X } from "lucide-react-native";
import { StyleSheet, Text, View } from "react-native";
import { type MentionCandidate } from "@opencuria/chat-core/harnessMentions";
import { buildComposerSheets } from "@opencuria/chat-core/composerSheets";
import type { HarnessScheduledMessage } from "@opencuria/chat-core/harness";
import { sendLaterOptions } from "@opencuria/chat-core/sendLater";
import { appendDictation } from "@opencuria/chat-core/voiceInput";
import { Banner } from "../../ui/primitives";
import { IconButton } from "../../ui/controls";
import { type NativeMenuAction } from "../../ui/NativeMenu";
import { ComposerSurface } from "../../ui/ComposerSurface";
import { ComposerEditor } from "./ComposerEditor";
import { armPromptFlight } from "../PromptFlight";
import {
  ComposerSheetStack,
  type ComposerGates,
  type ComposerNotice,
  type ComposerQueue,
} from "./ComposerSheets";
import { SendLaterSheet } from "./SendLaterSheet";
import { INPUT_MAX_HEIGHT, useComposerEditor } from "./useComposerEditor";
import { AttachmentChips, SkillChips } from "./ComposerChips";
import {
  ComposerToolbar,
  WorkspacePicker,
  type AttachmentSource,
} from "./ComposerControls";
import {
  VoiceClipRows,
  VoiceRecordingBar,
  type ComposerVoice,
} from "./ComposerVoice";
import {
  COMPOSER_INPUT_NATIVE_ID,
  ComposerDismissArea,
  useChatLayout,
} from "../ChatLayout";
import { useTheme } from "../../ui/theme";

export interface ComposerSkill {
  id: string;
  name: string;
  description?: string;
}
export interface ComposerAttachment {
  id: string;
  uri: string;
  name: string;
  mimeType?: string;
  size?: number;
  kind?: "image" | "video" | "file";
}
export interface ComposerSettingsSummary {
  harness?: string;
  mode?: "plan" | "build" | string;
  model?: string;
  effort?: string;
}
/** The workspace a new chat's prompt goes to, and the menu to change it. */
export interface ComposerWorkspace {
  name: string;
  /** One action per workspace; `selected` marks the current one. */
  actions: NativeMenuAction[];
  onSelect: (id: string) => void;
}

/** A sent prompt the field holds for editing. */
export interface ComposerEditing {
  /** The edited message; a new id focuses the field again. */
  id: string;
  onCancel: () => void;
}

/** What the composer hands to its host when sending or scheduling. */
export interface ComposerSubmission {
  text: string;
  skillIds: string[];
  attachments: ComposerAttachment[];
}

export interface ChatComposerProps {
  draft: string;
  onDraftChange: (
    draft: string,
    selection: { start: number; end: number },
  ) => void;
  onSend: (value: ComposerSubmission) => void | Promise<void>;
  /**
   * Schedules the draft like `onSend` sends it. Enables "Send later" on a
   * long press of the send button.
   */
  onSchedule?: (
    value: ComposerSubmission,
    sendAt: Date,
  ) => void | Promise<void>;
  onStop?: () => void | Promise<void>;
  /** A run or a send is in progress: Stop is available. */
  busy?: boolean;
  /**
   * The agent is working: a message steers the running turn, so the composer
   * offers Send next to a compact Stop while there is a draft.
   */
  steering?: boolean;
  disabled?: boolean;
  /**
   * False keeps the draft editable but neither sends it nor adds attachments,
   * e.g. offline.
   */
  canSend?: boolean;
  /** A new chat has no model yet: the draft stays, Send waits for one. */
  missingModel?: boolean;
  placeholder?: string;
  /** Workspace picker above the editor; hosts pass it only for new chats. */
  workspace?: ComposerWorkspace;
  /** Summary shown on the model control; pressing it calls `onSettings`. */
  settings?: ComposerSettingsSummary;
  onSettings?: () => void;
  skills?: ComposerSkill[];
  selectedSkillIds?: string[];
  onSelectedSkillIdsChange?: (ids: string[]) => void;
  attachments?: ComposerAttachment[];
  onAttachmentsChange?: (files: ComposerAttachment[]) => void;
  /** Optional parent-owned asynchronous workspace file lookup for `@` queries. */
  onSearchMentions?: (query: string) => Promise<MentionCandidate[]>;
  /** Parent may pass freshly fetched mention/skill results while a query is active. */
  proposals?: MentionCandidate[];
  /** Changes when the owning chat/workspace context changes; invalidates transient work. */
  contextKey?: string | number;
  /** Native platform adapters return selected records; the parent owns permissions and upload. */
  onTakePhoto?: () => Promise<ComposerAttachment | ComposerAttachment[] | null>;
  onChoosePhotos?: () => Promise<
    ComposerAttachment | ComposerAttachment[] | null
  >;
  onChooseFiles?: () => Promise<
    ComposerAttachment | ComposerAttachment[] | null
  >;
  /** Pending questions and permissions, shown as sheets above the editor. */
  gates?: ComposerGates;
  /** Queued steers and scheduled messages, shown as a sheet above the editor. */
  queue?: ComposerQueue;
  /** The chat's failed or stopped run, shown as a sheet above the editor. */
  notice?: ComposerNotice;
  /**
   * The draft is a sent prompt being edited: a banner above the field cancels
   * it, and `onSend` receives the edit.
   */
  editing?: ComposerEditing;
  /**
   * Dictation: a microphone takes the send button's place while the draft is
   * empty. Transcripts of this chat arrive at the end of the draft.
   */
  voice?: ComposerVoice;
  testID?: string;
}

/**
 * Controlled native composer. Native editing keeps its own caret; the parent
 * receives the best synchronous selection estimate and native selection events
 * correct it. Only candidate insertion explicitly moves the caret. Network,
 * picker, context reset, and transport lifecycle are owned by the host.
 */
export function ChatComposer({
  draft,
  onDraftChange,
  onSend,
  onSchedule,
  onStop,
  busy = false,
  steering = false,
  disabled = false,
  canSend = true,
  missingModel = false,
  placeholder = "Ask OpenCuria",
  workspace,
  settings,
  onSettings,
  skills = [],
  selectedSkillIds = [],
  onSelectedSkillIdsChange,
  attachments = [],
  onAttachmentsChange,
  onSearchMentions,
  proposals,
  contextKey,
  onTakePhoto,
  onChoosePhotos,
  onChooseFiles,
  gates,
  queue,
  notice,
  editing,
  voice,
  testID = "chat-composer",
}: ChatComposerProps): React.JSX.Element {
  const { theme } = useTheme();
  const { dismissKeyboard, onComposerLayout } = useChatLayout();
  const [sending, setSending] = useState(false);
  const {
    inputRef,
    display,
    query,
    candidates,
    editorKey,
    inputScrolls,
    setInputScrolls,
    draftRef,
    selectionRef,
    changeText,
    selectCandidate,
    onSelectionChange,
    replaceDraft,
    clearQuery,
    resetForContext,
  } = useComposerEditor({
    draft,
    onDraftChange,
    onSearchMentions,
    proposals,
    skills,
    steering,
    selectedSkillIds,
    onSelectedSkillIdsChange,
    editingId: editing?.id,
    clearError: () => setError(null),
    // Parent reset/prefill is distinct from a native edit: a send in flight
    // no longer owns the draft.
    onParentDraft: () => {
      operationGeneration.current += 1;
      sendingRef.current = false;
      setSending(false);
    },
  });
  const [stopping, setStopping] = useState(false);
  const sendingRef = useRef(false);
  const stopInFlight = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const attachmentsRef = useRef(attachments);
  const pickerInFlight = useRef(false);
  const operationGeneration = useRef(0);
  const mounted = useRef(true);
  const contextKeyRef = useRef(contextKey);
  // The draft or a scheduled message waiting for a custom send time.
  const [timePicker, setTimePicker] = useState<
    | { kind: "draft" }
    | { kind: "reschedule"; message: HarnessScheduledMessage }
    | null
  >(null);

  attachmentsRef.current = attachments;

  const activeSkills = useMemo(
    () =>
      selectedSkillIds.map((id) => {
        const skill = skills.find((item) => item.id === id);
        return skill ?? { id, name: id };
      }),
    [selectedSkillIds, skills],
  );

  const sheets = useMemo(
    () =>
      buildComposerSheets({
        mention:
          query && candidates.length
            ? { candidates: candidates.slice(0, 10), activeIndex: -1 }
            : null,
        questions: gates?.questions,
        permissions: gates?.permissions,
        queue: queue?.steers,
        scheduled: queue?.scheduled,
        notice: notice?.notice,
      }),
    [
      candidates,
      gates?.permissions,
      gates?.questions,
      notice?.notice,
      query,
      queue?.scheduled,
      queue?.steers,
    ],
  );

  useEffect(() => {
    if (contextKeyRef.current === contextKey) return;
    contextKeyRef.current = contextKey;
    resetForContext();
    operationGeneration.current += 1;
    sendingRef.current = false;
    stopInFlight.current = false;
    setSending(false);
    setStopping(false);
    setError(null);
    setTimePicker(null);
  }, [contextKey, resetForContext]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      operationGeneration.current += 1;
      sendingRef.current = false;
      stopInFlight.current = false;
    };
  }, []);

  const addAttachments = useCallback(
    async (
      picker?:
        | ChatComposerProps["onTakePhoto"]
        | ChatComposerProps["onChoosePhotos"]
        | ChatComposerProps["onChooseFiles"],
    ) => {
      if (!picker || disabled || !canSend || pickerInFlight.current) return;
      const generation = operationGeneration.current;
      pickerInFlight.current = true;
      const context = contextKeyRef.current;
      setError(null);
      try {
        const picked = await picker();
        if (
          !mounted.current ||
          generation !== operationGeneration.current ||
          context !== contextKeyRef.current ||
          !picked
        )
          return;
        if (!Array.isArray(picked) && !picked.uri)
          throw new Error("Picker returned no local file URI.");
        if (Array.isArray(picked) && picked.some((file) => !file.uri))
          throw new Error("Picker returned no local file URI.");
        const next = [
          ...attachmentsRef.current,
          ...(Array.isArray(picked) ? picked : [picked]),
        ];
        attachmentsRef.current = next;
        onAttachmentsChange?.(next);
      } catch {
        if (mounted.current && generation === operationGeneration.current)
          setError("Could not add the selected attachment. Please try again.");
      } finally {
        pickerInFlight.current = false;
      }
    },
    [canSend, disabled, onAttachmentsChange],
  );

  // Stop is an independent control, not a variant of sending. It must work
  // even when the draft is empty or the host has temporarily disabled input.
  const stop = useCallback(async () => {
    if (!onStop || stopInFlight.current) return;
    const generation = operationGeneration.current;
    stopInFlight.current = true;
    setStopping(true);
    setError(null);
    try {
      await onStop();
    } catch {
      if (mounted.current && generation === operationGeneration.current)
        setError("Could not stop the current run. Please try again.");
    } finally {
      stopInFlight.current = false;
      if (mounted.current && generation === operationGeneration.current)
        setStopping(false);
    }
  }, [onStop]);

  /** Hands the draft to `deliver`; a failure gives the draft back. */
  const submit = useCallback(
    async (
      deliver: (value: ComposerSubmission) => void | Promise<void>,
      failure: string,
    ) => {
      if (sendingRef.current) return;
      const originalDraft = draftRef.current;
      const text = originalDraft.trim();
      const currentAttachments = [...attachmentsRef.current];
      if (
        disabled ||
        !canSend ||
        missingModel ||
        (busy && !steering) ||
        pickerInFlight.current ||
        (!text && currentAttachments.length === 0)
      )
        return;
      const generation = operationGeneration.current;
      const originalSelection = selectionRef.current;
      dismissKeyboard({ revealLatest: true });
      sendingRef.current = true;
      setSending(true);
      setError(null);
      // Clear at once, as messengers do; a failed send restores the draft.
      clearQuery();
      replaceDraft("", { start: 0, end: 0 });
      // Attachments leave with the text; a failed send gives both back.
      if (currentAttachments.length) {
        attachmentsRef.current = [];
        onAttachmentsChange?.([]);
      }
      try {
        await deliver({
          text,
          skillIds: [...selectedSkillIds],
          attachments: currentAttachments,
        });
      } catch {
        if (
          mounted.current &&
          generation === operationGeneration.current &&
          (draftRef.current === "" || draftRef.current === originalDraft)
        ) {
          const restoredSelection = {
            start: Math.min(originalSelection.start, originalDraft.length),
            end: Math.min(originalSelection.end, originalDraft.length),
          };
          replaceDraft(originalDraft, restoredSelection);
          // Keep anything picked meanwhile.
          const missing = currentAttachments.filter(
            (file) =>
              !attachmentsRef.current.some((item) => item.id === file.id),
          );
          if (missing.length) {
            const next = [...missing, ...attachmentsRef.current];
            attachmentsRef.current = next;
            onAttachmentsChange?.(next);
          }
          setError(failure);
        }
      } finally {
        if (generation === operationGeneration.current)
          sendingRef.current = false;
        if (mounted.current && generation === operationGeneration.current)
          setSending(false);
      }
    },
    [
      busy,
      canSend,
      missingModel,
      clearQuery,
      disabled,
      dismissKeyboard,
      onAttachmentsChange,
      replaceDraft,
      selectedSkillIds,
      steering,
    ],
  );

  const isEditing = Boolean(editing);
  const send = useCallback(() => {
    // A prompt's bubble rises from where its text is now; a steer goes to the
    // queue above the composer instead, and an edit replaces its prompt.
    if (!steering && !isEditing)
      armPromptFlight((report) => {
        const input = inputRef.current;
        if (!input) return report(null);
        input.measureInWindow((_x, y) => report(y));
      });
    return submit(
      onSend,
      "Your message could not be sent. Your draft is still here. Please try again.",
    );
  }, [isEditing, onSend, steering, submit]);

  // Dictation arrives at the end of the draft; "Stop and send" sends it.
  const sendRef = useRef(send);
  sendRef.current = send;
  const replaceDraftRef = useRef(replaceDraft);
  replaceDraftRef.current = replaceDraft;
  const receiveVoice = voice?.receive;
  useEffect(() => {
    if (!receiveVoice) return;
    return receiveVoice((text, sendNow, recording) => {
      const next = appendDictation(
        draftRef.current,
        text,
        recording?.path,
        recording?.kind,
      );
      setError(null);
      replaceDraftRef.current(next, { start: next.length, end: next.length });
      // After the draft reached the host and the field shows it.
      if (sendNow)
        requestAnimationFrame(() => {
          if (mounted.current) void sendRef.current();
        });
    });
  }, [receiveVoice]);

  const schedule = useCallback(
    (sendAt: Date) => {
      if (!onSchedule) return;
      void submit(
        (value) => onSchedule(value, sendAt),
        "Your message could not be scheduled. Your draft is still here. Please try again.",
      );
    },
    [onSchedule, submit],
  );

  const chooseSendLater = useCallback(
    (id: string) => {
      if (id === "custom") {
        dismissKeyboard();
        setTimePicker({ kind: "draft" });
        return;
      }
      // Recomputed on selection, so "In 1 hour" counts from now.
      const option = sendLaterOptions().find((item) => item.id === id);
      if (option) schedule(option.at);
    },
    [dismissKeyboard, schedule],
  );

  const hasDraft = draft.trim().length > 0 || attachments.length > 0;
  // While the agent works a draft steers it; a send still on its way blocks.
  const canSubmit =
    !disabled && canSend && !missingModel && hasDraft && (!busy || steering);
  const sources: AttachmentSource[] = [
    ...(onTakePhoto ? (["camera"] as const) : []),
    ...(onChoosePhotos ? (["photos"] as const) : []),
    ...(onChooseFiles ? (["files"] as const) : []),
  ];
  const pickers = {
    camera: onTakePhoto,
    photos: onChoosePhotos,
    files: onChooseFiles,
  };

  return (
    <View testID={testID} pointerEvents="box-none" style={styles.root}>
      {error ? (
        <Banner
          tone="error"
          message={error}
          onDismiss={() => setError(null)}
          testID="chat-composer-error"
          style={{ marginBottom: 8 }}
        />
      ) : null}
      {voice?.notice ? (
        <Banner
          tone={voice.notice.tone === "error" ? "error" : "neutral"}
          message={voice.notice.message}
          actionLabel={voice.notice.action?.label}
          onAction={voice.notice.action?.onPress}
          onDismiss={voice.dismissNotice}
          testID="chat-composer-voice-notice"
          style={{ marginBottom: 8 }}
        />
      ) : null}
      <ComposerSheetStack
        sheets={sheets}
        gates={gates}
        queue={queue}
        onDismissNotice={notice?.onDismiss}
        onChangeTime={(message) => {
          dismissKeyboard();
          setTimePicker({ kind: "reschedule", message });
        }}
        onSelectCandidate={selectCandidate}
      />
      <ComposerDismissArea enabled={!inputScrolls}>
        <View
          collapsable={false}
          onLayout={onComposerLayout}
          style={styles.core}
        >
          <ComposerSurface>
            {editing ? (
              <View
                testID="chat-composer-editing"
                style={[styles.editing, { backgroundColor: theme.controlFill }]}
              >
                <Pencil size={18} strokeWidth={1.8} color={theme.mutedText} />
                <Text
                  numberOfLines={1}
                  style={[styles.editingLabel, { color: theme.mutedText }]}
                >
                  Editing message
                </Text>
                <IconButton
                  symbol="xmark"
                  icon={<X size={18} color={theme.mutedText} />}
                  label="Cancel editing"
                  tone="quiet"
                  onPress={editing.onCancel}
                  testID="chat-composer-cancel-edit"
                />
              </View>
            ) : null}
            {workspace ? (
              <WorkspacePicker workspace={workspace} sending={sending} />
            ) : null}
            {activeSkills.length ? (
              <SkillChips
                skills={activeSkills}
                onRemove={(skillId) =>
                  onSelectedSkillIdsChange?.(
                    selectedSkillIds.filter((id) => id !== skillId),
                  )
                }
              />
            ) : null}
            {attachments.length ? (
              <AttachmentChips
                attachments={attachments}
                onRemove={(attachmentId) => {
                  const next = attachmentsRef.current.filter(
                    (item) => item.id !== attachmentId,
                  );
                  attachmentsRef.current = next;
                  onAttachmentsChange?.(next);
                }}
              />
            ) : null}
            {voice?.clips.length ? (
              <VoiceClipRows
                clips={voice.clips}
                onRetry={voice.retry}
                onDiscard={voice.discard}
              />
            ) : null}
            <ComposerEditor
              key={`message-input-${editorKey}`}
              ref={inputRef}
              onChangeText={changeText}
              onSelectionChange={onSelectionChange}
              onContentSizeChange={({ nativeEvent }) => {
                const scrolls =
                  nativeEvent.contentSize.height > INPUT_MAX_HEIGHT;
                setInputScrolls((current) =>
                  current === scrolls ? current : scrolls,
                );
              }}
              nativeID={COMPOSER_INPUT_NATIVE_ID}
              multiline
              editable={!disabled}
              placeholder={placeholder}
              placeholderTextColor={theme.subtleText}
              accessibilityLabel="Chat message"
              testID="chat-composer-input"
              returnKeyType="default"
              blurOnSubmit={false}
              textAlignVertical="top"
              style={[styles.input, { color: theme.text }]}
            >
              {display.pieces.map((piece, index) =>
                piece.segment.kind === "text" ? (
                  piece.text
                ) : (
                  <Text
                    key={`mention:${index}`}
                    style={[
                      styles.mention,
                      {
                        color: theme.primary,
                        backgroundColor: mentionTint(theme.primary),
                      },
                    ]}
                  >
                    {piece.text}
                  </Text>
                ),
              )}
            </ComposerEditor>
            {voice?.recording ? (
              <VoiceRecordingBar
                recording={voice.recording}
                onCancel={voice.cancel}
                onFinish={voice.finish}
              />
            ) : (
              <ComposerToolbar
                sources={sources}
                attachDisabled={disabled || !canSend}
                onAttach={(source) => void addAttachments(pickers[source])}
                settings={settings}
                onSettings={onSettings}
                busy={busy}
                steering={steering}
                hasDraft={hasDraft}
                stopping={stopping}
                onStop={onStop ? () => void stop() : undefined}
                sendDisabled={!canSubmit || sending}
                missingModel={missingModel}
                onSend={() => void send()}
                schedulable={Boolean(onSchedule)}
                onSendLater={chooseSendLater}
                onDictate={voice && !disabled ? () => voice.start() : undefined}
              />
            )}
          </ComposerSurface>
        </View>
      </ComposerDismissArea>
      <SendLaterSheet
        visible={timePicker !== null}
        initial={
          timePicker?.kind === "reschedule"
            ? new Date(timePicker.message.send_at)
            : null
        }
        actionTitle={
          timePicker?.kind === "reschedule" ? "Reschedule" : "Schedule"
        }
        onClose={() => setTimePicker(null)}
        onConfirm={(sendAt) => {
          const picked = timePicker;
          setTimePicker(null);
          if (picked?.kind === "reschedule")
            void Promise.resolve(
              queue?.onReschedule(picked.message.id, sendAt),
            ).catch(() => undefined);
          else schedule(sendAt);
        }}
      />
    </View>
  );
}

/** The accent at low opacity: the background of a mention in the field. */
function mentionTint(color: string): string {
  const hex = /^#([0-9a-f]{6})$/i.exec(color)?.[1];
  if (!hex) return "transparent";
  const value = parseInt(hex, 16);
  return `rgba(${value >> 16}, ${(value >> 8) & 255}, ${value & 255}, 0.16)`;
}

const styles = StyleSheet.create({
  root: { paddingHorizontal: 12 },
  core: { paddingTop: 6 },
  // The name lines up with the editor's text below it.
  editing: {
    minHeight: 44,
    borderRadius: 22,
    borderCurve: "continuous",
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    paddingLeft: 14,
    marginBottom: 2,
  },
  editingLabel: { flex: 1, fontSize: 15 },
  input: {
    minWidth: 0,
    minHeight: 36,
    maxHeight: INPUT_MAX_HEIGHT,
    paddingHorizontal: 0,
    paddingVertical: 6,
    marginHorizontal: 12,
    marginTop: 6,
    fontSize: 17,
    lineHeight: 24,
  },
  mention: { fontWeight: "600" },
});
