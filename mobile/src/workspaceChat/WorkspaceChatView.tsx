import React from "react";
import { StyleSheet, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import {
  formatEffort,
  harnessEngineLabel,
} from "@opencuria/chat-core/harnessModels";
import { nonEmpty } from "@opencuria/chat-core/text";
import type { WorkspaceChat } from "./useWorkspaceChat";
import { FileViewerSheet } from "../tools/files/FileViewerSheet";
import { useChromeTopInset } from "../ui/chromeInset";
import { definedProps } from "../ui/definedProps";
import { Banner } from "../ui/primitives";
import { NativeModal } from "../ui/NativeModal";
import { pickDocuments, pickPhoto } from "../platform/pickers";
import {
  EMPTY_CHAT,
  type ChatControllerSnapshot,
} from "../state/chat/chatSnapshot";
import { useChatPart } from "../state/chat/useChatPart";
import type { ChatController } from "../state/chat/chatController";
import { ChatComposer } from "../components/composer/ChatComposer";
import type {
  ChatComposerProps,
  ComposerWorkspace,
} from "../components/composer/ChatComposer.types";
import type { ComposerGates } from "../components/composer/ComposerSheets.types";
import { ChatLayout } from "../components/ChatLayout";
import { ChatMessages } from "../components/messages/ChatMessages";
import type { RenderPublishedApp } from "../components/messages/ChatMessages.types";
import { ModelSheet } from "../components/ModelSheet";

/** The chat controller's part the view uses: stop, gates, fork, details. */
type ViewController = Pick<
  ChatController,
  | "stop"
  | "dismissError"
  | "fork"
  | "requestPartDetail"
  | "resolveQuestion"
  | "resolvePermission"
>;

/** What the view reads of the chat state (`useWorkspaceChat`). */
type WorkspaceChatViewState = Pick<
  WorkspaceChat,
  | "navigationReady"
  | "resolving"
  | "chat"
  | "transcript"
  | "gateAction"
  | "activeEdit"
  | "offline"
  | "draft"
  | "setComposerText"
  | "submitEdit"
  | "send"
  | "attachments"
  | "setComposerAttachments"
  | "scheduleDraft"
  | "setEditing"
  | "steering"
  | "restoreToDraft"
  | "chatUnavailable"
  | "missingModel"
  | "skills"
  | "skillIds"
  | "setSkillIds"
  | "harness"
  | "engines"
  | "mode"
  | "selectedModel"
  | "followsAgentDefault"
  | "model"
  | "effort"
  | "openSheet"
  | "searchMentions"
  | "voice"
  | "outgoing"
  | "notice"
  | "contextKey"
  | "error"
  | "setNoticeInset"
  | "offlineNoticeHidden"
  | "setOfflineNoticeHidden"
  | "refresh"
  | "setError"
  | "loading"
  | "workspaceId"
  | "activeIsSubtask"
  | "startEdit"
  | "setAttachments"
  | "openRelatedChat"
  | "openFile"
  | "navigation"
  | "ready"
  | "resolveMedia"
  | "noticeInset"
  | "sheet"
  | "setSheet"
  | "saveRename"
  | "renameText"
  | "renaming"
  | "setRenameText"
  | "closeSheet"
  | "modelsForEngine"
  | "recentModels"
  | "engineOptions"
  | "catalogError"
  | "selectModel"
  | "selectEffort"
  | "selectAgent"
  | "client"
  | "workspace"
  | "media"
  | "file"
  | "insertIntoChat"
  | "closeFile"
> & { controller: ViewController | null };

export interface WorkspaceChatViewProps {
  chat: WorkspaceChatViewState;
  /** Until its first message, a new chat may still change workspace. */
  composerWorkspace?: ComposerWorkspace | undefined;
  /** Shown in an empty chat instead of the greeting, e.g. the setup guide. */
  emptyContent?: React.ReactNode;
  /** Offline, without a chat open. */
  emptyText?: string | undefined;
  renderPublishedApp?: RenderPublishedApp | undefined;
  /** Opens the workspace desktop an agent asked the user to take over. */
  onOpenDesktop?: (() => void) | undefined;
  onPullUpAtEnd?: (() => void) | undefined;
  pullUpLabel?: string | undefined;
  /** Opens Settings on a page; the model sheet links to providers. */
  onOpenSettings?: ((path: string[]) => void) | undefined;
  /** Reconnects while offline. */
  onRetryConnection?: (() => void) | undefined;
  /** Whether a reconnect attempt runs while offline. */
  reconnecting?: boolean;
  /** Message of the offline notice. */
  offlineMessage?: string;
  /** More status banners below the header, e.g. the app companion's. */
  notices?: React.ReactNode;
  /**
   * Renders the chat's sheets (model, rename, file). False when the host
   * renders `WorkspaceChatSheets` itself, so they also open while this view
   * is not on screen (e.g. renaming from a chat list beside it).
   */
  sheets?: boolean;
  /** Changes when the session changes; resets the transcript. */
  scopeKey: string;
}

const OFFLINE_MESSAGE =
  "You’re offline. Saved chats and installed apps still open.";

type ControllerAction<T> = (controller: ViewController) => Promise<T>;

/** Runs a controller action; without an open chat it fails like a request. */
function withController<T>(
  controller: ViewController | null,
  action: ControllerAction<T>,
): Promise<T> {
  return controller
    ? action(controller)
    : Promise.reject(new Error("No chat is open."));
}

/** Pending questions and permissions of the chat on screen. */
function composerGates(chat: WorkspaceChatViewState): ComposerGates {
  const { controller, navigationReady, resolving } = chat;
  const snapshot = chat.chat;
  const gate = (id: string, action: ControllerAction<void>) =>
    chat.gateAction(id, () => withController(controller, action));
  return {
    questions: navigationReady ? snapshot.questions : EMPTY_CHAT.questions,
    permissions: navigationReady
      ? snapshot.permissions
      : EMPTY_CHAT.permissions,
    submitting: snapshot.questions.some((item) =>
      resolving.has(item.request_id),
    ),
    resolving: snapshot.permissions.some((item) =>
      resolving.has(item.request_id),
    ),
    onSubmitQuestion: (id, answers) =>
      gate(id, (open) => open.resolveQuestion(id, answers)),
    onSkipQuestion: (id) =>
      gate(id, (open) => open.resolveQuestion(id, [], true)),
    onResolvePermission: (id, response) =>
      gate(id, (open) => open.resolvePermission(id, response)),
  };
}

/** What is typed and sent: the draft, or a sent prompt being edited. */
function draftProps(chat: WorkspaceChatViewState) {
  const { activeEdit, offline } = chat;
  return {
    draft: activeEdit ? activeEdit.text : chat.draft,
    onDraftChange: (value: string) => {
      chat.setComposerText(value);
    },
    onSend: activeEdit ? chat.submitEdit : chat.send,
    attachments: activeEdit ? activeEdit.attachments : chat.attachments,
    onAttachmentsChange: chat.setComposerAttachments,
    ...definedProps({
      onSchedule: offline || activeEdit ? undefined : chat.scheduleDraft,
      editing:
        activeEdit && !activeEdit.sending
          ? {
              id: activeEdit.messageId,
              onCancel: () => {
                chat.setEditing(null);
              },
            }
          : undefined,
    }),
  };
}

/** Whether the composer can send, stop or steer right now. */
function stateProps(chat: WorkspaceChatViewState) {
  const { activeEdit, offline, navigationReady } = chat;
  // An edit restarts the chat; it never steers a running turn.
  const steering = chat.steering && !activeEdit;
  return {
    onStop: async () => {
      // Stopping drops queued messages; give them back to the draft.
      const restored = (await chat.controller?.stop()) ?? [];
      chat.restoreToDraft(restored);
    },
    busy: navigationReady && chat.chat.busy,
    steering,
    // Offline a prompt can be written, not sent.
    disabled: offline ? false : chat.chatUnavailable,
    canSend: !offline,
    missingModel: chat.missingModel,
    placeholder: steering ? "Steer the agent…" : "Ask OpenCuria",
  };
}

/** The "no model" choice of a chat stored without a model. */
const AGENT_DEFAULT = "Agent default";

/** The model the composer shows: the chosen one, else the agent default it follows. */
function modelLabel(chat: WorkspaceChatViewState): string {
  if (chat.selectedModel) return chat.selectedModel.name;
  return chat.model || (chat.followsAgentDefault ? AGENT_DEFAULT : "");
}

/** Model, skills and mentions; offline only the skills stay. */
function settingsProps(chat: WorkspaceChatViewState) {
  const online = !chat.offline;
  return {
    skills: chat.skills.map((item) => ({ id: item.id, name: item.name })),
    selectedSkillIds: chat.skillIds,
    onSelectedSkillIdsChange: chat.setSkillIds,
    ...definedProps({
      settings: online
        ? {
            harness: harnessEngineLabel(chat.harness, chat.engines),
            mode: chat.mode,
            model: modelLabel(chat),
            effort: chat.effort ? formatEffort(chat.effort) : "",
          }
        : undefined,
      onSettings: online
        ? () => {
            chat.openSheet("settings");
          }
        : undefined,
      onSearchMentions: online ? chat.searchMentions : undefined,
    }),
  };
}

/** The composer of the chat on screen with its sheets, gates and dictation. */
function WorkspaceComposer({
  chat,
  workspace,
}: {
  chat: WorkspaceChatViewState;
  workspace: ComposerWorkspace | undefined;
}): React.JSX.Element {
  const props: ChatComposerProps = {
    ...draftProps(chat),
    ...stateProps(chat),
    ...settingsProps(chat),
    ...definedProps({
      workspace,
      voice: chat.voice,
      queue: chat.outgoing,
      notice: chat.notice,
    }),
    onTakePhoto: async () => pickPhoto("camera"),
    onChoosePhotos: async () => pickPhoto("library"),
    onChooseFiles: async () => pickDocuments(),
    contextKey: chat.contextKey,
    gates: composerGates(chat),
    testID: "chat-composer",
  };
  return <ChatComposer {...props} />;
}

/** The offline notice, the chat's error and the host's notices. */
function ChatBanners({
  chat,
  offlineMessage,
  onRetryConnection,
  reconnecting,
  notices,
}: Pick<
  WorkspaceChatViewProps,
  "chat" | "onRetryConnection" | "reconnecting" | "notices"
> & { offlineMessage: string }): React.JSX.Element {
  const error = nonEmpty(chat.error) ?? nonEmpty(chat.chat.error);
  return (
    <ChromeOverlay onHeightChange={chat.setNoticeInset}>
      {chat.offline && !chat.offlineNoticeHidden ? (
        <View style={styles.notice}>
          <Banner
            tone="neutral"
            message={offlineMessage}
            actionLabel={
              reconnecting || !onRetryConnection ? undefined : "Retry"
            }
            onAction={onRetryConnection}
            onDismiss={() => {
              chat.setOfflineNoticeHidden(true);
            }}
            testID="offline-notice"
          />
        </View>
      ) : null}
      {error ? (
        <View style={styles.notice}>
          <Banner
            tone="error"
            message={error}
            actionLabel="Retry"
            onAction={() => {
              void chat.refresh();
            }}
            onDismiss={() => {
              chat.setError(null);
              chat.controller?.dismissError();
            }}
            testID="chat-error"
          />
        </View>
      ) : null}
      {notices ? <View style={styles.notice}>{notices}</View> : null}
    </ChromeOverlay>
  );
}

type TranscriptProps = Pick<
  WorkspaceChatViewProps,
  | "chat"
  | "scopeKey"
  | "emptyContent"
  | "emptyText"
  | "onPullUpAtEnd"
  | "pullUpLabel"
  | "renderPublishedApp"
  | "onOpenDesktop"
>;

/** The transcript waits for the lists and the navigation (unless it failed). */
function transcriptLoading(chat: WorkspaceChatViewState): boolean {
  if (chat.loading) return true;
  const failed = Boolean(chat.error) || Boolean(chat.chat.error);
  return chat.workspaceId !== null && !chat.navigationReady && !failed;
}

/** What the transcript's messages offer; offline only reading. */
function transcriptHandlers(chat: WorkspaceChatViewState) {
  const { offline, controller } = chat;
  return {
    // Subtasks take no prompts from the user.
    onEdit: offline || chat.activeIsSubtask ? undefined : chat.startEdit,
    onFork: offline
      ? undefined
      : async (messageId: string) => {
          await controller?.fork(messageId);
          chat.setError(null);
        },
    onOpenSubtask: (id: string) => {
      chat.setAttachments([]);
      chat.setSkillIds([]);
      chat.openRelatedChat(id);
    },
    onRequestPartDetail: (sessionId: string, partId: string) =>
      offline
        ? Promise.reject(new Error("Details need a connection."))
        : withController(controller, (open) =>
            open.requestPartDetail(sessionId, partId),
          ),
    onOpenFile: offline ? undefined : chat.openFile,
  };
}

const messagesOf = ({ messages }: ChatControllerSnapshot) => messages;

/**
 * The chat's transcript; offline it shows the copy saved on this device. It
 * reads the messages itself, so a streaming reply renders nothing else.
 */
function WorkspaceTranscript({
  chat,
  scopeKey,
  ...props
}: TranscriptProps): React.JSX.Element {
  const { navigationReady } = chat;
  const snapshot = chat.chat;
  const messages = useChatPart(chat.transcript, messagesOf);
  return (
    <ChatMessages
      key={`${scopeKey}:${String(chat.navigation?.revision ?? 0)}`}
      loading={transcriptLoading(chat)}
      messages={navigationReady ? messages : EMPTY_CHAT.messages}
      sessions={snapshot.sessions}
      todos={snapshot.todos}
      busy={navigationReady && snapshot.busy}
      disabled={!chat.ready}
      resolveMedia={chat.resolveMedia}
      mediaScopeKey={`${chat.contextKey}:${String(snapshot.connected)}:${String(chat.offline)}`}
      contentInsetTop={chat.noticeInset}
      editingMessageId={chat.activeEdit?.messageId ?? null}
      {...transcriptHandlers(chat)}
      {...props}
      testID="chat-transcript"
    />
  );
}

/**
 * The chat of a workspace: transcript, composer with its sheets, gates and
 * dictation, status banners, model choice, renaming and the file viewer.
 * OpenCuria's main screen and the app companion render exactly this.
 */
export function WorkspaceChatView({
  chat,
  composerWorkspace,
  onOpenSettings,
  onRetryConnection,
  reconnecting = false,
  offlineMessage = OFFLINE_MESSAGE,
  notices,
  sheets = true,
  ...transcript
}: WorkspaceChatViewProps): React.JSX.Element {
  return (
    <>
      <ChatLayout
        composer={
          <WorkspaceComposer chat={chat} workspace={composerWorkspace} />
        }
        overlay={
          <ChatBanners
            chat={chat}
            offlineMessage={offlineMessage}
            onRetryConnection={onRetryConnection}
            reconnecting={reconnecting}
            notices={notices}
          />
        }
      >
        <WorkspaceTranscript chat={chat} {...transcript} />
      </ChatLayout>

      {sheets ? (
        <WorkspaceChatSheets chat={chat} onOpenSettings={onOpenSettings} />
      ) : null}
    </>
  );
}

/** Renaming the chat on screen. */
function RenameSheet({
  chat,
}: {
  chat: WorkspaceChatViewState;
}): React.JSX.Element {
  const save = () => {
    void chat.saveRename();
  };
  return (
    <NativeModal
      visible={chat.sheet === "rename"}
      onClose={() => {
        chat.setSheet(null);
      }}
      title="Rename conversation"
      testID="rename-session-sheet"
      primaryAction={{
        title: "Save",
        onPress: save,
        disabled: !chat.renameText.trim(),
        busy: chat.renaming,
        testID: "rename-save",
      }}
      form={{
        sections: [
          {
            id: "rename",
            rows: [
              {
                kind: "text",
                id: "rename-title",
                label: "Name",
                value: chat.renameText,
                onChange: chat.setRenameText,
                autoFocus: true,
                onSubmit: save,
              },
            ],
          },
        ],
      }}
    />
  );
}

type SheetProps = Pick<WorkspaceChatViewProps, "chat" | "onOpenSettings">;

/** Engine, mode, model and effort of the composer. */
function ChatModelSheet({
  chat,
  onOpenSettings,
}: SheetProps): React.JSX.Element {
  const engine = harnessEngineLabel(chat.harness, chat.engines);
  return (
    <ModelSheet
      visible={chat.sheet === "settings"}
      onClose={() => {
        chat.closeSheet("settings");
      }}
      models={chat.modelsForEngine}
      recentModelIds={chat.recentModels.map((entry) => entry.id)}
      model={chat.model}
      effort={chat.effort}
      defaultOption={chat.followsAgentDefault ? AGENT_DEFAULT : undefined}
      engines={chat.engineOptions}
      engine={chat.harness}
      mode={chat.mode}
      unavailableMessage={
        chat.catalogError ??
        `${engine} models unavailable. Check the provider account in Settings.`
      }
      onUnavailablePress={
        onOpenSettings
          ? () => {
              onOpenSettings(["providers"]);
            }
          : undefined
      }
      onModelChange={chat.selectModel}
      onEffortChange={chat.selectEffort}
      onAgentChange={chat.selectAgent}
    />
  );
}

/**
 * The chat's sheets: model choice, renaming and the file viewer. Part of
 * `WorkspaceChatView`, or rendered by a host that shows other pages beside it.
 */
export function WorkspaceChatSheets({
  chat,
  onOpenSettings,
}: SheetProps): React.JSX.Element {
  const insets = useSafeAreaInsets();
  const { client, workspace } = chat;
  return (
    <>
      <ChatModelSheet chat={chat} onOpenSettings={onOpenSettings} />
      <RenameSheet chat={chat} />
      {client && workspace && chat.sheet === "file" ? (
        <FileViewerSheet
          key={chat.contextKey}
          client={client}
          workspaceId={workspace.id}
          media={chat.media}
          file={chat.file}
          bottomInset={insets.bottom}
          onInsertIntoChat={chat.insertIntoChat}
          onClose={chat.closeFile}
        />
      ) : null}
    </>
  );
}

/**
 * Status banners float just below the translucent header; the transcript pads
 * its first message by their measured height so nothing stays hidden.
 */
function ChromeOverlay({
  children,
  onHeightChange,
}: React.PropsWithChildren<{
  onHeightChange: (height: number) => void;
}>): React.JSX.Element {
  const top = useChromeTopInset();
  return (
    <View
      pointerEvents="box-none"
      onLayout={(event) => {
        onHeightChange(event.nativeEvent.layout.height);
      }}
      style={[styles.overlay, { top }]}
    >
      {children}
    </View>
  );
}

const styles = StyleSheet.create({
  notice: { paddingHorizontal: 12, paddingTop: 7 },
  overlay: { position: "absolute", left: 0, right: 0, zIndex: 3 },
});
