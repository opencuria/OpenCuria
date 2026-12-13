import React, { useEffect } from "react";
import { Alert } from "react-native";
import { errorRows, loadErrorState } from "../ui/formStates";
import type {
  NativeFormEmptyState,
  NativeFormItemRow,
  NativeFormSection,
  NativeFormSwipeAction,
} from "../ui/NativeForm.types";
import type { NativeMenuAction } from "../ui/NativeMenu";
import { NativeModal } from "../ui/NativeModal";
import {
  appActionTitle,
  appSections,
  appSubtitle,
  type AppRow,
} from "./appPresentation";
import { runPrimaryAction, type AppsState } from "./useApps";

export interface AppsSheetProps {
  visible: boolean;
  onClose: () => void;
  apps: AppsState;
}

function confirm(
  title: string,
  message: string,
  action: string,
  onConfirm: () => void,
): void {
  Alert.alert(title, message, [
    { text: "Cancel", style: "cancel" },
    { text: action, style: "destructive", onPress: onConfirm },
  ]);
}

/** What each menu or swipe action of a row does. */
const ROW_ACTIONS: Readonly<
  Record<string, (apps: AppsState, row: AppRow) => void>
> = {
  open: (apps, row) => void apps.open(row.appId),
  install: (apps, row) => void apps.install(row.appId),
  update: (apps, row) => void apps.install(row.appId),
  uninstall: (apps, row) => {
    confirm(
      `Remove ${row.name}?`,
      row.otherAccount !== null
        ? `The app and its data leave this device. To install it again, sign in to its account on ${row.otherAccount}.`
        : "The app and its data leave this device.",
      "Remove",
      () => void apps.uninstall(row.appId),
    );
  },
  delete: (apps, row) => {
    confirm(
      `Delete ${row.name}?`,
      row.installed
        ? "Deletes the app from OpenCuria. The copy on this device stays until you remove it."
        : "Deletes the app from OpenCuria.",
      "Delete",
      () => void apps.remove(row.appId),
    );
  },
};

const UPDATE = {
  id: "update",
  title: "Update",
  symbol: "arrow.triangle.2.circlepath",
} as const;
const OPEN = { id: "open", title: "Open", symbol: "play.fill" } as const;
const INSTALL = {
  id: "install",
  title: "Install",
  symbol: "arrow.down.circle",
} as const;
const UNINSTALL = {
  id: "uninstall",
  title: "Remove from device",
  symbol: "minus.circle.fill",
  destructive: true,
} as const;
const DELETE = {
  id: "delete",
  title: "Delete app",
  symbol: "trash",
  destructive: true,
} as const;

/** A row's menu and its trailing swipe, in the order the menu shows them. */
function rowActions(row: AppRow): {
  actions: NativeMenuAction[];
  swipe: NativeFormSwipeAction[];
} {
  const actions: NativeMenuAction[] = [];
  const swipe: NativeFormSwipeAction[] = [];
  if (row.state === "update") actions.push(UPDATE);
  if (row.installed) actions.push(OPEN);
  if (row.state === "available") actions.push(INSTALL);
  if (row.installed) {
    actions.push(UNINSTALL);
    swipe.push(UNINSTALL);
  }
  if (row.published) {
    actions.push(DELETE);
    if (!row.installed) swipe.push(DELETE);
  }
  return { actions, swipe };
}

function appItem(apps: AppsState, row: AppRow): NativeFormItemRow {
  const progress = apps.progress[row.appId];
  const busy = progress !== undefined;
  const action = apps.supported ? appActionTitle(row.state) : null;
  const run = () => void runPrimaryAction(apps, row);
  const { actions, swipe } = rowActions(row);
  return {
    kind: "item",
    id: row.appId,
    testID: `app-${row.appId}`,
    title: row.name,
    subtitle: appSubtitle(row, apps.platform, progress),
    symbol: "square.grid.2x2.fill",
    tile: true,
    image: apps.icons[row.appId],
    // The capsule shows the download's spinner in its place.
    busy: busy && !action,
    accessory: action
      ? {
          title: action,
          prominent: action !== "Open",
          busy,
          onPress: run,
          accessibilityLabel: `${action} ${row.name}`,
          testID: `app-action-${row.appId}`,
        }
      : undefined,
    disabled: busy,
    onPress: action ? run : undefined,
    actions: busy ? [] : actions,
    trailingSwipe: busy ? [] : swipe,
    onAction: (id) => {
      ROW_ACTIONS[id]?.(apps, row);
    },
  };
}

const UNSUPPORTED: NativeFormSection = {
  id: "unsupported",
  rows: [
    {
      kind: "note",
      id: "apps-unsupported",
      text: "This build of OpenCuria cannot open apps.",
      tone: "warning",
      symbol: "exclamationmark.triangle",
    },
  ],
};

function offlineNote(local: number): NativeFormSection {
  return {
    id: "offline",
    rows: [
      {
        kind: "note",
        id: "apps-offline",
        text: local
          ? "You’re offline. Installed apps still open; new apps and updates show up once you are back online."
          : "You’re offline. New apps show up here once you are back online.",
        tone: "muted",
        symbol: "wifi.slash",
      },
    ],
  };
}

function errorNote(
  apps: AppsState,
  error: string,
  local: number,
): NativeFormSection {
  const retry = () => void apps.refresh();
  return {
    id: "error",
    // With installed apps the failure reassures (muted, like offline).
    rows: local
      ? [
          {
            kind: "note",
            id: "apps-error",
            text: "Can’t reach OpenCuria right now. Installed apps still open; new apps and updates show up once you are back online.",
            tone: "muted",
            symbol: "wifi.slash",
          },
          {
            kind: "button",
            id: "apps-retry",
            title: "Retry",
            symbol: "arrow.clockwise",
            busy: apps.loading,
            onPress: retry,
          },
        ]
      : errorRows("apps", error, retry, apps.loading),
  };
}

/** Notes above the list: no app support, offline or a failed load. */
function noteSections(
  apps: AppsState,
  local: number,
  hasRows: boolean,
): NativeFormSection[] {
  const notes = apps.supported ? [] : [UNSUPPORTED];
  if (apps.offline) notes.push(offlineNote(local));
  // Without anything to list, a failed load is the centered empty state.
  else if (apps.error && (hasRows || notes.length > 0))
    notes.push(errorNote(apps, apps.error, local));
  return notes;
}

function listSections(
  apps: AppsState,
  { installed, available, other }: ReturnType<typeof appSections>,
): NativeFormSection[] {
  const item = (row: AppRow) => appItem(apps, row);
  const sections: NativeFormSection[] = [];
  if (installed.length)
    sections.push({
      id: "installed",
      title: "Installed",
      rows: installed.map(item),
    });
  if (available.length)
    sections.push({
      id: "available",
      title: "Ready to install",
      rows: available.map(item),
    });
  if (other.length)
    sections.push({
      id: "other",
      title: "Other accounts",
      footer:
        "Installed while signed in elsewhere. They open without their server; sign in there to update them.",
      rows: other.map(item),
    });
  return sections;
}

const NO_APPS: NativeFormEmptyState = {
  title: "No apps yet",
  description:
    "Ask an agent to build an Expo app and send it to you. It shows up here to install.",
  symbol: "square.grid.2x2.fill",
};

function emptyState(apps: AppsState): NativeFormEmptyState {
  return apps.error && !apps.offline
    ? loadErrorState(
        "apps",
        apps.error,
        () => void apps.refresh(),
        apps.loading,
      )
    : NO_APPS;
}

/**
 * Apps agents built and sent to the user. Installed apps open inside
 * OpenCuria and keep working offline; newer versions show as updates.
 * Apps installed under other accounts are listed apart: they open and
 * leave the device, nothing else.
 */
export function AppsSheet({
  visible,
  onClose,
  apps,
}: AppsSheetProps): React.JSX.Element | null {
  const { refresh } = apps;
  // Opening the list checks for apps and updates published since.
  useEffect(() => {
    if (visible) void refresh();
  }, [visible, refresh]);
  if (!visible) return null;

  const groups = appSections(apps.rows);
  // Apps on this device, of this account or another: they open offline.
  const local = groups.installed.length + groups.other.length;
  const hasRows = local > 0 || groups.available.length > 0;
  const sections = [
    ...noteSections(apps, local, hasRows),
    ...listSections(apps, groups),
  ];
  const waiting = !apps.offline && !apps.loaded && !apps.error && !local;

  return (
    <NativeModal
      visible
      onClose={onClose}
      title="Apps"
      largeTitle
      testID="apps-sheet"
      form={{
        sections: waiting ? [] : sections,
        loading: waiting,
        onRefresh: apps.refresh,
        empty: emptyState(apps),
        testID: "app-list",
      }}
    />
  );
}
