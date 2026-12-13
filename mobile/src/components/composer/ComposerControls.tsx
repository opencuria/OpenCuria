import React from "react";
import { ArrowUp, Mic, Plus, Square } from "lucide-react-native";
import { StyleSheet, View, useWindowDimensions } from "react-native";
import { sendLaterOptions } from "@opencuria/chat-core/sendLater";
import { ComposerAction, ComposerActionContent } from "../../ui/ComposerAction";
import { NativeContextMenu } from "../../ui/ContextMenu";
import { NativeMenu } from "../../ui/NativeMenu";
import { PickerPill } from "../../ui/PickerPill";
import type {
  ComposerSettingsSummary,
  ComposerWorkspace,
} from "./ChatComposer.types";

/** Native symbols of the "Send later" presets. */
const SEND_LATER_SYMBOLS: Record<string, string> = {
  "in-1-hour": "clock",
  tomorrow: "sunrise",
  monday: "calendar",
};

export type AttachmentSource = "camera" | "photos" | "files";

/** The workspace a new chat goes to; locked while its prompt is on its way. */
export function WorkspacePicker({
  workspace,
  sending,
}: {
  workspace: ComposerWorkspace;
  sending: boolean;
}): React.JSX.Element {
  const { width: windowWidth } = useWindowDimensions();
  return (
    <View style={styles.workspace}>
      <PickerPill
        value={workspace.name}
        maxWidth={Math.max(64, windowWidth - 88)}
        accessibilityLabel={`Workspace: ${workspace.name}`}
        menu={{
          title: "Workspace",
          // A prompt on its way stays with the workspace it was sent to.
          actions: sending
            ? workspace.actions.map((action) => ({ ...action, disabled: true }))
            : workspace.actions,
          onSelect: workspace.onSelect,
        }}
        testID="chat-composer-workspace"
      />
    </View>
  );
}

const ATTACHMENT_ACTIONS: {
  id: AttachmentSource;
  title: string;
  symbol: string;
}[] = [
  { id: "camera", title: "Take a photo", symbol: "camera" },
  { id: "photos", title: "Choose photos", symbol: "photo.on.rectangle" },
  { id: "files", title: "Choose files", symbol: "doc" },
];

/** The pickers the host offers; none hides the menu. */
function AttachmentMenu({
  sources,
  disabled,
  onAttach,
}: {
  sources: AttachmentSource[];
  disabled: boolean;
  onAttach: (source: AttachmentSource) => void;
}): React.JSX.Element | null {
  if (!sources.length) return null;
  return (
    <NativeMenu
      label="Add attachment"
      testID="chat-composer-attachments"
      actions={ATTACHMENT_ACTIONS.filter((action) =>
        sources.includes(action.id),
      ).map((action) => ({ ...action, disabled }))}
      onSelect={(id) => {
        onAttach(id as AttachmentSource);
      }}
    >
      <View pointerEvents="none">
        <ComposerActionContent icon={Plus} disabled={disabled} />
      </View>
    </NativeMenu>
  );
}

/** The chat's agent, model and effort; tap to change them. */
function SettingsPill({
  settings,
  onSettings,
}: {
  settings: ComposerSettingsSummary | undefined;
  onSettings: (() => void) | undefined;
}): React.JSX.Element | null {
  const { width: windowWidth } = useWindowDimensions();
  if (!settings || !onSettings) return null;
  const summary = [
    settings.harness,
    settings.mode,
    settings.model,
    settings.effort,
  ]
    .filter(Boolean)
    .join(", ");
  return (
    <PickerPill
      value={(settings.model ?? "") || "Choose model"}
      detail={(settings.effort ?? "") || undefined}
      prefix={settings.mode === "plan" ? "Plan · " : undefined}
      // Bound the native label beside the attachment and send targets.
      maxWidth={Math.max(64, windowWidth - 186)}
      accessibilityLabel={`Chat settings: ${summary}`}
      accessibilityHint="Choose model, effort and agent"
      onPress={onSettings}
      testID="chat-composer-settings"
    />
  );
}

function StopButton({
  primary,
  stopping,
  onStop,
}: {
  primary: boolean;
  stopping: boolean;
  onStop: (() => void) | undefined;
}): React.JSX.Element {
  return (
    <ComposerAction
      label="Stop OpenCuria"
      icon={Square}
      primary={primary}
      iconSize={primary ? 14 : 13}
      filledIcon
      busy={!primary && stopping}
      disabled={!onStop || stopping}
      onPress={() => onStop?.()}
      testID="chat-composer-stop"
    />
  );
}

function VoiceButton({
  primary,
  onDictate,
}: {
  primary: boolean;
  onDictate: (() => void) | undefined;
}): React.JSX.Element {
  return (
    <ComposerAction
      label="Dictate a message"
      icon={Mic}
      primary={primary}
      iconSize={primary ? 20 : 19}
      onPress={() => onDictate?.()}
      testID="chat-composer-voice"
    />
  );
}

const SEND_LATER_ACTIONS = () => [
  ...sendLaterOptions().map((option) => ({
    id: option.id,
    title:
      option.id === "in-1-hour"
        ? option.label
        : `${option.label}, ${option.detail}`,
    symbol: SEND_LATER_SYMBOLS[option.id],
  })),
  {
    id: "custom",
    title: "Choose date & time…",
    symbol: "calendar.badge.clock",
  },
];

/** Send; holding it offers "Send later" while sending is possible. */
function SendButton({
  disabled,
  missingModel,
  schedulable,
  onSend,
  onSendLater,
}: {
  disabled: boolean;
  missingModel: boolean;
  schedulable: boolean;
  onSend: () => void;
  onSendLater: (id: string) => void;
}): React.JSX.Element {
  const canSchedule = schedulable && !disabled;
  const hint = missingModel
    ? "Choose a model first"
    : canSchedule
      ? "Hold to send later"
      : undefined;
  const sendAction = (showMenu?: () => void) => (
    <ComposerAction
      label="Send message"
      icon={ArrowUp}
      primary
      iconSize={22}
      disabled={disabled}
      onPress={onSend}
      onLongPress={showMenu}
      accessibilityHint={hint}
      testID="chat-composer-send"
    />
  );
  if (!canSchedule) return sendAction();
  return (
    <NativeContextMenu
      label="Send later"
      fitContent
      actions={SEND_LATER_ACTIONS()}
      onSelect={onSendLater}
    >
      {sendAction}
    </NativeContextMenu>
  );
}

interface ComposerToolbarProps {
  /** Pickers the host offers; none hides the attachment menu. */
  sources: AttachmentSource[];
  attachDisabled: boolean;
  onAttach: (source: AttachmentSource) => void;
  settings?: ComposerSettingsSummary | undefined;
  onSettings?: (() => void) | undefined;
  busy: boolean;
  steering: boolean;
  hasDraft: boolean;
  stopping: boolean;
  onStop?: (() => void) | undefined;
  sendDisabled: boolean;
  missingModel: boolean;
  onSend: () => void;
  /** Holding Send offers "Send later" while sending is possible. */
  schedulable: boolean;
  onSendLater: (id: string) => void;
  /** Dictation; undefined hides the microphone. */
  onDictate?: (() => void) | undefined;
}

/** Stop while the agent works, the microphone for an empty draft, else Send. */
function PrimaryAction(
  props: ComposerToolbarProps & { primaryIsStop: boolean },
): React.JSX.Element {
  if (props.primaryIsStop)
    return (
      <StopButton primary stopping={props.stopping} onStop={props.onStop} />
    );
  if (props.onDictate && !props.hasDraft)
    return <VoiceButton primary onDictate={props.onDictate} />;
  return (
    <SendButton
      disabled={props.sendDisabled}
      missingModel={props.missingModel}
      schedulable={props.schedulable}
      onSend={props.onSend}
      onSendLater={props.onSendLater}
    />
  );
}

/**
 * Attachments, the model pill, Stop and the primary action: Send (hold for
 * "Send later"), the microphone while the draft is empty, or Stop.
 */
export function ComposerToolbar(
  props: ComposerToolbarProps,
): React.JSX.Element {
  const { busy, steering, hasDraft, onDictate } = props;
  const primaryIsStop = busy && !(steering && hasDraft);
  return (
    <View style={styles.toolbar}>
      <AttachmentMenu
        sources={props.sources}
        disabled={props.attachDisabled}
        onAttach={props.onAttach}
      />
      <View style={styles.settings}>
        <SettingsPill settings={props.settings} onSettings={props.onSettings} />
      </View>
      {busy && !primaryIsStop ? (
        <StopButton
          primary={false}
          stopping={props.stopping}
          onStop={props.onStop}
        />
      ) : null}
      {/* While the agent works, a steer can be dictated beside Stop. */}
      {primaryIsStop && steering && onDictate ? (
        <VoiceButton primary={false} onDictate={onDictate} />
      ) : null}
      <PrimaryAction {...props} primaryIsStop={primaryIsStop} />
    </View>
  );
}

const styles = StyleSheet.create({
  // The name lines up with the editor's text below it.
  workspace: { flexDirection: "row", marginHorizontal: 8, marginBottom: -6 },
  toolbar: {
    minHeight: 44,
    flexDirection: "row",
    alignItems: "center",
    gap: 4,
  },
  settings: { flex: 1, flexDirection: "row", minWidth: 0 },
});
