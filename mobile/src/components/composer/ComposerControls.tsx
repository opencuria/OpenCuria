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

/**
 * Attachments, the model pill, Stop and the primary action: Send (hold for
 * "Send later"), the microphone while the draft is empty, or Stop.
 */
export function ComposerToolbar({
  sources,
  attachDisabled,
  onAttach,
  settings,
  onSettings,
  busy,
  steering,
  hasDraft,
  stopping,
  onStop,
  sendDisabled,
  missingModel,
  onSend,
  schedulable,
  onSendLater,
  onDictate,
}: {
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
}): React.JSX.Element {
  const { width: windowWidth } = useWindowDimensions();
  const primaryIsStop = busy && !(steering && hasDraft);
  const canDictate = Boolean(onDictate);
  const attachmentButton = sources.length ? (
    <NativeMenu
      label="Add attachment"
      testID="chat-composer-attachments"
      actions={[
        ...(sources.includes("camera")
          ? [
              {
                id: "camera",
                title: "Take a photo",
                symbol: "camera",
                disabled: attachDisabled,
              },
            ]
          : []),
        ...(sources.includes("photos")
          ? [
              {
                id: "photos",
                title: "Choose photos",
                symbol: "photo.on.rectangle",
                disabled: attachDisabled,
              },
            ]
          : []),
        ...(sources.includes("files")
          ? [
              {
                id: "files",
                title: "Choose files",
                symbol: "doc",
                disabled: attachDisabled,
              },
            ]
          : []),
      ]}
      onSelect={(id) => {
        onAttach(id as AttachmentSource);
      }}
    >
      <View pointerEvents="none">
        <ComposerActionContent icon={Plus} disabled={attachDisabled} />
      </View>
    </NativeMenu>
  ) : null;
  const settingsButton =
    settings && onSettings ? (
      <PickerPill
        value={(settings.model ?? "") || "Choose model"}
        detail={(settings.effort ?? "") || undefined}
        prefix={settings.mode === "plan" ? "Plan · " : undefined}
        // Bound the native label beside the attachment and send targets.
        maxWidth={Math.max(64, windowWidth - 186)}
        accessibilityLabel={`Chat settings: ${[
          settings.harness,
          settings.mode,
          settings.model,
          settings.effort,
        ]
          .filter(Boolean)
          .join(", ")}`}
        accessibilityHint="Choose model, effort and agent"
        onPress={onSettings}
        testID="chat-composer-settings"
      />
    ) : null;
  const stopDisabled = !onStop || stopping;
  const stopButton = (
    <ComposerAction
      label="Stop OpenCuria"
      icon={Square}
      primary={primaryIsStop}
      iconSize={primaryIsStop ? 14 : 13}
      filledIcon
      busy={!primaryIsStop && stopping}
      disabled={stopDisabled}
      onPress={() => onStop?.()}
      testID="chat-composer-stop"
    />
  );
  const canSchedule = schedulable && !sendDisabled;
  const sendAction = (showMenu?: () => void) => (
    <ComposerAction
      label="Send message"
      icon={ArrowUp}
      primary
      iconSize={22}
      disabled={sendDisabled}
      onPress={onSend}
      onLongPress={showMenu}
      accessibilityHint={
        missingModel
          ? "Choose a model first"
          : canSchedule
            ? "Hold to send later"
            : undefined
      }
      testID="chat-composer-send"
    />
  );
  const voiceButton = (primary: boolean) => (
    <ComposerAction
      label="Dictate a message"
      icon={Mic}
      primary={primary}
      iconSize={primary ? 20 : 19}
      onPress={() => onDictate?.()}
      testID="chat-composer-voice"
    />
  );
  const sendButton = primaryIsStop ? (
    stopButton
  ) : canDictate && !hasDraft ? (
    voiceButton(true)
  ) : canSchedule ? (
    <NativeContextMenu
      label="Send later"
      fitContent
      actions={[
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
      ]}
      onSelect={onSendLater}
    >
      {sendAction}
    </NativeContextMenu>
  ) : (
    sendAction()
  );
  return (
    <View style={styles.toolbar}>
      {attachmentButton}
      <View style={styles.settings}>{settingsButton}</View>
      {busy && !primaryIsStop ? stopButton : null}
      {/* While the agent works, a steer can be dictated beside Stop. */}
      {primaryIsStop && steering && canDictate ? voiceButton(false) : null}
      {sendButton}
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
