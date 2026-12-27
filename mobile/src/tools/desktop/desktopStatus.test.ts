import { describe, expect, it } from "vitest";
import {
  desktopStatus,
  screenNotice,
  type ConnectionFacts,
} from "./desktopStatus";

function facts(change: Partial<ConnectionFacts> = {}): ConnectionFacts {
  return {
    stopped: false,
    startupFailed: false,
    startupError: null,
    recoveryError: false,
    connected: false,
    computerUseActive: false,
    userControl: false,
    ownControl: false,
    viewerStatus: "connecting",
    proxyUrl: null,
    ...change,
  };
}

describe("desktop status", () => {
  it("names each stage of the connection", () => {
    expect(desktopStatus(facts())).toEqual({
      label: "Starting…",
      tone: "muted",
      busy: true,
    });
    expect(desktopStatus(facts({ proxyUrl: "/ws/" })).label).toBe(
      "Connecting…",
    );
    expect(
      desktopStatus(facts({ proxyUrl: "/ws/", viewerStatus: "disconnected" })),
    ).toMatchObject({ label: "Reconnecting…", tone: "warning" });
    expect(desktopStatus(facts({ connected: true }))).toMatchObject({
      label: "Connected",
      tone: "success",
      busy: false,
    });
    expect(
      desktopStatus(facts({ connected: true, computerUseActive: true })).label,
    ).toBe("Computer Use is in control");
    expect(desktopStatus(facts({ recoveryError: true })).tone).toBe("danger");
    expect(desktopStatus(facts({ stopped: true })).label).toBe("Stopped");
  });

  it("names who controls the connected desktop", () => {
    const control = (change: Partial<ConnectionFacts>) =>
      desktopStatus(
        facts({ connected: true, computerUseActive: true, ...change }),
      );
    expect(control({ userControl: true, ownControl: true })).toEqual({
      label: "You have control; agents wait",
      tone: "success",
      busy: false,
    });
    expect(control({ userControl: true })).toMatchObject({
      label: "Someone else has control",
      tone: "warning",
    });
    // Control matters only once connected.
    expect(desktopStatus(facts({ ownControl: true })).label).toBe("Starting…");
  });

  it("covers the screen until it is connected", () => {
    expect(screenNotice(facts({ connected: true }))).toBeNull();
    expect(screenNotice(facts({ stopped: true }))?.kind).toBe("stopped");
    expect(
      screenNotice(facts({ startupFailed: true, startupError: "No runner" })),
    ).toEqual({
      kind: "failed",
      title: "Desktop connection failed",
      detail: "No runner",
    });
    expect(screenNotice(facts({ recoveryError: true }))).toMatchObject({
      kind: "failed",
      title: "The desktop cannot be reached. Trying again…",
    });
    expect(screenNotice(facts({ viewerStatus: "disconnected" }))?.title).toBe(
      "Desktop disconnected. Reconnecting…",
    );
  });
});
