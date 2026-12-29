import React, { useEffect } from "react";
import { Linking } from "react-native";
import type { InstanceUpdate } from "@opencuria/client/types/instance";
import { DEVELOPMENT_VERSION } from "@opencuria/chat-core/runnerUpdate";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../ui/NativeForm.types";
import { useSavedSwitch } from "../feedback";
import { formatRelative } from "../format";
import { useResource } from "../resources";
import { loadFailure, refreshError } from "../sections";
import { useSettings } from "../SettingsContext";
import { SettingsPage } from "../SettingsPage";
import { usePolling } from "../usePolling";
import { commandRows } from "./commandRows";

const isDevelopment = (update: InstanceUpdate) =>
  update.version === DEVELOPMENT_VERSION;

/** What runs, whether that is the newest, and the runs of the version before. */
function versionSection(update: InstanceUpdate): NativeFormSection {
  const { finishing_runs: finishing, checked_at: checkedAt } = update;
  const rows: NativeFormRow[] = [
    {
      kind: "value",
      id: "version",
      testID: "instance-version",
      label: "OpenCuria",
      value: isDevelopment(update) ? "Development version" : update.version,
    },
  ];
  if (!update.available && !isDevelopment(update) && update.check_enabled)
    rows.push({
      kind: "note",
      id: "current",
      text: checkedAt
        ? `No newer version found · checked ${formatRelative(checkedAt).toLowerCase()}`
        : "No newer version found",
      tone: "muted",
    });
  if (finishing > 0)
    rows.push({
      kind: "note",
      id: "finishing",
      testID: "instance-finishing-runs",
      text: `${String(finishing)} ${finishing === 1 ? "run is still finishing" : "runs are still finishing"} on the previous version.`,
      tone: "muted",
    });
  return { id: "version", rows };
}

/** A newer version: what it brings and the command that installs it. */
function updateSections({
  available,
  changes_url: changes,
  command,
}: InstanceUpdate): NativeFormSection[] {
  if (!available) return [];
  const rows: NativeFormRow[] = [
    {
      kind: "note",
      id: "available",
      testID: "instance-update",
      text: `Version ${available} is available`,
      tone: "default",
      symbol: "arrow.up.circle",
    },
  ];
  if (changes)
    rows.push({
      kind: "button",
      id: "changes",
      title: "What’s new",
      symbol: "arrow.up.right.square",
      onPress: () => void Linking.openURL(changes),
    });
  if (command)
    rows.push(...commandRows("Run on the server to update", command));
  return [{ id: "update", rows }];
}

/**
 * The version of the installation for its admins: a newer one with the
 * command that installs it, and whether the server looks for one.
 */
export function InstancePage(): React.JSX.Element {
  const { client, resources } = useSettings();
  const update = useResource(resources, "instance-update", () =>
    client.instance.getUpdate(),
  );
  const { data, reload } = update;
  const check = useSavedSwitch(async (enabled) => {
    update.set(await client.instance.changeUpdate({ check_enabled: enabled }));
  });
  // The number falls while somebody watches an update.
  usePolling(reload, 10000, Boolean(data?.finishing_runs));
  // The server was away: perhaps for an update.
  useEffect(
    () => client.realtime.onReconnect(() => void reload()),
    [client, reload],
  );
  const sections: NativeFormSection[] = data
    ? [
        ...refreshError("instance", update),
        versionSection(data),
        ...updateSections(data),
        ...(isDevelopment(data)
          ? []
          : [
              {
                id: "check",
                footer:
                  "Asks GitHub once a day. GitHub sees the address of this server.",
                rows: [
                  {
                    kind: "toggle" as const,
                    id: "check",
                    testID: "instance-update-check",
                    label: "Check for new versions",
                    ...check(data.check_enabled),
                  },
                ],
              },
            ]),
      ]
    : [];
  return (
    <SettingsPage
      title="Version"
      sections={sections}
      loading={!data && !update.error}
      empty={data ? undefined : loadFailure("the version", update)}
      onRefresh={reload}
      testID="settings-instance"
    />
  );
}
