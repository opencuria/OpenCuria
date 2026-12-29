import React, { useState } from "react";
import type { NativeFormRow } from "../../../ui/NativeForm.types";
import { useStoredText } from "../../resources";
import { route } from "../../routes";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { TextPage } from "../TextPage";
import { useRunners } from "./resources";
import { showFailure, showSuccess } from "../../feedback";

const runnerToken = (id: string) => `runner-token:${id}`;

/** Instance admins may register a runner that serves all organizations. */
function instanceRows(
  shown: boolean,
  instance: boolean,
  onChange: (value: boolean) => void,
): NativeFormRow[] {
  if (!shown) return [];
  return [
    {
      kind: "toggle",
      id: "runner-instance",
      label: "Instance runner",
      subtitle: "Serves all organizations",
      value: instance,
      onChange,
    },
  ];
}

/** Registers a runner; its API token is shown once on the next page. */
export function NewRunnerPage(): React.JSX.Element {
  const { client, resources, isInstanceAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const runners = useRunners();
  const [name, setName] = useState("");
  const [instance, setInstance] = useState(false);
  const [busy, setBusy] = useState(false);
  const register = async () => {
    setBusy(true);
    try {
      const created = await client.runners.create({
        name: name.trim(),
        ...(instance ? { instance } : {}),
      });
      resources.set(runnerToken(created.id), created.api_token);
      void runners.reload();
      showSuccess(
        "Runner registered",
        `Runner "${created.name || created.id}" created successfully.`,
      );
      navigation.replace(route("runner-token", created.id));
    } catch (cause) {
      showFailure("Registration failed", cause);
    } finally {
      setBusy(false);
    }
  };
  return (
    <SettingsPage
      title="Register runner"
      sections={[
        {
          id: "runner",
          footer:
            "You receive an API token for the runner. It is shown only once.",
          rows: [
            {
              kind: "text",
              id: "runner-name",
              label: "Name (optional)",
              placeholder: "e.g. dev-runner-01",
              value: name,
              autoFocus: true,
              onChange: setName,
              onSubmit: () => void register(),
            },
            ...instanceRows(isInstanceAdmin, instance, setInstance),
          ],
        },
      ]}
      primaryAction={{
        title: "Register",
        onPress: () => void register(),
        busy,
        disabled: busy,
        testID: "create-runner",
      }}
      testID="settings-new-runner"
    />
  );
}

/** A new runner's API token, shown once. */
export function RunnerTokenPage({
  runnerId,
}: {
  runnerId: string;
}): React.JSX.Element {
  const { resources } = useSettings();
  const navigation = useSettingsNavigation();
  const token = useStoredText(resources, runnerToken(runnerId));
  return (
    <TextPage
      title="Runner token"
      label="API token"
      text={token ?? ""}
      emptyText="The token is no longer shown. Register the runner again if you did not save it."
      notice="Save this API token now. It will not be shown again."
      copyTitle="Copy token"
      primaryAction={{
        title: "Done",
        onPress: () => {
          resources.set(runnerToken(runnerId), "");
          navigation.pop();
        },
        testID: "runner-token-done",
      }}
      testID="settings-runner-token"
    />
  );
}
