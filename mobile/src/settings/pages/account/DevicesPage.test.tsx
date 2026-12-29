import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import type { LoginSession } from "@opencuria/client/types/account";
import { confirmAlert, mockClient, renderSettingsPage } from "../../testUtils";
import { DevicesPage } from "./DevicesPage";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));
const mockAccount = {
  sessions: jest.fn<Promise<LoginSession[]>, []>(),
  endSession: jest.fn<Promise<void>, [string]>(),
};

const thisPhone: LoginSession = {
  id: "s1",
  device: "OpenCuria app on iOS",
  created_at: "2026-12-01T00:00:00Z",
  last_used_at: new Date().toISOString(),
  current: true,
};
const laptop: LoginSession = {
  id: "s2",
  device: "Firefox on Linux",
  created_at: "2026-12-01T00:00:00Z",
  last_used_at: new Date(Date.now() - 5 * 60_000).toISOString(),
  current: false,
};

function devicesPage(signOutEverywhere = jest.fn(() => Promise.resolve())) {
  return renderSettingsPage(<DevicesPage />, {
    client: mockClient({ account: mockAccount }),
    environment: { signOutEverywhere },
  });
}

beforeEach(() => {
  mockToasts.length = 0;
  mockAccount.sessions.mockReset().mockResolvedValue([thisPhone, laptop]);
  mockAccount.endSession.mockReset().mockResolvedValue();
});

describe("DevicesPage", () => {
  it("lists the devices and signs out another one after confirming", async () => {
    devicesPage();
    expect(await screen.findByText("This device")).toBeTruthy();
    expect(screen.getByText("Active 5m ago")).toBeTruthy();
    expect(
      screen.queryByRole("button", {
        name: "Actions for OpenCuria app on iOS",
      }),
    ).toBeNull();
    mockAccount.sessions.mockResolvedValue([thisPhone]);
    const alert = confirmAlert("Sign out");
    fireEvent.press(
      screen.getByRole("button", { name: "Actions for Firefox on Linux" }),
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Sign out Firefox on Linux" }),
    );
    expect(mockAccount.endSession).not.toHaveBeenCalled();
    await alert.press();
    await waitFor(() => {
      expect(screen.queryByText("Firefox on Linux")).toBeNull();
    });
    expect(mockAccount.endSession).toHaveBeenCalledWith("s2");
    expect(mockToasts).toEqual([
      { title: "Device signed out", tone: "success" },
    ]);
  });

  it("signs out everywhere after confirming, or reports why it could not", async () => {
    const signOutEverywhere = jest
      .fn(() => Promise.resolve())
      .mockRejectedValueOnce(new Error("Server busy"));
    devicesPage(signOutEverywhere);
    await screen.findByText("This device");
    const failing = confirmAlert("Sign out everywhere");
    fireEvent.press(screen.getByTestId("sign-out-everywhere"));
    await failing.press();
    await waitFor(() => {
      expect(mockToasts).toEqual([
        {
          title: "Could not sign out everywhere",
          message: "Server busy",
          tone: "error",
        },
      ]);
    });
    const confirmed = confirmAlert("Sign out everywhere");
    fireEvent.press(screen.getByTestId("sign-out-everywhere"));
    await confirmed.press();
    expect(signOutEverywhere).toHaveBeenCalledTimes(2);
  });

  it("offers a retry when the devices could not load", async () => {
    mockAccount.sessions.mockRejectedValueOnce(new Error("Offline"));
    devicesPage();
    expect(await screen.findByText("Couldn’t load devices")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("This device")).toBeTruthy();
  });
});
