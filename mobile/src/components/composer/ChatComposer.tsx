import React, { useCallback, useMemo } from "react";
import { Pencil, X } from "lucide-react-native";
import { StyleSheet, Text, View, type TextInput } from "react-native";
import { buildComposerSheets } from "@opencuria/chat-core/composerSheets";
import type { ComposerAttachment } from "../../platform/pickers";
import { Banner } from "../../ui/primitives";
import { IconButton } from "../../ui/controls";
import { ComposerSurface } from "../../ui/ComposerSurface";
import { ComposerEditor } from "./ComposerEditor";
import { armPromptFlight } from "../PromptFlight";
import { ComposerSheetStack } from "./ComposerSheets";
import type { ChatComposerProps, ComposerSkill } from "./ChatComposer.types";
import { SendLaterSheet } from "./SendLaterSheet";
import { INPUT_MAX_HEIGHT, useComposerEditor } from "./useComposerEditor";
import {
  useAttachmentList,
  useAttachmentPicking,
  useComposerOperations,
  useContextReset,
  useDictation,
  useSendLater,
  useStopRun,
  useSubmit,
  type AttachmentList,
  type SubmitDeps,
  type TimePicker,
} from "./useComposerActions";
import { AttachmentChips, SkillChips } from "./ComposerChips";
import {
  ComposerToolbar,
  WorkspacePicker,
  type AttachmentSource,
} from "./ComposerControls";
import { VoiceClipRows, VoiceRecordingBar } from "./ComposerVoice";
import {
  COMPOSER_INPUT_NATIVE_ID,
  ComposerDismissArea,
  useChatLayout,
} from "../ChatLayout";
import { useTheme } from "../../ui/theme";

const NO_SKILLS: string[] = [];
const NO_SKILL_LIST: ComposerSkill[] = [];
const NO_ATTACHMENTS: ComposerAttachment[] = [];

/** The send error and the dictation notice above the composer. */
function ComposerBanners({
  error,
  onDismissError,
  voice,
}: {
  error: string | null;
  onDismissError: () => void;
  voice: ChatComposerProps["voice"];
}): React.JSX.Element {
  const notice = voice?.notice;
  return (
    <>
      {error ? (
        <Banner
          tone="error"
          message={error}
          onDismiss={onDismissError}
          testID="chat-composer-error"
          style={{ marginBottom: 8 }}
        />
      ) : null}
      {notice ? (
        <Banner
          tone={notice.tone === "error" ? "error" : "neutral"}
          message={notice.message}
          actionLabel={notice.action?.label}
          onAction={notice.action?.onPress}
          onDismiss={voice.dismissNotice}
          testID="chat-composer-voice-notice"
          style={{ marginBottom: 8 }}
        />
      ) : null}
    </>
  );
}

/** "Editing message" with a cancel button, above the field. */
function EditingBanner({
  onCancel,
}: {
  onCancel: () => void;
}): React.JSX.Element {
  const { theme } = useTheme();
  return (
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
        onPress={onCancel}
        testID="chat-composer-cancel-edit"
      />
    </View>
  );
}

type ComposerEditorState = Omit<
  ReturnType<typeof useComposerEditor>,
  "inputRef"
>;

/** The native field: file mentions show by name on a tinted chip. */
function ComposerField({
  inputRef,
  editor,
  disabled,
  placeholder,
}: {
  inputRef: React.RefObject<TextInput | null>;
  editor: ComposerEditorState;
  disabled: boolean;
  placeholder: string;
}): React.JSX.Element {
  const { theme } = useTheme();
  const { setInputScrolls } = editor;
  return (
    <ComposerEditor
      key={`message-input-${String(editor.editorKey)}`}
      ref={inputRef}
      onChangeText={editor.changeText}
      onSelectionChange={editor.onSelectionChange}
      onContentSizeChange={({ nativeEvent }) => {
        const scrolls = nativeEvent.contentSize.height > INPUT_MAX_HEIGHT;
        setInputScrolls((shown) => (shown === scrolls ? shown : scrolls));
      }}
      nativeID={COMPOSER_INPUT_NATIVE_ID}
      multiline
      editable={!disabled}
      placeholder={placeholder}
      placeholderTextColor={theme.subtleText}
      accessibilityLabel="Chat message"
      testID="chat-composer-input"
      returnKeyType="default"
      submitBehavior="newline"
      textAlignVertical="top"
      style={[styles.input, { color: theme.text }]}
    >
      {editor.display.pieces.map((piece, index) =>
        piece.segment.kind === "text" ? (
          piece.text
        ) : (
          <Text
            key={`mention:${String(index)}`}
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
  );
}

/** Chips of the active skills, attachments and voice clips. */
function ComposerExtras({
  composer,
  attachments,
}: {
  composer: ChatComposerProps;
  attachments: AttachmentList;
}): React.JSX.Element {
  const { skills = [], selectedSkillIds = [], voice } = composer;
  const activeSkills = useMemo(
    () =>
      selectedSkillIds.map(
        (id) => skills.find((item) => item.id === id) ?? { id, name: id },
      ),
    [selectedSkillIds, skills],
  );
  return (
    <>
      {activeSkills.length ? (
        <SkillChips
          skills={activeSkills}
          onRemove={(skillId) =>
            composer.onSelectedSkillIdsChange?.(
              selectedSkillIds.filter((id) => id !== skillId),
            )
          }
        />
      ) : null}
      {composer.attachments?.length ? (
        <AttachmentChips
          attachments={composer.attachments}
          onRemove={(attachmentId) => {
            attachments.setAttachments(
              attachments.attachmentsRef.current.filter(
                (item) => item.id !== attachmentId,
              ),
            );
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
    </>
  );
}

/** The sheets above the composer: mentions, gates, queue and notice. */
function useComposerSheets(
  props: ChatComposerProps,
  editor: Pick<ComposerEditorState, "query" | "candidates">,
) {
  const { query, candidates } = editor;
  const { gates, queue, notice } = props;
  return useMemo(() => {
    const mention =
      query && candidates.length
        ? { candidates: candidates.slice(0, 10), activeIndex: -1 }
        : null;
    return buildComposerSheets({
      mention,
      ...gateSheets(gates),
      ...queueSheets(queue),
      notice: notice?.notice ?? null,
    });
  }, [candidates, gates, notice, query, queue]);
}

/** Open questions and permissions, for the sheet stack. */
function gateSheets(gates: ChatComposerProps["gates"]) {
  return {
    questions: gates?.questions ?? [],
    permissions: gates?.permissions ?? [],
  };
}

/** Queued steers and scheduled messages, for the sheet stack. */
function queueSheets(queue: ChatComposerProps["queue"]) {
  return { queue: queue?.steers ?? [], scheduled: queue?.scheduled ?? [] };
}

/** The time picker of "Send later" and of rescheduling a queued message. */
function ComposerTimePicker({
  picker,
  onClose,
  onSchedule,
  onReschedule,
}: {
  picker: TimePicker;
  onClose: () => void;
  onSchedule: (sendAt: Date) => void;
  onReschedule: ((messageId: string, sendAt: Date) => unknown) | undefined;
}): React.JSX.Element {
  const rescheduling = picker?.kind === "reschedule" ? picker.message : null;
  return (
    <SendLaterSheet
      visible={picker !== null}
      initial={rescheduling ? new Date(rescheduling.send_at) : null}
      actionTitle={rescheduling ? "Reschedule" : "Schedule"}
      onClose={onClose}
      onConfirm={(sendAt) => {
        onClose();
        if (rescheduling)
          void Promise.resolve(onReschedule?.(rescheduling.id, sendAt)).catch(
            () => undefined,
          );
        else onSchedule(sendAt);
      }}
    />
  );
}

/** Sending and scheduling, with their failure messages. */
function useComposerSubmits(
  props: ChatComposerProps,
  deps: Omit<SubmitDeps, "state" | "setSkillIds"> & {
    inputRef: React.RefObject<TextInput | null>;
  },
) {
  const { editing, onSend, onSchedule, onSelectedSkillIdsChange } = props;
  const flags = composerFlags(props);
  const { steering } = flags;
  const submit = useSubmit({
    ...deps,
    setSkillIds: (ids) => onSelectedSkillIdsChange?.(ids),
    state: { ...flags, selectedSkillIds: props.selectedSkillIds ?? NO_SKILLS },
  });
  const { inputRef } = deps;
  const editingMessage = Boolean(editing);
  const send = useCallback(() => {
    // A prompt's bubble rises from where its text is now; a steer goes to the
    // queue above the composer instead, and an edit replaces its prompt.
    if (!steering && !editingMessage)
      armPromptFlight((report) => {
        if (!inputRef.current) {
          report(null);
          return;
        }
        inputRef.current.measureInWindow((_x, y) => {
          report(y);
        });
      });
    return submit(
      onSend,
      "Your message could not be sent. Your draft is still here. Please try again.",
    );
  }, [editingMessage, inputRef, onSend, steering, submit]);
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
  return { send, schedule };
}

/** Pickers by source, for the sources the host offers. */
function attachmentSources(props: ChatComposerProps) {
  const pickers = {
    camera: props.onTakePhoto,
    photos: props.onChoosePhotos,
    files: props.onChooseFiles,
  };
  const sources = (Object.keys(pickers) as AttachmentSource[]).filter(
    (source) => pickers[source],
  );
  return { pickers, sources };
}

/** The composer's editor, operations and the actions of its controls. */
function useChatComposer(props: ChatComposerProps) {
  const { dismissKeyboard } = useChatLayout();
  const operations = useComposerOperations(props.contextKey);
  const { setError, setTimePicker } = operations;
  const { inputRef, ...editor } = useComposerEditor({
    ...props,
    skills: props.skills ?? NO_SKILL_LIST,
    selectedSkillIds: props.selectedSkillIds ?? NO_SKILLS,
    editingId: props.editing?.id,
    clearError: () => {
      setError(null);
    },
    onParentDraft: operations.disown,
  });
  useContextReset(props.contextKey, operations, editor.resetForContext);
  const attachments = useAttachmentList(
    props.attachments ?? NO_ATTACHMENTS,
    props.onAttachmentsChange,
  );
  const pick = useAttachmentPicking({
    operations,
    attachments,
    enabled: canAttach(composerFlags(props)),
  });
  const stop = useStopRun(operations, props.onStop);
  const { send, schedule } = useComposerSubmits(props, {
    operations,
    attachments,
    model: editor.model,
    replaceDraft: editor.replaceDraft,
    clearQuery: editor.clearQuery,
    dismissKeyboard,
    inputRef,
  });
  useDictation({
    receive: props.voice?.receive,
    model: editor.model,
    replaceDraft: editor.replaceDraft,
    send,
    operations,
  });
  const sendLater = useSendLater({ schedule, dismissKeyboard, setTimePicker });
  const sheets = useComposerSheets(props, editor);
  return {
    inputRef,
    editor,
    operations,
    attachments,
    pick,
    stop,
    send,
    schedule,
    sendLater,
    sheets,
    dismissKeyboard,
  };
}

/** The composer's switches with their defaults. */
function composerFlags(props: ChatComposerProps) {
  return {
    busy: props.busy ?? false,
    steering: props.steering ?? false,
    disabled: props.disabled ?? false,
    canSend: props.canSend ?? true,
    missingModel: props.missingModel ?? false,
  };
}

type ComposerFlags = ReturnType<typeof composerFlags>;

/** Whether the draft can go now: while the agent works a draft steers it. */
function submittable(flags: ComposerFlags, hasDraft: boolean): boolean {
  if (flags.disabled || !flags.canSend || flags.missingModel) return false;
  return hasDraft && (!flags.busy || flags.steering);
}

function canAttach(flags: ComposerFlags): boolean {
  return !flags.disabled && flags.canSend;
}

function hasDraftOf(props: ChatComposerProps): boolean {
  return props.draft.trim().length > 0 || (props.attachments?.length ?? 0) > 0;
}

/** The dictation start, while voice is offered and the field enabled. */
function dictation(
  voice: ChatComposerProps["voice"],
  disabled: boolean,
): (() => void) | undefined {
  if (!voice || disabled) return undefined;
  return () => {
    voice.start();
  };
}

/** The toolbar below the field, or the bar of a running voice recording. */
function ComposerBottom({
  composer,
  actions,
}: {
  composer: ChatComposerProps;
  actions: ReturnType<typeof useChatComposer>;
}): React.JSX.Element {
  const { voice } = composer;
  const flags = composerFlags(composer);
  const { operations, pick, stop, send, sendLater } = actions;
  const hasDraft = hasDraftOf(composer);
  const { pickers, sources } = attachmentSources(composer);
  if (voice?.recording)
    return (
      <VoiceRecordingBar
        recording={voice.recording}
        onCancel={voice.cancel}
        onFinish={voice.finish}
      />
    );
  return (
    <ComposerToolbar
      sources={sources}
      attachDisabled={!canAttach(flags)}
      onAttach={(source) => void pick(pickers[source])}
      settings={composer.settings}
      onSettings={composer.onSettings}
      busy={flags.busy}
      steering={flags.steering}
      hasDraft={hasDraft}
      stopping={operations.stopping}
      onStop={composer.onStop ? () => void stop() : undefined}
      sendDisabled={!submittable(flags, hasDraft) || operations.sending}
      missingModel={flags.missingModel}
      onSend={() => void send()}
      schedulable={Boolean(composer.onSchedule)}
      onSendLater={sendLater}
      onDictate={dictation(voice, flags.disabled)}
    />
  );
}

/** Editing banner, workspace, chips, the field and the controls on glass. */
function ComposerCore({
  composer,
  actions,
}: {
  composer: ChatComposerProps;
  actions: ReturnType<typeof useChatComposer>;
}): React.JSX.Element {
  const { onComposerLayout } = useChatLayout();
  const { inputRef, editor, operations, attachments } = actions;
  return (
    <ComposerDismissArea enabled={!editor.inputScrolls}>
      <View collapsable={false} onLayout={onComposerLayout} style={styles.core}>
        <ComposerSurface>
          {composer.editing ? (
            <EditingBanner onCancel={composer.editing.onCancel} />
          ) : null}
          {composer.workspace ? (
            <WorkspacePicker
              workspace={composer.workspace}
              sending={operations.sending}
            />
          ) : null}
          <ComposerExtras composer={composer} attachments={attachments} />
          <ComposerField
            inputRef={inputRef}
            editor={editor}
            disabled={composer.disabled ?? false}
            placeholder={composer.placeholder ?? "Ask OpenCuria"}
          />
          <ComposerBottom composer={composer} actions={actions} />
        </ComposerSurface>
      </View>
    </ComposerDismissArea>
  );
}

/**
 * Controlled native composer. Native editing keeps its own caret; the parent
 * receives the best synchronous selection estimate and native selection events
 * correct it. Only candidate insertion explicitly moves the caret. Network,
 * picker, context reset, and transport lifecycle are owned by the host.
 */
export function ChatComposer(props: ChatComposerProps): React.JSX.Element {
  const actions = useChatComposer(props);
  const { operations, editor, dismissKeyboard } = actions;
  const { setError, setTimePicker } = operations;
  return (
    <View
      testID={props.testID ?? "chat-composer"}
      pointerEvents="box-none"
      style={styles.root}
    >
      <ComposerBanners
        error={operations.error}
        onDismissError={() => {
          setError(null);
        }}
        voice={props.voice}
      />
      <ComposerSheetStack
        sheets={actions.sheets}
        gates={props.gates}
        queue={props.queue}
        onDismissNotice={props.notice?.onDismiss}
        onChangeTime={(message) => {
          dismissKeyboard();
          setTimePicker({ kind: "reschedule", message });
        }}
        onSelectCandidate={editor.selectCandidate}
      />
      <ComposerCore composer={props} actions={actions} />
      <ComposerTimePicker
        picker={operations.timePicker}
        onClose={() => {
          setTimePicker(null);
        }}
        onSchedule={actions.schedule}
        onReschedule={props.queue?.onReschedule}
      />
    </View>
  );
}

/** The accent at low opacity: the background of a mention in the field. */
function mentionTint(color: string): string {
  const hex = /^#([0-9a-f]{6})$/i.exec(color)?.[1];
  if (!hex) return "transparent";
  const value = parseInt(hex, 16);
  return `rgba(${String(value >> 16)}, ${String((value >> 8) & 255)}, ${String(value & 255)}, 0.16)`;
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
