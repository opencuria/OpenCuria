import React, { useState } from "react";
import { Alert } from "react-native";
import type {
  OperationDisposition,
  OperationInspection,
} from "@opencuria/client/types/runners";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { useResource } from "../../resources";
import { errorMessage } from "../../../state/errors";
import { loadFailure, refreshError } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { invalidateRunnerStorage } from "./resources";
import { DISPOSITION_TITLES } from "./runners";

const CLOSE: OperationDisposition = "acknowledge_interrupted";

/** Resolves the operation; closing an interrupted one asks first. */
function useDisposition(operationId: string) {
  const { client, resources } = useSettings();
  const navigation = useSettingsNavigation();
  const [busy, setBusy] = useState<OperationDisposition | null>(null);
  const dispose = async (action: OperationDisposition) => {
    setBusy(action);
    try {
      await client.runners.disposeOperation(operationId, action);
      invalidateRunnerStorage(resources);
      showToast({ title: DISPOSITION_TITLES[action], tone: "success" });
      navigation.pop();
    } catch (cause) {
      showToast({
        title: "The operation could not be resolved",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(null);
    }
  };
  const choose = (action: OperationDisposition) => {
    if (action !== CLOSE) {
      void dispose(action);
      return;
    }
    Alert.alert(
      "Close interrupted operation?",
      "This releases the block on further changes and keeps existing resources. The workspace will not be restarted or repaired.",
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Close operation",
          style: "destructive",
          onPress: () => void dispose(action),
        },
      ],
    );
  };
  /** The button of one permitted resolution. */
  const button = (action: OperationDisposition): NativeFormRow => ({
    kind: "button",
    id: action,
    testID: `dispose-${action}`,
    title: DISPOSITION_TITLES[action],
    symbol: action === "retry" ? "arrow.clockwise" : undefined,
    destructive: action === CLOSE,
    busy: busy === action,
    disabled: Boolean(busy),
    onPress: () => {
      choose(action);
    },
  });
  return button;
}

function operationSections(
  data: OperationInspection,
  button: (action: OperationDisposition) => NativeFormRow,
): NativeFormSection[] {
  const status: NativeFormSection = {
    id: "status",
    footer:
      data.review_message ||
      "Status could not be verified. Check the runner connection and see Details.",
    rows: [
      {
        kind: "value",
        id: "state",
        label: "Status",
        value: data.status.replaceAll("_", " "),
      },
      {
        kind: "value",
        id: "phase",
        label: "Phase",
        value: data.phase.replaceAll("_", " "),
      },
      ...data.permitted_actions
        .filter((action) => action !== CLOSE)
        .map(button),
    ],
  };
  const details: NativeFormSection = {
    id: "details",
    title: "Details",
    rows: [
      ...(data.diagnostic
        ? [
            {
              kind: "value" as const,
              id: "diagnostic",
              label: "Diagnostic",
              value: data.diagnostic,
              stacked: true,
            },
          ]
        : []),
      {
        kind: "value",
        id: "evidence",
        label: "Evidence",
        value: JSON.stringify(data.evidence, null, 2),
        monospace: true,
      },
    ],
  };
  // Closing the operation is destructive: it stands alone, last.
  return data.permitted_actions.includes(CLOSE)
    ? [status, details, { id: "close", rows: [button(CLOSE)] }]
    : [status, details];
}

/** The verified state of a runner operation and the resolutions it allows. */
export function RunnerOperationPage({
  operationId,
}: {
  operationId: string;
}): React.JSX.Element {
  const { client, resources } = useSettings();
  const inspection = useResource(
    resources,
    `runner-operation:${operationId}`,
    () => client.runners.inspectOperation(operationId),
  );
  const button = useDisposition(operationId);
  const data = inspection.data;
  const sections = data ? operationSections(data, button) : [];
  const failure = data ? undefined : loadFailure("operation", inspection);

  return (
    <SettingsPage
      title="Operation"
      sections={
        failure ? [] : [...refreshError("operation", inspection), ...sections]
      }
      empty={failure}
      loading={!data && !inspection.error}
      onRefresh={inspection.reload}
      testID="settings-runner-operation"
    />
  );
}
