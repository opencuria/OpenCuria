import React from "react";
import { Alert } from "react-native";
import * as Application from "expo-application";
import { DEVELOPMENT_VERSION } from "@opencuria/chat-core/runnerUpdate";
import { appRelease, serverVersion } from "../../state/session/serverVersion";
import type {
  NativeFormLinkRow,
  NativeFormRow,
  NativeFormSection,
} from "../../ui/NativeForm.types";
import { useTheme, type ThemeMode } from "../../ui/theme";
import { useNotifications } from "../../notifications/NotificationContext";
import { profileInitials, profileName } from "../profile";
import { useResource } from "../resources";
import {
  useSettings,
  useSettingsNavigation,
  type SettingsEnvironment,
} from "../SettingsContext";
import { SettingsPage } from "../SettingsPage";

const NEW_ORGANIZATION = "new-organization";

function link(
  id: string,
  title: string,
  symbol: NativeFormLinkRow["symbol"],
  value?: string,
): NativeFormLinkRow {
  return {
    kind: "link",
    id,
    title,
    symbol,
    route: id,
    value,
    testID: `settings-${id}`,
  };
}

/** Rows only organization admins see. */
function adminOnly<T>(isAdmin: boolean, rows: T[]): T[] {
  return isAdmin ? rows : [];
}

/** "OpenCuria 1.4 (42)": the release and the build of this app. */
function appVersion(): string {
  const release = appRelease();
  return [
    release === DEVELOPMENT_VERSION
      ? "Development version"
      : `OpenCuria ${release}`,
    Application.nativeBuildVersion
      ? `(${Application.nativeBuildVersion})`
      : null,
  ]
    .filter(Boolean)
    .join(" ");
}

function appearanceRow(
  mode: ThemeMode,
  setMode: (mode: ThemeMode) => void,
): NativeFormRow {
  return {
    kind: "picker",
    id: "appearance",
    label: "Appearance",
    symbol: "circle.lefthalf.filled",
    value: mode,
    groups: [
      {
        options: [
          { value: "system", label: "System" },
          { value: "light", label: "Light" },
          { value: "dark", label: "Dark" },
        ],
      },
    ],
    onChange: (value) => {
      setMode(value as ThemeMode);
    },
  };
}

/** The account's own pages; single sign-on accounts may have no password. */
function accountLinks(settings: SettingsEnvironment): NativeFormRow[] {
  if (settings.offline) return [];
  return [
    link("profile", "Profile", "person"),
    // Accounts that sign in with single sign-on may have none.
    ...(settings.user.has_password
      ? [link("password", "Password", "lock")]
      : []),
    link("devices", "Signed-in devices", "desktopcomputer"),
  ];
}

function accountSection(settings: SettingsEnvironment): NativeFormSection {
  return {
    id: "account",
    title: "Account",
    rows: [
      ...accountLinks(settings),
      {
        kind: "value",
        id: "email",
        label: "Email",
        value: settings.user.email,
        symbol: "envelope",
        stacked: true,
      },
      {
        kind: "value",
        id: "role",
        label: "Role",
        value: settings.isAdmin ? "Admin" : "Member",
        symbol: "person.badge.key",
      },
      {
        kind: "value",
        id: "server",
        label: "Server",
        value: serverHost(settings.serverUrl),
        symbol: "globe",
      },
    ],
  };
}

/** Last, on its own, as in the Settings app; the version reads below it. */
function signOutSection(signOut: () => void): NativeFormSection {
  return {
    id: "session",
    footer: appVersion(),
    rows: [
      {
        kind: "button",
        id: "sign-out",
        testID: "sign-out",
        title: "Sign out",
        symbol: "rectangle.portrait.and.arrow.right",
        destructive: true,
        onPress: () => {
          Alert.alert(
            "Sign out?",
            "Your secure sign-in token will be removed from this device.",
            [
              { text: "Cancel", style: "cancel" },
              { text: "Sign out", style: "destructive", onPress: signOut },
            ],
          );
        },
      },
    ],
  };
}

/** The organization card: switch organizations or create one. */
function organizationSection(
  settings: SettingsEnvironment,
  push: (route: string) => void,
): NativeFormSection {
  const { organization, organizations, isAdmin } = settings;
  return {
    id: "organization",
    rows: [
      {
        kind: "card",
        id: "organization-card",
        testID: "settings-organization",
        title: organization?.name ?? "No organization",
        subtitle: isAdmin
          ? "You manage this organization's settings."
          : "You are a member of this organization.",
        actionTitle: "Switch",
        actions: [
          ...organizations.map((entry) => ({
            id: entry.id,
            title: entry.name,
            selected: entry.id === organization?.id,
          })),
          { id: NEW_ORGANIZATION, title: "New organization", symbol: "plus" },
        ],
        onSelect: (id) => {
          if (id === NEW_ORGANIZATION) push("new-organization");
          else if (id !== organization?.id) settings.selectOrganization(id);
        },
      },
    ],
  };
}

/** The grouped pages that need the server, under bold section titles. */
function pageSections(isAdmin: boolean): NativeFormSection[] {
  return [
    {
      id: "configure",
      title: "Configure OpenCuria",
      rows: [
        link("providers", "Provider & Models", "cpu"),
        ...adminOnly(isAdmin, [link("agents", "Agents", "sparkles")]),
        link("plugins", "Plugins", "puzzlepiece.extension"),
        link("credentials", "Credentials", "key"),
      ],
    },
    {
      id: "workspaces",
      title: "Workspaces",
      rows: [
        ...adminOnly(isAdmin, [
          link("policy", "Workspace policy", "slider.horizontal.3"),
        ]),
        link("captured-images", "Captured images", "camera"),
        ...adminOnly(isAdmin, [
          link("image-definitions", "Image definitions", "square.stack.3d.up"),
          link("runners", "Runners", "server.rack"),
        ]),
      ],
    },
    {
      id: "access",
      title: "Access",
      rows: [
        link("api-keys", "API keys", "key.horizontal"),
        ...adminOnly(isAdmin, [
          link(
            "credential-services",
            "Credential services",
            "checkmark.shield",
          ),
        ]),
      ],
    },
  ];
}

/** The page about the whole installation, for its admins. */
function useInstanceSections(): NativeFormSection[] {
  const { client, resources, isInstanceAdmin, offline } = useSettings();
  const server = useResource(
    resources,
    "server-version",
    () => serverVersion(client.instance),
    { enabled: isInstanceAdmin && !offline },
  );
  // LEGACY(server-without-version): it cannot tell what this page shows.
  if (!isInstanceAdmin || !server.data) return [];
  return [
    {
      id: "instance",
      title: "Instance",
      rows: [link("instance", "Version", "arrow.up.circle")],
    },
  ];
}

/**
 * The first settings page, laid out like ChatGPT's: the account's avatar and
 * name, the organization card, grouped pages under bold section titles, the
 * account and, last, Sign out with the app version.
 */
export function RootPage(): React.JSX.Element {
  const settings = useSettings();
  const navigation = useSettingsNavigation();
  const { mode, setMode } = useTheme();
  const notifications = useNotifications();
  const instance = useInstanceSections();
  const { user } = settings;
  const profile: NativeFormSection = {
    id: "profile",
    rows: [
      {
        kind: "profile",
        id: "profile",
        initials: profileInitials(user),
        title: profileName(user),
      },
    ],
  };
  const appearance = appearanceRow(mode, setMode);
  const last = [accountSection(settings), signOutSection(settings.signOut)];

  // Everything else needs the server.
  const sections: NativeFormSection[] = settings.offline
    ? [
        {
          ...profile,
          footer:
            "You’re offline. The other settings return once OpenCuria reconnects.",
        },
        { id: "app", title: "App", rows: [appearance] },
        ...last,
      ]
    : [
        profile,
        organizationSection(settings, navigation.push),
        ...pageSections(settings.isAdmin),
        ...instance,
        {
          id: "app",
          title: "App",
          rows: [
            appearance,
            link(
              "notifications",
              "Notifications",
              "bell",
              notifications.state.notifications ? "On" : "Off",
            ),
          ],
        },
        ...last,
      ];

  return (
    <SettingsPage
      root
      title="Settings"
      sections={sections}
      testID="settings-root"
    />
  );
}

function serverHost(url: string): string {
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}
