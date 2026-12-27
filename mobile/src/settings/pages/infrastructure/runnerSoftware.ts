/** The version of a runner the user manages, and its update. */
import { useState } from "react";
import type { Runner } from "@opencuria/client/types/runners";
import {
  isRunnerUpdating,
  runnerUpdateNotice,
  runnerVersionLabel,
  type RunnerUpdateNotice,
} from "@opencuria/chat-core/runnerUpdate";
import type {
  NativeFormRow,
  NativeFormSection,
  NativeFormTone,
} from "../../../ui/NativeForm.types";
import { showFailure, useSavedSwitch, type PageActions } from "../../feedback";
import { useSettings } from "../../SettingsContext";
import { commandRows } from "../commandRows";
import { replaceRunner, type useRunners } from "./resources";

const TONES: Record<RunnerUpdateNotice["tone"], NativeFormTone> = {
  info: "default",
  busy: "muted",
  warning: "warning",
  danger: "danger",
};

/** The chip of a runner's list entry; the runner's page tells the rest. */
export function softwareBadge(runner: Runner): string | undefined {
  const notice = runnerUpdateNotice(runner);
  if (!notice) return undefined;
  if (notice.tone === "busy") return "Updating";
  if (notice.tone === "danger") return "Update failed";
  return notice.tone === "warning" ? "Too old" : "Update";
}

/** The switch and the button of the software section. */
interface SoftwareHandlers {
  autoUpdate: ReturnType<typeof useSavedSwitch>;
  start: () => void;
  busy: string | null;
  /** The update ended while the page was open; later the version says it. */
  finished: boolean;
}

function useFinishedUpdate(runner: Runner | undefined): boolean {
  const update = runner?.update ?? null;
  const [seen, setSeen] = useState({ update, finished: false });
  if (seen.update === update) return seen.finished;
  const finished =
    update?.state === "done" &&
    (seen.finished || isRunnerUpdating(seen.update));
  setSeen({ update, finished });
  return finished;
}

/** Starting a runner's update, and whether it takes new versions by itself. */
export function useRunnerSoftware(
  runnerId: string,
  {
    runners,
    runner,
  }: { runners: ReturnType<typeof useRunners>; runner: Runner | undefined },
  { busy, track }: Pick<PageActions, "busy" | "track">,
): SoftwareHandlers {
  const { client } = useSettings();
  const autoUpdate = useSavedSwitch(async (enabled) => {
    replaceRunner(
      runners,
      await client.runners.update(runnerId, { auto_update: enabled }),
    );
  });
  const start = () =>
    track("update", async () => {
      try {
        replaceRunner(runners, await client.runners.startUpdate(runnerId));
      } catch (cause) {
        showFailure("Update not started", cause);
        // What the page showed allowed it; the runner has moved on.
        await runners.reload();
      }
    });
  return {
    autoUpdate,
    start: () => void start(),
    busy,
    finished: useFinishedUpdate(runner),
  };
}

/** What to say about the update now, with what starts it. */
function noticeRows(
  notice: RunnerUpdateNotice,
  { start, busy }: SoftwareHandlers,
): NativeFormRow[] {
  const { tone, text, action, command } = notice;
  const rows: NativeFormRow[] = [
    {
      kind: "note",
      id: "update",
      testID: "runner-update",
      text,
      tone: TONES[tone],
      ...(tone === "busy"
        ? { busy: true }
        : {
            symbol:
              tone === "info" ? "arrow.up.circle" : "exclamationmark.triangle",
          }),
    },
  ];
  if (action)
    rows.push({
      kind: "button",
      id: "start-update",
      testID: "runner-update-start",
      title: action === "retry" ? "Try again" : "Update",
      symbol: action === "retry" ? "arrow.clockwise" : "arrow.down.circle",
      busy: busy === "update",
      disabled: Boolean(busy),
      onPress: start,
    });
  if (command)
    rows.push(...commandRows("Run on the runner host to update it", command));
  return rows;
}

/** A runner's version, its update and the switch for updates by itself. */
export function softwareSections(
  runner: Runner,
  handlers: SoftwareHandlers,
): NativeFormSection[] {
  const { update } = runner;
  if (!update) return [];
  const rows: NativeFormRow[] = [
    {
      kind: "value",
      id: "version",
      testID: "runner-version",
      label: "Software",
      value: runnerVersionLabel(runner) || "Version unknown",
    },
  ];
  const notice = runnerUpdateNotice(runner);
  if (notice) rows.push(...noticeRows(notice, handlers));
  else if (handlers.finished && runner.version)
    rows.push({
      kind: "note",
      id: "update",
      testID: "runner-update",
      text: `Updated to ${runner.version}`,
      tone: "success",
      symbol: "checkmark.circle.fill",
    });
  rows.push({
    kind: "toggle",
    id: "auto-update",
    testID: "runner-auto-update",
    label: "Update automatically",
    subtitle: "Follow every update of OpenCuria",
    ...handlers.autoUpdate(update.auto_update),
  });
  return [{ id: "software", rows }];
}
