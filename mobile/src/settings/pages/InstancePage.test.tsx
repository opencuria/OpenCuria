import { Linking } from "react-native";
import { act, fireEvent, screen } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import type {
  InstanceUpdate,
  InstanceUpdateInput,
} from "@opencuria/client/types/instance";
import { actAsync } from "../../ui/testing.fixtures";
import { mockClient, renderSettingsPage } from "../testUtils";
import { InstancePage } from "./InstancePage";

type Fixtures = typeof import("../../ui/testing.fixtures");

const mockToasts: { title: string }[] = [];
jest.mock("../../ui/toast", () => ({
  showToast: (toast: { title: string }) => mockToasts.push(toast),
}));
jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("react-native-safe-area-context", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").noSafeAreaInsets(),
);
jest.mock("expo-clipboard", () =>
  jest.requireActual<Fixtures>("../../ui/testing.fixtures").expoClipboard(),
);

const current: InstanceUpdate = {
  version: "1.4",
  available: null,
  changes_url: null,
  command: null,
  check_enabled: true,
  checked_at: null,
  finishing_runs: 0,
};
const COMMAND = "sudo opencuria update";
const newer: InstanceUpdate = {
  ...current,
  available: "1.5",
  changes_url: "https://github.com/opencuria/opencuria/releases/tag/v1.5",
  command: COMMAND,
};

beforeEach(() => {
  jest.useFakeTimers();
  mockToasts.length = 0;
});
afterEach(() => {
  jest.useRealTimers();
});

/** The page on a server that answers `server.update`. */
async function instancePage(update: InstanceUpdate) {
  const server = { update };
  let reconnected: () => void = () => undefined;
  const instance = {
    getUpdate: jest.fn(() => Promise.resolve(server.update)),
    changeUpdate: jest.fn((input: InstanceUpdateInput) =>
      Promise.resolve({ ...server.update, ...input }),
    ),
  };
  const view = renderSettingsPage(<InstancePage />, {
    client: mockClient({
      instance,
      realtime: {
        onReconnect: jest.fn((listener: () => void) => {
          reconnected = listener;
          return () => undefined;
        }),
      },
    }),
  });
  await actAsync(() => undefined);
  return {
    ...view,
    server,
    instance,
    reconnect: () =>
      actAsync(() => {
        reconnected();
      }),
  };
}

const check = () =>
  screen.getByRole("switch", { name: "Check for new versions" });

describe("InstancePage", () => {
  it("shows the version, and when it was last found to be the newest", async () => {
    const page = await instancePage({
      ...current,
      checked_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    });
    expect(screen.getByText("OpenCuria: 1.4")).toBeTruthy();
    expect(
      screen.getByText("No newer version found · checked 5m ago"),
    ).toBeTruthy();
    page.unmount();
    await instancePage(current);
    expect(screen.getByText("No newer version found")).toBeTruthy();
    expect(screen.queryByTestId("instance-update")).toBeNull();
  });

  it("offers the notes and the command of a newer version", async () => {
    const open = jest.spyOn(Linking, "openURL").mockResolvedValue(true);
    await instancePage(newer);
    expect(screen.getByText("Version 1.5 is available")).toBeTruthy();
    expect(screen.queryByText(/^No newer version/)).toBeNull();
    expect(
      screen.getByText(`Run on the server to update: ${COMMAND}`),
    ).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Copy command" }));
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith(COMMAND);
    expect(mockToasts).toEqual([{ title: "Copied", tone: "success" }]);
    fireEvent.press(screen.getByRole("button", { name: "What’s new" }));
    expect(open).toHaveBeenCalledWith(newer.changes_url);
    open.mockRestore();
  });

  it("names a newer version alone when nothing more is known", async () => {
    await instancePage({ ...newer, changes_url: null, command: null });
    expect(screen.getByText("Version 1.5 is available")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "What’s new" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy command" })).toBeNull();
  });

  it("never looks for versions newer than a local checkout", async () => {
    await instancePage({ ...current, version: "0.0-local" });
    expect(screen.getByText("OpenCuria: Development version")).toBeTruthy();
    expect(screen.queryByText(/^No newer version/)).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();
  });

  it("counts the runs that finish on the version before until none is left", async () => {
    const { server, instance } = await instancePage({
      ...current,
      finishing_runs: 2,
    });
    expect(
      screen.getByText("2 runs are still finishing on the previous version."),
    ).toBeTruthy();
    server.update = { ...current, finishing_runs: 1 };
    await act(() => jest.advanceTimersByTimeAsync(10_000));
    expect(
      screen.getByText("1 run is still finishing on the previous version."),
    ).toBeTruthy();
    server.update = current;
    await act(() => jest.advanceTimersByTimeAsync(10_000));
    expect(screen.queryByText(/on the previous version/)).toBeNull();
    // Nothing changes any more: nobody asks.
    const asked = instance.getUpdate.mock.calls.length;
    await act(() => jest.advanceTimersByTimeAsync(60_000));
    expect(instance.getUpdate).toHaveBeenCalledTimes(asked);
  });

  it("shows the new version once the server is back from its update", async () => {
    const page = await instancePage(newer);
    page.server.update = { ...current, version: "1.5" };
    await page.reconnect();
    expect(screen.getByText("OpenCuria: 1.5")).toBeTruthy();
    expect(screen.queryByTestId("instance-update")).toBeNull();
  });

  it("saves whether the server looks for new versions", async () => {
    const { instance } = await instancePage(current);
    expect(check()).toBeChecked();
    fireEvent.press(check());
    expect(instance.changeUpdate).toHaveBeenCalledWith({
      check_enabled: false,
    });
    await actAsync(() => undefined);
    expect(check()).not.toBeChecked();
    expect(screen.queryByText(/^No newer version/)).toBeNull();
    instance.changeUpdate.mockRejectedValueOnce(new Error("Not allowed."));
    await actAsync(() => {
      fireEvent.press(check());
    });
    expect(check()).not.toBeChecked();
    expect(mockToasts).toMatchObject([
      { title: "Setting not saved", message: "Not allowed." },
    ]);
  });

  it("says why the version cannot load, and keeps the last known one", async () => {
    const getUpdate = jest.fn<Promise<InstanceUpdate>, []>();
    getUpdate.mockRejectedValueOnce(new Error("Down."));
    renderSettingsPage(<InstancePage />, {
      client: mockClient({ instance: { getUpdate } }),
    });
    await actAsync(() => undefined);
    expect(screen.getByText("Couldn’t load the version")).toBeTruthy();
    getUpdate.mockResolvedValueOnce({ ...current, finishing_runs: 1 });
    await actAsync(() => {
      fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    });
    expect(screen.getByText("OpenCuria: 1.4")).toBeTruthy();
    getUpdate.mockRejectedValue(new Error("Down again."));
    await act(() => jest.advanceTimersByTimeAsync(10_000));
    expect(screen.getByText("Down again.")).toBeTruthy();
    expect(screen.getByText("OpenCuria: 1.4")).toBeTruthy();
  });
});
