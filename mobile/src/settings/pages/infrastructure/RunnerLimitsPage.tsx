import React, { useState } from "react";
import type { Runner } from "@opencuria/client/types/runners";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { loadFailure } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { useRunner, useRunnerMetrics } from "./resources";
import {
  QEMU_RESOURCES,
  capCeiling,
  formatResource,
  hostCapacity,
  initialCap,
  qemuLimitsForm,
  qemuLimitsPayload,
  qemuLimitsValid,
  setQemuBound,
  type QemuLimitsForm,
  type QemuRange,
  type QemuResource,
} from "./runners";

const RESOURCES: QemuResource[] = ["vcpus", "memory", "disk"];
const BOUNDS: [keyof QemuRange, string][] = [
  ["min", "Minimum"],
  ["default", "Default"],
  ["max", "Maximum"],
];

type SetForm = (form: QemuLimitsForm) => void;

/** Minimum, default and maximum of one resource per workspace. */
function rangeSection(
  resource: QemuResource,
  form: QemuLimitsForm,
  setForm: SetForm,
): NativeFormSection {
  const spec = QEMU_RESOURCES[resource];
  const range = form.ranges[resource];
  return {
    id: `range-${resource}`,
    title: `${spec.label} per workspace`,
    rows: BOUNDS.map(([bound, label]) => ({
      kind: "stepper",
      id: `${resource}-${bound}`,
      label,
      value: range[bound],
      min: bound === "default" ? range.min : spec.floor,
      max: bound === "default" ? range.max : spec.ceiling,
      step: spec.step,
      format: (value: number) => formatResource(resource, value),
      onChange: (value: number) => {
        setForm({
          ...form,
          ranges: {
            ...form.ranges,
            [resource]: setQemuBound(range, bound, value),
          },
        });
      },
    })),
  };
}

function capFooter(resource: QemuResource, host: number | null) {
  return (
    [
      resource === "disk"
        ? "Stopped workspaces and retained disks also count."
        : "",
      host && resource !== "vcpus"
        ? `Host: ${formatResource(resource, host)}.`
        : "",
    ]
      .filter(Boolean)
      .join(" ") || undefined
  );
}

/** An optional total of one resource across the runner's active workspaces. */
function capSection(
  resource: QemuResource,
  form: QemuLimitsForm,
  host: number | null,
  setForm: SetForm,
): NativeFormSection {
  const spec = QEMU_RESOURCES[resource];
  const cap = form.caps[resource];
  const setCap = (value: number | null) => {
    setForm({ ...form, caps: { ...form.caps, [resource]: value } });
  };
  const unlimited: NativeFormRow = {
    kind: "toggle",
    id: `${resource}-unlimited`,
    label: "Unlimited",
    value: cap === null,
    onChange: (on: boolean) => {
      setCap(on ? null : initialCap(form.ranges[resource], resource));
    },
  };
  return {
    id: `cap-${resource}`,
    title: `${spec.label} across active workspaces`,
    footer: capFooter(resource, host),
    rows:
      cap === null
        ? [unlimited]
        : [
            unlimited,
            {
              kind: "stepper",
              id: `${resource}-cap`,
              label: "Total",
              value: cap,
              min: spec.floor,
              max: capCeiling(form, resource, host),
              step: spec.step,
              format: (value: number) => formatResource(resource, value),
              onChange: setCap,
            },
          ],
  };
}

/** Saves the limits; the runner list shows them afterwards. */
function useSaveLimits(runners: ReturnType<typeof useRunner>["runners"]) {
  const { client } = useSettings();
  const navigation = useSettingsNavigation();
  const [busy, setBusy] = useState(false);
  const save = async (runner: Runner, form: QemuLimitsForm) => {
    setBusy(true);
    try {
      const saved = await client.runners.update(
        runner.id,
        qemuLimitsPayload(form),
      );
      runners.set((current) =>
        (current ?? []).map((entry) => (entry.id === saved.id ? saved : entry)),
      );
      showToast({
        title: "Runner updated",
        message: "QEMU limits and defaults were saved.",
        tone: "success",
      });
      navigation.pop();
    } catch (cause) {
      showToast({
        title: "Update failed",
        message: errorMessage(cause, "Failed to update runner limits."),
        tone: "error",
      });
    } finally {
      setBusy(false);
    }
  };
  return { busy, save };
}

function limitSections(
  form: QemuLimitsForm,
  host: (resource: QemuResource) => number | null,
  setForm: SetForm,
): NativeFormSection[] {
  return [
    ...RESOURCES.map((resource) => rangeSection(resource, form, setForm)),
    ...RESOURCES.map((resource) =>
      capSection(resource, form, host(resource), setForm),
    ),
  ];
}

const UNAVAILABLE = {
  title: "Runner unavailable",
  description: "This runner no longer exists.",
  symbol: "exclamationmark.triangle",
} as const;

/** Per-workspace defaults and limits of a runner and optional totals (admins). */
export function RunnerLimitsPage({
  runnerId,
}: {
  runnerId: string;
}): React.JSX.Element {
  const { runners, runner } = useRunner(runnerId);
  const metrics = useRunnerMetrics(runnerId);
  // The stored limits until the first change.
  const [edited, setForm] = useState<QemuLimitsForm | null>(null);
  const form = edited ?? (runner ? qemuLimitsForm(runner) : null);
  const { busy, save } = useSaveLimits(runners);
  const valid = form !== null && qemuLimitsValid(form);

  const sections =
    form && runner
      ? limitSections(
          form,
          (resource) => hostCapacity(resource, runner, metrics.data),
          setForm,
        )
      : [];

  return (
    <SettingsPage
      title="QEMU limits"
      sections={sections}
      loading={!form && !runners.data && !runners.error}
      empty={loadFailure("runner limits", runners) ?? UNAVAILABLE}
      primaryAction={{
        title: "Save",
        onPress: () => {
          if (runner && form && valid) void save(runner, form);
        },
        busy,
        disabled: !valid || busy,
        testID: "save-runner-limits",
      }}
      testID="settings-runner-limits"
    />
  );
}
