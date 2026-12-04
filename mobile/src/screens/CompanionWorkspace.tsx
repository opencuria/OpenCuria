/** The app companion's chat for the app's workspace, with Record. */
import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Platform, StyleSheet, View, useWindowDimensions } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import {
  KeyboardController,
  KeyboardEvents,
} from "react-native-keyboard-controller";
import { CircleDot, SquarePen } from "lucide-react-native";
import type { PointerMode } from "@opencuria/chat-core/visualRecording";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import { PublishedAppCard } from "../apps/PublishedAppCard";
import { useApps } from "../apps/useApps";
import { CompanionSheet } from "../apps/companion/CompanionSheet";
import { CompanionChatList } from "../apps/companion/CompanionChatList";
import { setCompanionTouchMode } from "../apps/companion/companionNative";
import { rememberCompanionChat } from "../apps/companion/companionMemory";
import { useAppSurface } from "../apps/companion/useAppSurface";
import { PointerOverlay } from "../components/PointerOverlay";
import { RecordingBar, recordingBarRegion } from "../components/RecordingBar";
import { recordingHint } from "../components/RecordingOverlay";
import {
  WorkspaceChatSheets,
  WorkspaceChatView,
} from "../workspaceChat/WorkspaceChatView";
import type { NativeMenuAction } from "../ui/NativeMenu";
import { SheetStack } from "../ui/SheetStack";
import type { SheetPage } from "../ui/SheetStack.types";
import { statusColor } from "../ui/statusColors";
import { useTheme } from "../ui/theme";
import { showToast } from "../ui/toast";
import {
  useWorkspaceChat,
  type WorkspaceChat,
} from "../workspaceChat/useWorkspaceChat";
import {
  activeRecording,
  cancelRecording,
  finishRecording,
  setRecordingMode,
  useActiveRecording,
} from "../voice/voiceRecording";
import { useSession } from "../state/session/SessionContext";
import {
  appMenu,
  useBackClose,
  useCompanionLayer,
  useMenuTriggers,
  type useCompanionSheet,
} from "../apps/companion/useCompanionChrome";

const OFFLINE_SHEETS = new Set(["chats"]);

export type SheetState = ReturnType<typeof useCompanionSheet>;
type Page = "chat" | "chats";
type Region = ReturnType<typeof recordingBarRegion>;

export interface CompanionWorkspaceProps {
  appId: string;
  appName: string;
  versionName?: string | undefined;
  account: string;
  workspaceId: string;
  initialSessionId: string | null;
  sheet: SheetState;
}

function askForSettings(): void {
  showToast({
    title: "Set this up in OpenCuria",
    message: "Close the app and open Settings in OpenCuria.",
    tone: "info",
  });
}

/** The open keyboard needs the room of the full sheet. */
function useKeyboardFullSheet(sheet: SheetState): void {
  const { setDetent, open } = sheet;
  useEffect(() => {
    if (!open) return;
    const subscription = KeyboardEvents.addListener("keyboardWillShow", () => {
      setDetent("full");
    });
    return () => {
      subscription.remove();
    };
  }, [setDetent, open]);
}

/** The chat a companion shows last opens again next time. */
function useRememberChat(
  account: string,
  appId: string,
  sessionId: string | null,
): void {
  useEffect(() => {
    if (sessionId) void rememberCompanionChat(account, appId, sessionId);
  }, [account, appId, sessionId]);
}

/** Where the companion goes in Record and how its pages and sheet react. */
interface RecordingContext {
  chat: WorkspaceChat;
  sheet: SheetState;
  region: Region;
  overApp: boolean;
  setPage: (page: Page) => void;
}

/**
 * Record: talking while using the app, then back to the chat, where the
 * text arrives in the composer. The layer switches right away when the
 * mode changes, before React renders it, so the next touch already goes
 * where the bar says.
 */
function useCompanionRecording({
  chat,
  sheet,
  region,
  overApp,
  setPage,
}: RecordingContext) {
  const recording = useActiveRecording();
  const [starting, setStarting] = useState(false);
  const start = async () => {
    if (!chat.draftScope || starting || recording || !chat.voice) return;
    setStarting(true);
    try {
      if (await chat.voice.record()) {
        setPage("chat");
        // The app takes touches while the sheet slides away.
        setCompanionTouchMode("regions", [region]);
        sheet.hide();
      }
    } finally {
      setStarting(false);
    }
  };
  const showChat = () => {
    setPage("chat");
    sheet.setDetent("half");
    sheet.show();
  };
  return {
    busy: starting || recording !== null,
    start,
    changeMode: (mode: PointerMode) => {
      if (overApp)
        setCompanionTouchMode(mode === "point" ? "all" : "regions", [region]);
      setRecordingMode(mode);
    },
    finish: () => {
      finishRecording(false);
      showChat();
    },
    cancel: () => {
      cancelRecording();
      showChat();
    },
  };
}

/**
 * Android Back follows the pages: from the chat to the chat list, from there
 * out of the sheet; with the sheet away, Point mode goes back to Use.
 */
function backAction(
  sheet: SheetState,
  page: Page,
  setPage: (page: Page) => void,
  pointing: boolean,
): (() => boolean) | null {
  if (sheet.shown)
    return page === "chat"
      ? () => {
          setPage("chats");
          return true;
        }
      : () => {
          sheet.hide();
          return true;
        };
  if (!pointing) return null;
  return () => {
    setRecordingMode("use");
    return true;
  };
}

function chatTitle(chat: WorkspaceChat): string {
  const session = chat.chat.activeSession;
  if (session)
    return (chat.activeConversation?.title ?? "") || session.title || "Chat";
  return chat.navigationReady ? "New chat" : " ";
}

/** New chat, and renaming or deleting the open chat while online. */
function chatActions(chat: WorkspaceChat): NativeMenuAction[] {
  const actions: NativeMenuAction[] = [
    {
      id: "new",
      title: "New chat",
      symbol: "square.and.pencil",
      disabled: !chat.ready,
    },
  ];
  if (chat.offline) return actions;
  if (chat.chat.activeSession)
    actions.push({
      id: "rename",
      title: "Rename chat",
      symbol: "pencil",
      disabled: chat.isTransitioning,
    });
  if (chat.activeConversation)
    actions.push({
      id: "delete",
      title: "Delete chat",
      symbol: "trash",
      destructive: true,
      disabled: chat.isTransitioning || chat.actionBusy,
    });
  return actions;
}

function runChatAction(chat: WorkspaceChat, id: string, newChat: () => void) {
  const session = chat.chat.activeSession;
  const conversation = chat.activeConversation;
  if (id === "new") newChat();
  else if (id === "rename" && session) chat.rename(session);
  else if (id === "delete" && conversation) chat.confirmDelete(conversation);
}

function listAction(chat: WorkspaceChat) {
  return (row: HarnessConversation, action: string) => {
    if (action === "rename") chat.rename(row);
    else if (action === "read") void chat.markConversation(row);
    else chat.confirmDelete(row);
  };
}

/** The workspace's chats, newest first. */
function useWorkspaceConversations(chat: WorkspaceChat, workspaceId: string) {
  return useMemo(
    () =>
      chat.conversations
        .filter((row) => row.workspace_id === workspaceId)
        .sort((a, b) => b.last_message_at.localeCompare(a.last_message_at)),
    [chat.conversations, workspaceId],
  );
}

/** The chat list page: every chat of the workspace and New chat. */
function chatsPage(
  chat: WorkspaceChat,
  conversations: HarnessConversation[],
  navigate: { newChat: () => void; setPage: (page: Page) => void },
): SheetPage {
  return {
    title: "Chats",
    subtitle: chat.workspace?.name,
    testID: "companion-chats",
    actions: [
      {
        id: "new",
        label: "New chat",
        symbol: "square.and.pencil",
        icon: SquarePen,
        disabled: !chat.ready,
        onPress: navigate.newChat,
        testID: "companion-chats-new",
      },
    ],
    children: (
      <CompanionChatList
        conversations={conversations}
        activeSessionId={chat.chat.activeSessionId}
        offline={chat.offline}
        actionsDisabled={chat.isTransitioning}
        onSelect={(row) => {
          navigate.setPage("chat");
          chat.openConversation(row);
        }}
        onAction={listAction(chat)}
      />
    ),
  };
}

/** The chat page's contents: the chat, without sheets of its own. */
function CompanionChat({
  chat,
  scopeKey,
  apps,
  savedChats,
}: {
  chat: WorkspaceChat;
  scopeKey: string;
  apps: ReturnType<typeof useApps>;
  savedChats: number;
}): React.JSX.Element {
  const { reconnecting, retry } = useSession();
  const renderPublishedApp = useCallback(
    (reference: Parameters<typeof PublishedAppCard>[0]["reference"]) => (
      <PublishedAppCard reference={reference} apps={apps} />
    ),
    [apps],
  );
  const emptyText = savedChats
    ? "Open a saved chat from the chat list."
    : "No chats of this workspace are saved on this device.";
  return (
    <WorkspaceChatView
      chat={chat}
      // The chat list renames chats too, while this page is not mounted.
      sheets={false}
      scopeKey={scopeKey}
      renderPublishedApp={renderPublishedApp}
      onOpenSettings={askForSettings}
      onRetryConnection={() => void retry()}
      reconnecting={reconnecting}
      offlineMessage="You’re offline. Saved chats of this workspace still open."
      {...(chat.offline ? { emptyText } : {})}
    />
  );
}

/** Record, red, standalone in the chat page's bar. */
function recordAction(
  chat: WorkspaceChat,
  recording: ReturnType<typeof useCompanionRecording>,
  tint: string,
): NonNullable<SheetPage["actions"]>[number] {
  return {
    id: "record",
    label: "Record",
    accessibilityHint:
      "Talk while you use the app; taps, screens and logs are recorded for the agent",
    symbol: "record.circle",
    icon: CircleDot,
    // Its one color is the recording red.
    tint,
    disabled:
      recording.busy || chat.offline || !chat.navigationReady || !chat.voice,
    standalone: true,
    onPress: () => void recording.start(),
    testID: "companion-record",
  };
}

/** Where the recording bar rests over the app and over the chat list. */
function useBarPlacement() {
  /** The bar rests at the top over the app, where apps rarely put controls. */
  const [overAppAtTop, setOverAppAtTop] = useState(true);
  /** Over the chat list it rests at the bottom, below the sheet's bar. */
  const [overSheetAtTop, setOverSheetAtTop] = useState(false);
  return { overAppAtTop, setOverAppAtTop, overSheetAtTop, setOverSheetAtTop };
}

/** The recording bar above the sheet and its scrim, wherever it shows. */
function CompanionRecordingBar({
  overApp,
  recording,
  placement,
}: {
  overApp: boolean;
  recording: ReturnType<typeof useCompanionRecording>;
  placement: ReturnType<typeof useBarPlacement>;
}): React.JSX.Element | null {
  const snapshot = useActiveRecording();
  const live = activeRecording();
  if (!snapshot || !live) return null;
  return (
    <RecordingBar
      phase={snapshot.phase}
      meter={live.meter}
      mode={snapshot.mode}
      modes={overApp}
      onModeChange={recording.changeMode}
      onCancel={recording.cancel}
      onFinish={recording.finish}
      // Over the sheet it rests at the bottom, clear of the sheet's bar.
      atTop={overApp ? placement.overAppAtTop : placement.overSheetAtTop}
      onAtTopChange={
        overApp ? placement.setOverAppAtTop : placement.setOverSheetAtTop
      }
      hint={recordingHint({ kind: "app", pointable: true })}
    />
  );
}

/** The chat, the recording and the sheet's page of a companion. */
function useCompanionState(props: CompanionWorkspaceProps) {
  const { appId, appName, versionName, account, workspaceId, sheet } = props;
  const [page, setPage] = useState<Page>("chat");
  const chat = useWorkspaceChat({
    workspaceId,
    initialSessionId: props.initialSessionId,
    offlineSheets: OFFLINE_SHEETS,
    onOpenSettings: askForSettings,
    overApp: true,
  });
  // One recording at a time, from Record or the composer's microphone.
  const snapshot = useActiveRecording();
  const pointing = snapshot?.mode === "point";
  // The app is the surface a recording shows while the sheet is away.
  useAppSurface(snapshot !== null && !sheet.open, {
    app_id: appId,
    name: appName,
    ...(versionName ? { version: versionName } : {}),
    platform: Platform.OS === "ios" ? "ios" : "android",
  });
  useRememberChat(account, appId, chat.chat.activeSessionId);
  useKeyboardFullSheet(sheet);
  const placement = useBarPlacement();
  const region = recordingBarRegion(
    useWindowDimensions(),
    useSafeAreaInsets(),
    placement.overAppAtTop,
  );
  // While a recording runs, the bar takes over wherever the composer is out
  // of sight: over the app once the sheet leaves, and over the chat list.
  const overApp = snapshot !== null && !sheet.open;
  const recording = useCompanionRecording({
    chat,
    sheet,
    region,
    overApp,
    setPage,
  });
  useCompanionLayer(
    sheet.shown && !overApp,
    snapshot ? { mode: snapshot.mode, region } : null,
  );
  useBackClose(backAction(sheet, page, setPage, pointing));
  return {
    page,
    setPage,
    chat,
    recording,
    placement,
    overApp,
    pointing,
    barShown: overApp || (snapshot !== null && page === "chats"),
  };
}

type CompanionState = ReturnType<typeof useCompanionState>;

/** The chat page: title, Record, the app menu and the chat. */
function chatPage(
  props: CompanionWorkspaceProps,
  state: CompanionState,
  view: {
    menu: { triggers: ReturnType<typeof useMenuTriggers>; newChat: () => void };
    tint: string;
    apps: ReturnType<typeof useApps>;
    savedChats: number;
  },
): SheetPage {
  const { chat, recording } = state;
  const { triggers, newChat } = view.menu;
  return {
    title: chatTitle(chat),
    subtitle: [props.appName, chat.workspace?.name].filter(Boolean).join(" · "),
    testID: "companion-chat",
    actions: [recordAction(chat, recording, view.tint)],
    menu: appMenu({
      triggers: triggers.value,
      onTriggers: triggers.set,
      chatActions: chatActions(chat),
      onChatAction: (id) => {
        runChatAction(chat, id, newChat);
      },
      onReload: props.sheet.hide,
    }),
    children: (
      <CompanionChat
        chat={chat}
        scopeKey={`${props.account}:${props.workspaceId}`}
        apps={view.apps}
        savedChats={view.savedChats}
      />
    ),
  };
}

/** The companion's workspace chat over an open app. */
export function CompanionWorkspace(
  props: CompanionWorkspaceProps,
): React.JSX.Element {
  const { sheet } = props;
  const { theme } = useTheme();
  const triggers = useMenuTriggers();
  const state = useCompanionState(props);
  const { chat, page, setPage, overApp } = state;
  const apps = useApps(chat.client, props.account, undefined, {
    offline: chat.offline,
  });
  const conversations = useWorkspaceConversations(chat, props.workspaceId);
  const newChat = () => {
    setPage("chat");
    chat.newChat();
  };
  const detail = chatPage(props, state, {
    menu: { triggers, newChat },
    tint: statusColor("critical", theme),
    apps,
    savedChats: conversations.length,
  });
  return (
    <View style={StyleSheet.absoluteFill} pointerEvents="box-none">
      {overApp && state.pointing ? (
        <PointerOverlay testID="companion-pointer-overlay" />
      ) : null}
      <CompanionSheet
        open={sheet.open}
        detent={sheet.detent}
        onDetentChange={sheet.dragged}
        onDismiss={sheet.hide}
        onHidden={sheet.hidden}
        barHeight={sheet.barHeight}
        testID="companion-sheet"
      >
        <SheetStack
          root={chatsPage(chat, conversations, { newChat, setPage })}
          detail={detail}
          detailShown={page === "chat"}
          onDetailShownChange={(shown) => {
            if (!shown)
              void KeyboardController.dismiss().catch(() => undefined);
            setPage(shown ? "chat" : "chats");
          }}
          onBarHeight={sheet.setBarHeight}
        />
      </CompanionSheet>
      {state.barShown ? (
        <CompanionRecordingBar
          overApp={overApp}
          recording={state.recording}
          placement={state.placement}
        />
      ) : null}
      <WorkspaceChatSheets chat={chat} onOpenSettings={askForSettings} />
    </View>
  );
}
