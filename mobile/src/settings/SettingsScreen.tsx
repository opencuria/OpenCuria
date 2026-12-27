import React, { useCallback, useMemo, useRef, useState } from "react";
import { Modal, Platform, View } from "react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { useTheme } from "../ui/theme";
import { ToastHost } from "../ui/ToastHost";
import { isOrganizationAdmin } from "./profile";
import { ResourceStore } from "./resources";
import { mayOpenPage, parseRoute, renderFrom } from "./routes";
import {
  SettingsEnvironmentContext,
  SettingsNavigationContext,
  type SettingsChoice,
  type SettingsEnvironment,
  type SettingsNavigation,
} from "./SettingsContext";
import { ChoicePage } from "./pages/ChoicePage";
import { DeletionPage, parseDeletionRoute } from "./pages/DeletionPage";
import { SettingsNavigator } from "./SettingsNavigator";
import { pathStackMoves } from "./settingsPath";
import { SettingsPage } from "./SettingsPage";
import { RootPage } from "./pages/RootPage";
import { InstancePage } from "./pages/InstancePage";
import { NewOrganizationPage } from "./pages/NewOrganizationPage";
import { NotificationsPage } from "./pages/NotificationsPage";
import { WorkspacePolicyPage } from "./pages/WorkspacePolicyPage";
import { renderAccessRoute } from "./pages/access";
import { renderAccountRoute } from "./pages/account";
import { renderInfrastructureRoute } from "./pages/infrastructure";
import { renderModelsRoute } from "./pages/models";

/** What Settings shares with its pages, as the main screen provides it. */
type SessionProps = Pick<
  SettingsEnvironment,
  | "client"
  | "user"
  | "organizations"
  | "organizationId"
  | "serverUrl"
  | "workspaces"
  | "refreshWorkspaces"
  | "onCatalogChanged"
  | "onOpenWorkspace"
  | "selectOrganization"
  | "createOrganization"
  | "updateProfile"
  | "changePassword"
  | "signOut"
  | "signOutEverywhere"
>;

export interface SettingsScreenProps extends SessionProps {
  visible: boolean;
  /** Pages shown above the root when Settings opens, e.g. `["providers"]`. */
  initialPath?: readonly string[];
  onClose: () => void;
  /** Offline, Settings offers only appearance and the account. */
  offline?: boolean;
}

const SCREEN_PAGES = {
  policy: () => <WorkspacePolicyPage />,
  instance: () => <InstancePage />,
  notifications: () => <NotificationsPage />,
  "new-organization": () => <NewOrganizationPage />,
  deletion: (argument: string) => {
    const deletion = parseDeletionRoute(argument);
    return deletion ? <DeletionPage {...deletion} /> : undefined;
  },
};

const GROUPS = [
  (page: string, argument: string) => renderFrom(SCREEN_PAGES, page, argument),
  renderAccountRoute,
  renderModelsRoute,
  renderAccessRoute,
  renderInfrastructureRoute,
];

function renderRoute(
  value: string,
  choices: Map<string, SettingsChoice>,
  user: Pick<SettingsEnvironment, "isAdmin" | "isInstanceAdmin">,
): React.ReactNode {
  const { page, argument } = parseRoute(value);
  const choice = page === "choice" ? choices.get(argument) : undefined;
  if (choice) return <ChoicePage choice={choice} />;
  if (!mayOpenPage(page, user)) return unavailablePage();
  for (const render of GROUPS) {
    const node = render(page, argument);
    if (node !== undefined) return node;
  }
  return unavailablePage();
}

function unavailablePage(): React.ReactNode {
  return (
    <SettingsPage
      title="Unavailable"
      sections={[]}
      empty={{
        title: "Page unavailable",
        description: "This page no longer exists.",
        symbol: "exclamationmark.triangle",
      }}
    />
  );
}

/**
 * Server data cached for one opening of Settings with one account and
 * organization; a new opening, client or organization starts empty.
 */
function useResourceCache(
  client: OpenCuriaClient,
  organizationId: string | null,
  visible: boolean,
): ResourceStore {
  const [cache, setCache] = useState(() => ({
    client,
    organizationId,
    visible,
    resources: new ResourceStore(),
  }));
  if (
    cache.client !== client ||
    cache.organizationId !== organizationId ||
    cache.visible !== visible
  )
    setCache({
      client,
      organizationId,
      visible,
      resources: new ResourceStore(),
    });
  return cache.resources;
}

/**
 * The page stack: the given initial pages whenever Settings opens or they
 * change, nothing while closed; choice pages keep their options by route.
 */
function usePageStack(
  visible: boolean,
  initialPath: readonly string[] | undefined,
  close: () => void,
) {
  const initial = JSON.stringify(initialPath ?? []);
  const [path, setPath] = useState<string[]>(() => [...(initialPath ?? [])]);
  const [sheet, setSheet] = useState<React.ReactNode>(null);
  const [opened, setOpened] = useState({ visible, initial });
  if (opened.visible !== visible || opened.initial !== initial) {
    setOpened({ visible, initial });
    setPath(visible ? (JSON.parse(initial) as string[]) : []);
    if (!visible) setSheet(null);
  }
  const choices = useRef(new Map<string, SettingsChoice>());
  const nextChoice = useRef(0);
  const navigation = useMemo<SettingsNavigation>(
    () => ({
      ...pathStackMoves(setPath),
      close,
      choose: (choice) => {
        const id = String(++nextChoice.current);
        choices.current.set(id, choice);
        setPath((current) => [...current, `choice:${id}`]);
      },
      present: setSheet,
    }),
    // The setters are stable; listed because the stack also resets them while rendering.
    [close, setPath, setSheet],
  );
  return { path, setPath, sheet, navigation, choices };
}

/** What the settings pages may use, from the screen's props. */
function useEnvironment(
  props: SettingsScreenProps,
  resources: ResourceStore,
): SettingsEnvironment {
  const { client, organizationId, organizations } = props;
  const { user, serverUrl, offline, workspaces, refreshWorkspaces } = props;
  const { onCatalogChanged, onOpenWorkspace, selectOrganization } = props;
  const { createOrganization, updateProfile, changePassword } = props;
  const { signOut, signOutEverywhere } = props;
  return useMemo<SettingsEnvironment>(
    () => ({
      client,
      user,
      organizations,
      organizationId,
      organization:
        organizations.find((entry) => entry.id === organizationId) ?? null,
      isAdmin: isOrganizationAdmin(organizations, organizationId),
      isInstanceAdmin: user.is_instance_admin,
      serverUrl,
      offline: Boolean(offline),
      resources,
      workspaces,
      refreshWorkspaces,
      onCatalogChanged,
      onOpenWorkspace,
      selectOrganization,
      createOrganization,
      updateProfile,
      changePassword,
      signOut,
      signOutEverywhere,
    }),
    [
      client,
      organizationId,
      resources,
      user,
      organizations,
      serverUrl,
      offline,
      workspaces,
      refreshWorkspaces,
      onCatalogChanged,
      onOpenWorkspace,
      selectOrganization,
      createOrganization,
      updateProfile,
      changePassword,
      signOut,
      signOutEverywhere,
    ],
  );
}

/**
 * Settings in the style of ChatGPT's: a native page sheet with a navigation
 * stack (SwiftUI on iOS, Material on Android) covering every setting the
 * webapp offers.
 */
export function SettingsScreen(
  props: SettingsScreenProps,
): React.JSX.Element | null {
  const { theme } = useTheme();
  const { visible, onClose, client, organizationId } = props;
  const resources = useResourceCache(client, organizationId, visible);
  const close = useCallback(() => {
    onClose();
  }, [onClose]);
  const { path, setPath, sheet, navigation, choices } = usePageStack(
    visible,
    props.initialPath,
    close,
  );
  const environment = useEnvironment(props, resources);

  if (!visible) return null;
  return (
    <Modal
      visible
      statusBarTranslucent
      navigationBarTranslucent
      animationType="slide"
      presentationStyle="pageSheet"
      allowSwipeDismissal
      // A swipe down closes the sheet on iOS; Back goes back one page on Android.
      onRequestClose={() => {
        if (Platform.OS === "android" && path.length) navigation.pop();
        else close();
      }}
    >
      <SettingsEnvironmentContext.Provider value={environment}>
        <SettingsNavigationContext.Provider value={navigation}>
          <View
            accessibilityViewIsModal
            testID="settings-screen"
            style={{ flex: 1, backgroundColor: theme.background }}
          >
            <SettingsNavigator
              path={path}
              onPathChange={setPath}
              root={<RootPage />}
              renderRoute={(value) =>
                renderRoute(value, choices.current, environment)
              }
            />
          </View>
          {sheet}
          <ToastHost />
        </SettingsNavigationContext.Provider>
      </SettingsEnvironmentContext.Provider>
    </Modal>
  );
}
