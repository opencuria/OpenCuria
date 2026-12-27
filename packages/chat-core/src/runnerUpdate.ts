/**
 * What the runner cards of the web and native settings say about a runner's
 * version and its update. The server decides what is possible; this only words
 * it.
 */
import type { components } from "./generated/openapi";
import { INSTALL_SCRIPT_URL } from "./installer";

type Runner = Pick<
  components["schemas"]["RunnerOut"],
  "status" | "version" | "connected_at" | "update"
>;
type RunnerUpdate = NonNullable<Runner["update"]>;

export interface RunnerUpdateNotice {
  tone: "info" | "busy" | "warning" | "danger";
  text: string;
  /** What starts the update from here. */
  action: "update" | "retry" | null;
  /** What to run on the runner's host where only that helps. */
  command: string | null;
}

/** A local checkout: it is never too old and never updated. */
export const DEVELOPMENT_VERSION = "0.0-local";

/** Empty when nobody may or can say it. */
export function runnerVersionLabel(runner: Runner): string {
  if (runner.version === DEVELOPMENT_VERSION) return "Development version";
  if (runner.version) return `Version ${runner.version}`;
  // Runners tell their version since 1.0; who does not manage one never sees it.
  return runner.update && runner.connected_at ? "Version before 1.0" : "";
}

/** Whether an update is under way. */
export function isRunnerUpdating(update: RunnerUpdate | null): boolean {
  return (
    update?.state === "waiting" ||
    update?.state === "preparing" ||
    update?.state === "switching"
  );
}

function progress(update: RunnerUpdate): string {
  const target = update.target ?? update.available ?? "the new version";
  if (update.state === "waiting")
    return `Update to ${target} starts after the running image build`;
  return update.state === "preparing"
    ? `Preparing the update to ${target}…`
    : `Switching to ${target}…`;
}

/** What to run on the host of a runner that cannot update itself. */
function hostCommand(runner: Runner): string | null {
  // LEGACY(runner-without-capabilities): its host has no installer of its own.
  if (!runner.version)
    return `curl -fsSL ${INSTALL_SCRIPT_URL} | sudo bash -s -- update`;
  // One that is away may well update itself once it is back.
  return runner.status === "online" ? "sudo opencuria update" : null;
}

/** What starts the update now, if anything does. */
function wayToUpdate(
  runner: Runner,
  update: RunnerUpdate,
): Pick<RunnerUpdateNotice, "action" | "command"> {
  return update.can_update
    ? { action: "update", command: null }
    : { action: null, command: hostCommand(runner) };
}

/** What to say about the update of `runner` now; null: nothing. */
export function runnerUpdateNotice(runner: Runner): RunnerUpdateNotice | null {
  const { update } = runner;
  if (!update) return null;
  if (isRunnerUpdating(update))
    return {
      tone: "busy",
      text: progress(update),
      action: null,
      command: null,
    };
  if (!update.available) return null;
  const way = wayToUpdate(runner, update);
  // The failure of another version says nothing about this one.
  if (update.state === "failed" && update.target === update.available)
    return {
      tone: "danger",
      text: [`Update to ${update.target} failed.`, update.reason ?? ""]
        .join(" ")
        .trim(),
      command: way.command,
      action: way.action && "retry",
    };
  if (update.too_old)
    return {
      tone: "warning",
      text: `Too old for this OpenCuria. It may not work reliably until it is updated to ${update.available}.`,
      ...way,
    };
  return {
    tone: "info",
    text: `Update to ${update.available} available`,
    ...way,
  };
}
