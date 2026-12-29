import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import type { Runner } from "@opencuria/client/types/runners";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { actAsync } from "../../../ui/testing.fixtures";
import { RunnerPage } from "./RunnerPage";
import { softwareBadge } from "./runnerSoftware";
import { runner, storage, updatable } from "./infrastructure.fixtures";

const mockToasts: { title: string; message?: string }[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: { title: string }) => mockToasts.push(toast),
}));

type Fixtures = typeof import("../../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest
    .requireActual<Fixtures>("../../../ui/testing.fixtures")
    .lucideIconsHidden(),
);

jest.mock("react-native-safe-area-context", () =>
  jest
    .requireActual<Fixtures>("../../../ui/testing.fixtures")
    .noSafeAreaInsets(),
);

jest.mock("expo-clipboard", () =>
  jest.requireActual<Fixtures>("../../../ui/testing.fixtures").expoClipboard(),
);

beforeEach(() => {
  mockToasts.length = 0;
});

/** The runner's page on a server that lists `server.runner` when asked. */
async function runnerPage(listed: Runner) {
  const server = { runner: listed };
  const events = new Map<string, () => void>();
  const api = {
    list: jest.fn(() => Promise.resolve([server.runner])),
    latestMetrics: jest.fn(() => Promise.resolve(null)),
    storage: jest.fn(() => Promise.resolve(storage)),
    startUpdate: jest.fn<Promise<Runner>, [string]>(),
    update: jest.fn<Promise<Runner>, [string, object]>(),
  };
  const view = renderSettingsPage(<RunnerPage runnerId={listed.id} />, {
    client: mockClient({
      runners: api,
      realtime: {
        on: jest.fn((event: string, listener: () => void) => {
          events.set(event, listener);
          return () => events.delete(event);
        }),
      },
    }),
  });
  await screen.findByText(/^Connection: Online/);
  return {
    ...view,
    server,
    api,
    events,
    /** The server tells that the update went on. */
    goesOn: (update: Parameters<typeof updatable>[0], version = "1.4") => {
      server.runner = updatable(update, { version });
      return actAsync(() => {
        events.get("runner:update_changed")?.();
      });
    },
  };
}

const start = () => screen.getByTestId("runner-update-start");
const startShown = () => screen.queryByTestId("runner-update-start") !== null;

describe("a runner's software", () => {
  it("shows the version, and nothing to whom the runner's update is not told", async () => {
    const page = await runnerPage(updatable({ available: null }));
    expect(screen.getByText("Software: Version 1.4")).toBeTruthy();
    expect(startShown()).toBe(false);
    page.unmount();
    await runnerPage({ ...runner, version: null, update: null });
    expect(screen.queryByText(/^Software/)).toBeNull();
    expect(screen.queryByText("Update automatically")).toBeNull();
  });

  it("follows an update from its start to its end", async () => {
    const page = await runnerPage(updatable());
    expect(screen.getByText("Update to 1.5 available")).toBeTruthy();
    page.api.startUpdate.mockResolvedValueOnce(
      updatable({ state: "waiting", target: "1.5" }),
    );
    fireEvent.press(start());
    expect(
      await screen.findByText(
        "Update to 1.5 starts after the running image build",
      ),
    ).toBeTruthy();
    expect(page.api.startUpdate).toHaveBeenCalledWith("r1");
    expect(startShown()).toBe(false);
    await page.goesOn({ state: "preparing", target: "1.5" });
    expect(screen.getByText("Preparing the update to 1.5…")).toBeTruthy();
    await page.goesOn({ state: "switching", target: "1.5" });
    expect(screen.getByText("Switching to 1.5…")).toBeTruthy();
    await page.goesOn({ state: "done", available: null }, "1.5");
    expect(screen.getByText("Updated to 1.5")).toBeTruthy();
    expect(screen.getByText("Software: Version 1.5")).toBeTruthy();
    // Another look at the same state keeps the confirmation.
    await page.goesOn({ state: "done", available: null }, "1.5");
    expect(screen.getByText("Updated to 1.5")).toBeTruthy();
    page.unmount();
    expect(page.events.size).toBe(0);
  });

  it("does not confirm an update that ended before the page opened", async () => {
    await runnerPage(updatable({ state: "done", available: null }));
    expect(screen.queryByText(/^Updated to/)).toBeNull();
  });

  it("says why an update failed and starts it again", async () => {
    const page = await runnerPage(
      updatable({
        state: "failed",
        target: "1.5",
        reason: "Not enough free disk space.",
      }),
    );
    expect(
      screen.getByText("Update to 1.5 failed. Not enough free disk space."),
    ).toBeTruthy();
    page.api.startUpdate.mockResolvedValueOnce(
      updatable({ state: "preparing", target: "1.5" }),
    );
    fireEvent.press(screen.getByRole("button", { name: "Try again" }));
    expect(
      await screen.findByText("Preparing the update to 1.5…"),
    ).toBeTruthy();
  });

  it("shows where the runner is when its update is refused", async () => {
    const page = await runnerPage(updatable());
    page.server.runner = updatable({ state: "switching", target: "1.5" });
    page.api.startUpdate.mockRejectedValueOnce(
      new Error("The runner updates already."),
    );
    fireEvent.press(start());
    expect(await screen.findByText("Switching to 1.5…")).toBeTruthy();
    expect(mockToasts).toEqual([
      {
        title: "Update not started",
        message: "The runner updates already.",
        tone: "error",
      },
    ]);
  });

  it("gives the command for the host when the runner cannot update itself", async () => {
    await runnerPage(updatable({ can_update: false, too_old: true }));
    expect(screen.getByText(/^Too old for this OpenCuria/)).toBeTruthy();
    expect(startShown()).toBe(false);
    expect(
      screen.getByText(
        "Run on the runner host to update it: sudo opencuria update",
      ),
    ).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Copy command" }));
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith(
      "sudo opencuria update",
    );
  });

  it("saves whether the runner follows every update", async () => {
    const page = await runnerPage(updatable());
    const toggle = () =>
      screen.getByRole("switch", { name: "Update automatically" });
    expect(toggle()).not.toBeChecked();
    page.api.update.mockResolvedValueOnce(updatable({ auto_update: true }));
    fireEvent.press(toggle());
    expect(page.api.update).toHaveBeenCalledWith("r1", { auto_update: true });
    await waitFor(() => {
      expect(toggle()).toBeEnabled();
    });
    expect(toggle()).toBeChecked();
  });
});

describe("softwareBadge", () => {
  it.each([
    ["nothing for a current runner", { available: null }, undefined],
    ["an update", {}, "Update"],
    ["one under way", { state: "preparing" }, "Updating"],
    ["a failed one", { state: "failed", target: "1.5" }, "Update failed"],
    ["a runner that is too old", { too_old: true }, "Too old"],
  ] as const)("names %s", (_, update, badge) => {
    expect(softwareBadge(updatable(update))).toBe(badge);
  });
});
