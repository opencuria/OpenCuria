import React from "react";
import type {
  NativeFormItemRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { route } from "../../routes";
import { loadFailure, refreshError } from "../../sections";
import { useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePolling } from "../../usePolling";
import { useLatestMetrics, useRunners } from "./resources";
import { isInstanceRunner } from "@opencuria/chat-core/runnerAccess";
import { INSTANCE_RUNNER, metricsSummary, runnerConnection } from "./runners";

/**
 * The organization's runners and the instance runners that serve every
 * organization, with their load (admins).
 */
export function RunnersPage(): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const runners = useRunners();
  const online = (runners.data ?? []).filter(
    (runner) => runner.status === "online",
  );
  const metrics = useLatestMetrics(online.map((runner) => runner.id));
  usePolling(runners.reload, 10000, Boolean(runners.data));
  usePolling(metrics.reload, 60000, online.length > 0);

  const sections: NativeFormSection[] = runners.data?.length
    ? [
        {
          id: "runners",
          footer: "Runners execute workspaces and their AI coding agents.",
          rows: runners.data.map((runner): NativeFormItemRow => {
            const sample = metrics.data?.[runner.id];
            return {
              kind: "item",
              id: `runner-${runner.id}`,
              testID: `runner-${runner.id}`,
              title: runner.name || runner.id.slice(0, 8),
              subtitle: [
                isInstanceRunner(runner) ? INSTANCE_RUNNER : "",
                runnerConnection(runner),
                sample ? metricsSummary(sample) : "",
              ]
                .filter(Boolean)
                .join(" · "),
              symbol: "server.rack",
              tile: true,
              status: runner.status === "online" ? "positive" : "neutral",
              onPress: () => {
                navigation.push(route("runner", runner.id));
              },
            };
          }),
        },
      ]
    : [];
  const failure = runners.data ? undefined : loadFailure("runners", runners);
  const register = {
    title: "Register runner",
    symbol: "plus" as const,
    onPress: () => {
      navigation.push("runner-new");
    },
  };

  return (
    <SettingsPage
      title="Runners"
      sections={
        failure ? [] : [...refreshError("runners", runners), ...sections]
      }
      loading={!runners.data && !runners.error}
      onRefresh={async () => {
        await Promise.allSettled([runners.reload(), metrics.reload()]);
      }}
      empty={
        failure ?? {
          title: "No runners yet",
          description:
            "Register a runner to start provisioning workspaces for your AI coding agents.",
          symbol: "server.rack",
          action: { ...register, testID: "empty-register-runner" },
        }
      }
      primaryAction={{ ...register, testID: "register-runner" }}
      testID="settings-runners"
    />
  );
}
