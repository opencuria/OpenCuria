import { Share } from "react-native";
import { fireEvent, screen } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import { mockClient, renderSettingsPage } from "../testUtils";
import { TextPage } from "./TextPage";

jest.mock("expo-clipboard", () => ({ setStringAsync: jest.fn() }));
const mockToasts: unknown[] = [];
jest.mock("../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

const client = mockClient({});

beforeEach(() => {
  mockToasts.length = 0;
});

describe("TextPage", () => {
  it("shows the text with Copy and Share", () => {
    const share = jest
      .spyOn(Share, "share")
      .mockResolvedValue({ action: "sharedAction" });
    renderSettingsPage(
      <TextPage
        title="Public key"
        label="Public key"
        text="ssh-ed25519 AAAA"
        copyTitle="Copy public key"
        footer="Add it to GitHub."
      />,
      { client },
    );
    expect(screen.getByText("Public key: ssh-ed25519 AAAA")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Copy public key" }));
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith("ssh-ed25519 AAAA");
    expect(mockToasts).toEqual([{ title: "Copied", tone: "success" }]);
    fireEvent.press(screen.getByRole("button", { name: "Share" }));
    expect(share).toHaveBeenCalledWith({ message: "ssh-ed25519 AAAA" });
  });

  it("shows a notice above the text and offers nothing to copy when empty", () => {
    renderSettingsPage(
      <TextPage
        title="API key"
        label="API key"
        text=""
        notice="Copy your key now."
        emptyText="The key is no longer shown."
      />,
      { client },
    );
    expect(screen.getByText("Copy your key now.")).toBeTruthy();
    expect(
      screen.getByText("API key: The key is no longer shown."),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Copy" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Share" })).toBeNull();
  });

  it("loads until the text arrives", () => {
    renderSettingsPage(
      <TextPage title="Build log" label="Log" text={undefined} loading />,
      { client },
    );
    expect(screen.getByText("Loading")).toBeTruthy();
  });

  it("explains a failed load with a retry", () => {
    const onRetry = jest.fn();
    renderSettingsPage(
      <TextPage
        title="Build log"
        label="Log"
        things="build log"
        text={undefined}
        loading
        error="Runner offline"
        onRetry={onRetry}
      />,
      { client },
    );
    expect(screen.getByText("Couldn’t load build log")).toBeTruthy();
    expect(screen.getByText("Runner offline")).toBeTruthy();
    expect(screen.queryByText("Loading")).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalled();
  });

  it("names a failed load by its label and keeps a text that loaded before", () => {
    const view = renderSettingsPage(
      <TextPage title="Key" label="Public key" text={undefined} error="Gone" />,
      { client },
    );
    expect(screen.getByText("Couldn’t load public key")).toBeTruthy();
    view.rerender(
      <TextPage title="Key" label="Public key" text="ssh-rsa B" error="Gone" />,
    );
    expect(screen.getByText("Public key: ssh-rsa B")).toBeTruthy();
    expect(screen.queryByText("Couldn’t load public key")).toBeNull();
  });
});
