import React from "react";
import { Linking } from "react-native";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../ui/NativeForm.types";
import { useNotifications } from "../../notifications/NotificationContext";
import type {
  NotificationController,
  NotificationState,
} from "../../notifications/controller";
import { availabilityMessage } from "../../notifications/pushProxy";
import { errorRows } from "../../ui/formStates";
import { SettingsPage } from "../SettingsPage";

/**
 * A switch can change once the state is known and nothing is in flight; it
 * can only turn on when this server sends notifications.
 */
function canSwitch(
  state: NotificationState,
  configured: boolean,
  on: boolean,
): boolean {
  return state.ready && (configured || on) && !state.busy;
}

function switchRows(
  controller: NotificationController | null,
  state: NotificationState,
): NativeFormRow[] {
  const configured = state.availability === "available";
  const notifications: NativeFormRow = {
    kind: "toggle",
    id: "notifications",
    testID: "settings-notifications-toggle",
    label: "Agent notifications",
    subtitle: "When your agent finishes, fails or needs your input.",
    value: state.notifications,
    disabled: !controller || !canSwitch(state, configured, state.notifications),
    onChange: (value) => void controller?.setEnabled("notifications", value),
  };
  if (!controller?.live.available) return [notifications];
  const { live } = controller;
  const rows: NativeFormRow[] = [
    notifications,
    {
      kind: "toggle",
      id: "live-activities",
      label: live.isNotification ? "Live updates" : "Live Activities",
      subtitle: live.isNotification
        ? "Follow running agents in a silent notification."
        : "Follow running agents on your Lock Screen and Dynamic Island.",
      value: state.liveActivities,
      disabled: !canSwitch(state, configured, state.liveActivities),
      onChange: (value: boolean) =>
        void controller.setEnabled("liveActivities", value),
    },
  ];
  if (live.startsRemotely && state.liveActivities)
    rows.push({
      kind: "toggle",
      id: "live-activity-starts",
      label: "Start while the app is closed",
      subtitle:
        "Also for runs you start elsewhere. Your iPhone vibrates each time.",
      value: state.liveActivityStarts,
      disabled: !canSwitch(state, configured, state.liveActivityStarts),
      onChange: (value: boolean) =>
        void controller.setEnabled("liveActivityStarts", value),
    });
  return rows;
}

/** Notifications switched on here but not allowed on this device. */
function permissionSections(
  controller: NotificationController | null,
  state: NotificationState,
): NativeFormSection[] {
  const needsPermission =
    state.notifications ||
    (state.liveActivities && controller?.live.isNotification === true);
  if (!needsPermission || state.permission === "granted") return [];
  if (state.permission === "askable") {
    // The switches outlast the app: iOS asks once for each installation.
    const kind = state.notifications ? "notifications" : "liveActivities";
    return [
      {
        id: "permission",
        footer: "OpenCuria may not show notifications on this device yet.",
        rows: [
          {
            kind: "button",
            id: "allow",
            title: "Allow notifications",
            symbol: "bell",
            disabled: state.busy,
            onPress: () => void controller?.setEnabled(kind, true),
          },
        ],
      },
    ];
  }
  return [
    {
      id: "permission",
      footer: "Notifications are turned off for OpenCuria on this device.",
      rows: [
        {
          kind: "button",
          id: "open-settings",
          title: "Open notification settings",
          symbol: "arrow.up.right.square",
          onPress: () => void Linking.openSettings(),
        },
      ],
    },
  ];
}

function errorSections(
  controller: NotificationController | null,
  state: NotificationState,
): NativeFormSection[] {
  if (!state.error) return [];
  return [
    {
      id: "error",
      rows: errorRows(
        "notifications",
        state.error,
        () => void controller?.refresh(),
        state.busy,
      ),
    },
  ];
}

/** Push notifications and Live Activities; permission is only asked on opt-in. */
export function NotificationsPage(): React.JSX.Element {
  const { controller, state } = useNotifications();
  const availability = state.ready
    ? availabilityMessage(
        state.availability,
        state.capabilities,
        controller?.proxy.url ?? "",
      )
    : null;
  const sections: NativeFormSection[] = [
    {
      id: "notifications",
      footer: availability ?? undefined,
      rows: switchRows(controller, state),
    },
    ...permissionSections(controller, state),
    ...errorSections(controller, state),
  ];
  return (
    <SettingsPage
      title="Notifications"
      sections={sections}
      testID="settings-notifications"
    />
  );
}
