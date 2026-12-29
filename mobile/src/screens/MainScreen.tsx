import React, { useMemo, useState } from "react";
import { ActivityIndicator, StyleSheet, View } from "react-native";
import { KeyboardController } from "react-native-keyboard-controller";
import { isModelProviderConnected } from "@opencuria/chat-core/workspaceSetup";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { AuthUser, Organization } from "@opencuria/client/types/account";
import { WorkspaceChatView } from "../workspaceChat/WorkspaceChatView";
import { Drawer } from "../ui/Drawer";
import { WorkspaceSidebar } from "../components/WorkspaceSidebar";
import { useTheme } from "../ui/theme";
import { useSession } from "../state/session/SessionContext";
import { useNotifications } from "../notifications/NotificationContext";
import { WorkspaceToolsSheet } from "../tools/WorkspaceToolsSheet";
import { WorkspacesSheet } from "../workspaces/WorkspacesSheet";
import { WorkspaceSetupGuide } from "../workspaces/WorkspaceSetupGuide";
import { ScheduledTaskSheet } from "../scheduledTasks/ScheduledTaskSheet";
import { ScheduledTasksSheet } from "../scheduledTasks/ScheduledTasksSheet";
import { activeTaskCount } from "../scheduledTasks/scheduledTaskPresentation";
import { useScheduledTasks } from "../scheduledTasks/useScheduledTasks";
import { AppsSheet } from "../apps/AppsSheet";
import { pendingAppCount } from "../apps/appPresentation";
import { useApps } from "../apps/useApps";
import {
  isOrganizationAdmin,
  profileInitials,
  profileName,
} from "../settings/profile";
import { useSavedChatCleanup } from "../offline/useSavedChatCleanup";
import { SettingsScreen } from "../settings/SettingsScreen";
import {
  useWorkspaceChat,
  type WorkspaceChat,
} from "../workspaceChat/useWorkspaceChat";
import { definedProps } from "../ui/definedProps";
import { useStableHandlers } from "../ui/useStableHandlers";
import {
  chatMenuActions,
  conversationRowAction,
  runChatMenuAction,
} from "./chatMenu";
import { usePublishedAppRenderer } from "./publishedAppRenderer";
import {
  newChatWorkspace,
  toolsAvailable,
  useAgentCatalog,
  useClientResources,
  useMainActions,
  useNotificationNavigation,
  useViewedNotification,
  useWidgetAppsRequest,
} from "./mainScreenState";

/**
 * Sheets that stay open offline; every other sheet needs the server. The
 * tools show what they had, e.g. a terminal's output, and reconnect themselves.
 */
const OFFLINE_SHEETS = new Set(["drawer", "apps", "tools"]);

type Apps = ReturnType<typeof useApps>;
type Schedules = ReturnType<typeof useScheduledTasks>;

/** Scheduled tasks of the signed-in account and organization; none offline. */
function useMainSchedules() {
  const { client, session, offline } = useSession();
  return useScheduledTasks(
    offline ? null : client,
    `${client?.api.baseUrl ?? ""}:${session?.organizationId ?? ""}`,
  );
}

/** Settings opens on a page next (e.g. to set up voice input); closes are counted. */
function useSettingsPath() {
  const [path, setPath] = useState<string[]>([]);
  /** The setup guide re-checks after each close. */
  const [closed, setClosed] = useState(0);
  return {
    path,
    closed,
    setPath,
    onClosed: () => {
      setPath([]);
      setClosed((count) => count + 1);
    },
  };
}

/** The Settings path and how to open Settings on a page. */
type SettingsRequests = ReturnType<typeof useSettingsPath> & {
  open: (path: string[]) => void;
};

/**
 * The workspace chat, wired to notifications, schedules and Settings. When
 * the chat asks for Settings (e.g. to set up voice input), the page is
 * recorded and Settings opens once per request.
 */
function useMainChat(
  schedules: Schedules,
  setSettingsPath: (path: string[]) => void,
) {
  const notifications = useNotifications();
  const [retries, setRetries] = useState(0);
  const [settingsRequests, setSettingsRequests] = useState(0);
  // Options are read when called, so the callbacks may use later bindings.
  const chat = useWorkspaceChat({
    offlineSheets: OFFLINE_SHEETS,
    navigationBlocked: Boolean(notifications.state.target),
    onRetryNavigation: () => {
      setRetries((revision) => revision + 1);
    },
    onNavigationRequest: (request) => {
      if (!request.notificationTarget)
        notifications.controller?.consumeTarget();
    },
    onNavigated: (request) => {
      if (request.notificationTarget)
        notifications.controller?.consumeTarget(request.notificationTarget);
    },
    onForegroundRefresh: () => schedules.refresh(),
    onScheduledTask: (task) => {
      schedules.upsert(task);
    },
    onOpenSettings: (path) => {
      void KeyboardController.dismiss().catch(() => undefined);
      setSettingsPath(path);
      setSettingsRequests((count) => count + 1);
    },
  });
  const [openedRequests, setOpenedRequests] = useState(0);
  if (openedRequests !== settingsRequests) {
    setOpenedRequests(settingsRequests);
    chat.setSheet("profile");
  }
  useNotificationNavigation(chat, retries);
  return chat;
}

/**
 * The desktop an agent asked the user to take over: opening it from the
 * chat starts the tools sheet there and offers Take control. The request
 * ends when the sheet closes; other ways of opening it start on Git.
 */
function useDesktopRequest(chat: WorkspaceChat) {
  const [requested, setRequested] = useState(false);
  if (requested && chat.sheet !== "tools") setRequested(false);
  return {
    requested,
    open: () => {
      setRequested(true);
      chat.openSheet("tools");
    },
  };
}

/** What the sidebar and the other parts of the screen share. */
interface MainView {
  chat: WorkspaceChat;
  apps: Apps;
  schedules: Schedules;
  scopeKey: string;
  desktop: ReturnType<typeof useDesktopRequest>;
}

const currentMinute = () => Math.floor(Date.now() / 60_000);

/** Workspaces, scheduled tasks, apps and chats; online-only rows go offline. */
function MainSidebar({
  view,
  actions,
  drawerError,
  setDrawerError,
}: {
  view: MainView;
  actions: ReturnType<typeof useMainActions>;
  drawerError: string | null;
  setDrawerError: (error: string | null) => void;
}): React.JSX.Element {
  const { chat, apps, schedules } = view;
  const { offline, setSheet, user } = chat;
  const online = (run: () => void) => (offline ? undefined : run);
  const { tasks } = schedules;
  const scheduledTasks = useMemo(
    () => ({
      count: activeTaskCount(tasks),
      running: tasks.some((task) => task.is_running),
    }),
    [tasks],
  );
  const handlers = useStableHandlers({
    onCreate: chat.newChat,
    onWorkspace: chat.chooseWorkspace,
    onConversation: actions.openConversation,
    onMarkAllRead: online(() => void actions.markAllRead()),
    onAllWorkspaces: online(() => {
      setSheet("workspaces");
    }),
    onScheduledTasks: online(() => {
      setSheet("schedules");
    }),
    onApps: () => {
      setSheet("apps");
    },
    onConversationAction: conversationRowAction(chat),
    onProfile: () => {
      setSheet("profile");
    },
    onDismissError: () => {
      setDrawerError(null);
    },
  });
  return (
    <WorkspaceSidebar
      workspaces={chat.workspaces}
      conversations={chat.conversations}
      activeWorkspaceId={chat.workspaceId}
      activeSessionId={chat.chat.activeSessionId}
      scopeKey={view.scopeKey}
      canCreate={chat.ready}
      offline={offline}
      scheduledTasks={scheduledTasks}
      pendingApps={pendingAppCount(apps.rows)}
      profileTitle={user ? profileName(user) : "Account"}
      profileInitials={user ? profileInitials(user) : "?"}
      error={drawerError}
      minute={currentMinute()}
      {...handlers}
    />
  );
}

/** Where a workspace without chats asks to be set up; none otherwise. */
function setupGuide(
  chat: WorkspaceChat,
  client: OpenCuriaClient,
  settings: SettingsRequests,
  organizations: Organization[],
): React.JSX.Element | undefined {
  if (!chat.needsSetup) return undefined;
  const organizationId = chat.session?.organizationId ?? null;
  return (
    <WorkspaceSetupGuide
      client={client}
      organizationId={organizationId}
      isAdmin={isOrganizationAdmin(organizations, organizationId)}
      providerConnected={isModelProviderConnected(chat.models, chat.engines)}
      refreshKey={settings.closed}
      onOpenSettings={settings.open}
      onCreated={() => chat.loadOverview(true)}
    />
  );
}

/** The chat on screen, with the setup guide or the offline note when empty. */
function MainChatView({
  view,
  client,
  settings,
}: {
  view: MainView;
  client: OpenCuriaClient;
  settings: SettingsRequests;
}): React.JSX.Element {
  const { chat, apps } = view;
  const { retry, reconnecting, organizations } = useSession();
  const renderPublishedApp = usePublishedAppRenderer(apps);
  const offlineEmpty = chat.conversations.length
    ? "Open a saved chat from the sidebar."
    : "No chats are saved on this device yet.";
  return (
    <WorkspaceChatView
      chat={chat}
      scopeKey={view.scopeKey}
      {...definedProps({ composerWorkspace: newChatWorkspace(chat) })}
      renderPublishedApp={renderPublishedApp}
      onOpenSettings={settings.open}
      onRetryConnection={() => {
        void retry();
      }}
      reconnecting={reconnecting}
      {...(chat.offline ? { emptyText: offlineEmpty } : {})}
      emptyContent={setupGuide(chat, client, settings, organizations)}
      {...(toolsAvailable(chat)
        ? {
            onPullUpAtEnd: () => {
              chat.openSheet("tools");
            },
            onOpenDesktop: view.desktop.open,
          }
        : {})}
      pullUpLabel="Git, Desktop, Terminal & Files"
    />
  );
}

/** The drawer with the sidebar beside the chat and the chat's header. */
function MainDrawer({
  view,
  sidebar,
  children,
}: React.PropsWithChildren<{
  view: MainView;
  sidebar: React.ReactNode;
}>): React.JSX.Element {
  const { chat } = view;
  const { subagent, sheet, setSheet } = chat;
  const tools = toolsAvailable(chat);
  return (
    <Drawer
      visible={sheet === "drawer"}
      onOpen={() => {
        setSheet("drawer");
      }}
      onClose={() => {
        setSheet((current) => (current === "drawer" ? null : current));
      }}
      title={chat.workspace?.name ?? "OpenCuria"}
      onCreate={chat.newChat}
      canCreate={chat.ready}
      onTools={() => {
        chat.openSheet("tools");
      }}
      canOpenTools={tools}
      menuActions={chatMenuActions(chat, tools)}
      onMenuAction={(id) => {
        runChatMenuAction(chat, id);
      }}
      detail={
        subagent
          ? {
              title: subagent.title,
              subtitle: subagent.subtitle,
              backTitle: subagent.backTitle,
              onBack: () => {
                chat.openRelatedChat(subagent.parentId);
              },
            }
          : undefined
      }
      navigation={sidebar}
    >
      {children}
    </Drawer>
  );
}

/** A new scheduled task, prefilled with the chat's draft and settings. */
function SchedulePromptSheet({
  chat,
  client,
  schedules,
  catalog,
  openRunChat,
}: {
  chat: WorkspaceChat;
  client: OpenCuriaClient;
  schedules: Schedules;
  catalog: ReturnType<typeof useAgentCatalog>;
  openRunChat: (workspaceId: string, sessionId: string) => void;
}): React.JSX.Element {
  return (
    <ScheduledTaskSheet
      task={null}
      visible={chat.sheet === "schedule-prompt"}
      client={client}
      workspaces={chat.workspaces}
      skills={chat.skills}
      catalog={catalog}
      prefill={{
        workspaceId: chat.workspaceId ?? undefined,
        prompt: chat.draft.trim(),
        mode: chat.mode,
        harnessId: chat.harness,
        model: chat.model,
        effort: chat.effort,
        skillIds: chat.skillIds,
      }}
      onClose={() => {
        chat.closeSheet("schedule-prompt");
      }}
      onSaved={schedules.upsert}
      onDeleted={schedules.remove}
      onOpenChat={openRunChat}
    />
  );
}

/** Workspace tools, workspaces, scheduled tasks and apps over the chat. */
function MainSheets({
  view,
  client,
  openRunChat,
}: {
  view: MainView;
  client: OpenCuriaClient;
  openRunChat: (workspaceId: string, sessionId: string) => void;
}): React.JSX.Element {
  const { chat, apps, schedules, desktop } = view;
  const { workspace, sheet, workspaceId } = chat;
  const catalog = useAgentCatalog(chat);
  return (
    <>
      {workspace && (toolsAvailable(chat) || sheet === "tools") ? (
        <WorkspaceToolsSheet
          visible={sheet === "tools"}
          onClose={() => {
            chat.closeSheet("tools");
          }}
          client={client}
          workspaceId={workspace.id}
          workspaceName={workspace.name}
          media={chat.media}
          initialTool={desktop.requested ? "desktop" : "git"}
          desktopControlRequested={desktop.requested}
          {...definedProps({ onInsertIntoChat: chat.insertIntoChat })}
        />
      ) : null}
      <WorkspacesSheet
        visible={sheet === "workspaces"}
        onClose={() => {
          chat.closeSheet("workspaces");
        }}
        client={client}
        organizationId={chat.session?.organizationId ?? null}
        workspaces={chat.workspaces}
        loading={chat.loading}
        error={chat.workspacesError}
        activeWorkspaceId={workspaceId}
        onOpenWorkspace={chat.chooseWorkspace}
        onRefresh={() => chat.loadOverview(true)}
      />
      <ScheduledTasksSheet
        visible={sheet === "schedules"}
        onClose={() => {
          chat.closeSheet("schedules");
        }}
        client={client}
        schedules={schedules}
        workspaces={chat.workspaces}
        skills={chat.skills}
        catalog={catalog}
        defaultWorkspaceId={workspaceId}
        onOpenChat={openRunChat}
      />
      <AppsSheet
        visible={sheet === "apps"}
        onClose={() => {
          chat.closeSheet("apps");
        }}
        apps={apps}
      />
      <SchedulePromptSheet
        chat={chat}
        client={client}
        schedules={schedules}
        catalog={catalog}
        openRunChat={openRunChat}
      />
    </>
  );
}

/** Settings over everything; choosing an organization or signing out closes it. */
function MainSettings({
  chat,
  client,
  user,
  settings,
}: {
  chat: WorkspaceChat;
  client: OpenCuriaClient;
  user: AuthUser;
  settings: SettingsRequests;
}): React.JSX.Element {
  const { organizations, selectOrganization, createOrganization, signOut } =
    useSession();
  const { updateProfile, changePassword, signOutEverywhere } = useSession();
  const { session, setSheet } = chat;
  return (
    <SettingsScreen
      visible={chat.sheet === "profile"}
      initialPath={settings.path}
      onClose={() => {
        settings.onClosed();
        chat.closeSheet("profile");
      }}
      client={client}
      user={user}
      organizations={organizations}
      organizationId={session?.organizationId ?? null}
      serverUrl={session?.serverUrl ?? client.api.baseUrl}
      offline={chat.offline}
      workspaces={chat.workspaces}
      refreshWorkspaces={chat.refreshWorkspaces}
      onCatalogChanged={chat.reloadCatalogs}
      onOpenWorkspace={chat.chooseWorkspace}
      selectOrganization={(id) => {
        setSheet(null);
        void selectOrganization(id);
      }}
      createOrganization={async (name) => {
        await createOrganization(name);
        setSheet(null);
      }}
      updateProfile={updateProfile}
      changePassword={changePassword}
      signOut={() => {
        setSheet(null);
        void signOut();
      }}
      // Signed out, the main screen and with it Settings go away.
      signOutEverywhere={signOutEverywhere}
    />
  );
}

export function MainScreen(): React.JSX.Element {
  const { theme } = useTheme();
  const session = useSession();
  const [drawerError, setDrawerError] = useState<string | null>(null);
  const schedules = useMainSchedules();
  const settingsPath = useSettingsPath();
  const chat = useMainChat(schedules, settingsPath.setPath);
  /** Opens Settings on a page, e.g. `["providers"]`. */
  const openSettings = (path: string[]) => {
    settingsPath.setPath(path);
    chat.openSheet("profile");
  };
  const settings: SettingsRequests = { ...settingsPath, open: openSettings };
  const { client, user } = chat;
  useSavedChatCleanup(user ? chat.accountScope : null);
  const apps = useApps(client, chat.accountScope, undefined, {
    offline: chat.offline,
  });
  useClientResources(client, session.registerResource);
  useViewedNotification(chat.chat.activeSessionId);
  useWidgetAppsRequest(chat.setSheet);
  const actions = useMainActions(chat, setDrawerError);
  const desktop = useDesktopRequest(chat);

  if (!client || !user)
    return (
      <View style={[styles.center, { backgroundColor: theme.background }]}>
        <ActivityIndicator color={theme.primary} />
      </View>
    );

  const view: MainView = {
    chat,
    apps,
    schedules,
    scopeKey: `${client.api.baseUrl}:${chat.session?.organizationId ?? ""}`,
    desktop,
  };
  return (
    <View style={styles.root}>
      <MainDrawer
        view={view}
        sidebar={
          <MainSidebar
            view={view}
            actions={actions}
            drawerError={drawerError}
            setDrawerError={setDrawerError}
          />
        }
      >
        <MainChatView view={view} client={client} settings={settings} />
      </MainDrawer>
      <MainSheets
        view={view}
        client={client}
        openRunChat={actions.openRunChat}
      />
      <MainSettings
        chat={chat}
        client={client}
        user={user}
        settings={settings}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1 },
  center: { flex: 1, alignItems: "center", justifyContent: "center" },
});
