import React from "react";
import { Linking, Platform } from "react-native";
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
  if (Platform.OS !== "ios" || !controller?.live.available)
    return [notifications];
  return [
    notifications,
    {
      kind: "toggle",
      id: "live-activities",
      label: "Live Activities",
      subtitle: "Follow running agents on your Lock Screen and Dynamic Island.",
      value: state.liveActivities,
      disabled: !canSwitch(state, configured, state.liveActivities),
      onChange: (value: boolean) =>
        void controller.setEnabled("liveActivities", value),
    },
  ];
}

/** Notifications switched on here but off in the system settings. */
function permissionSections(state: NotificationState): NativeFormSection[] {
  if (!state.notifications || state.permissionGranted) return [];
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

/** Push notifications and, on iOS, Live Activities; permission is only asked on opt-in. */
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
    ...permissionSections(state),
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
