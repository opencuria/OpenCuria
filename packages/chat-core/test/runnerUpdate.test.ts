import { describe, expect, it } from "vitest";
import {
  isRunnerUpdating,
  runnerUpdateNotice,
  runnerVersionLabel,
} from "../src/runnerUpdate";

type Runner = Parameters<typeof runnerUpdateNotice>[0];
type Update = NonNullable<Runner["update"]>;

function runner(update: Partial<Update> = {}, facts: Partial<Runner> = {}) {
  return {
    status: "online",
    version: "1.43",
    connected_at: "2026-12-25T10:00:00Z",
    update: {
      available: "1.44",
      state: "",
      target: null,
      reason: null,
      too_old: false,
      can_update: true,
      auto_update: false,
      ...update,
    },
    ...facts,
  } satisfies Runner;
}

const TOO_OLD =
  "Too old for this OpenCuria. It may not work reliably until it is updated to 1.44.";

describe("runnerVersionLabel", () => {
  it.each<[string, Partial<Runner>, string]>([
    ["a release", { version: "1.43" }, "Version 1.43"],
    ["a checkout", { version: "0.0-local" }, "Development version"],
    ["one from before versions", { version: null }, "Version before 1.0"],
    ["one that never came", { version: null, connected_at: null }, ""],
    ["one of somebody else", { version: null, update: null }, ""],
  ])("names the version of %s", (_name, facts, label) => {
    expect(runnerVersionLabel(runner({}, facts))).toBe(label);
  });
});

describe("runnerUpdateNotice", () => {
  it.each<[string, Runner, ReturnType<typeof runnerUpdateNotice>]>([
    ["who does not manage it", runner({}, { update: null }), null],
    [
      "one that is up to date",
      runner({ available: null, state: "done", target: "1.43" }),
      null,
    ],
    [
      "a failure that somebody repaired on the host",
      runner({ available: null, state: "failed", target: "1.44" }),
      null,
    ],
    [
      "one that is behind",
      runner(),
      {
        tone: "info",
        text: "Update to 1.44 available",
        action: "update",
        command: null,
      },
    ],
    [
      "one that is behind and away",
      runner({ can_update: false }, { status: "offline" }),
      {
        tone: "info",
        text: "Update to 1.44 available",
        action: null,
        command: null,
      },
    ],
    [
      "one that cannot update itself",
      runner({ can_update: false }),
      {
        tone: "info",
        text: "Update to 1.44 available",
        action: null,
        command: "sudo opencuria update",
      },
    ],
    [
      "one of another major version",
      runner({ too_old: true }),
      { tone: "warning", text: TOO_OLD, action: "update", command: null },
    ],
    [
      // LEGACY(runner-without-capabilities)
      "one from before 1.0, even while it is away",
      runner(
        { too_old: true, can_update: false },
        { version: null, status: "offline" },
      ),
      {
        tone: "warning",
        text: TOO_OLD,
        action: null,
        command:
          "curl -fsSL https://opencuria.dev/install.sh | sudo bash -s -- update",
      },
    ],
    [
      "one that builds an image first",
      runner({ state: "waiting", target: "1.44", can_update: false }),
      {
        tone: "busy",
        text: "Update to 1.44 starts after the running image build",
        action: null,
        command: null,
      },
    ],
    [
      "one that prepares",
      runner({ state: "preparing", target: "1.44", can_update: false }),
      {
        tone: "busy",
        text: "Preparing the update to 1.44…",
        action: null,
        command: null,
      },
    ],
    [
      "one that restarts",
      runner(
        { state: "switching", target: "1.44", can_update: false },
        { status: "offline" },
      ),
      { tone: "busy", text: "Switching to 1.44…", action: null, command: null },
    ],
    [
      "one that updates to a version it did not name",
      runner({ state: "switching", available: null, can_update: false }),
      {
        tone: "busy",
        text: "Switching to the new version…",
        action: null,
        command: null,
      },
    ],
    [
      "a failed one",
      runner({ state: "failed", target: "1.44", reason: "Disk is full." }),
      {
        tone: "danger",
        text: "Update to 1.44 failed. Disk is full.",
        action: "retry",
        command: null,
      },
    ],
    [
      "a failed one that did not come back",
      runner(
        { state: "failed", target: "1.44", can_update: false },
        { status: "offline" },
      ),
      {
        tone: "danger",
        text: "Update to 1.44 failed.",
        action: null,
        command: null,
      },
    ],
    [
      "one that failed at an older version",
      runner({ state: "failed", target: "1.43", reason: "Disk is full." }),
      {
        tone: "info",
        text: "Update to 1.44 available",
        action: "update",
        command: null,
      },
    ],
  ])("says what matters about %s", (_name, facts, notice) => {
    expect(runnerUpdateNotice(facts)).toEqual(notice);
  });

  it("knows when an update is under way", () => {
    expect(isRunnerUpdating(null)).toBe(false);
    expect(isRunnerUpdating(runner({ state: "done" }).update)).toBe(false);
    expect(isRunnerUpdating(runner({ state: "switching" }).update)).toBe(true);
  });
});
