import { fireEvent, screen } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import { SettingsPage } from "../SettingsPage";
import { mockClient, renderSettingsPage } from "../testUtils";
import { commandRows } from "./commandRows";

jest.mock("expo-clipboard", () => ({ setStringAsync: jest.fn() }));
const mockToasts: unknown[] = [];
jest.mock("../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

const COMMAND = "curl -fsSL https://example.com/install.sh | sudo bash";

it("shows a command with what it is for and copies exactly it", () => {
  renderSettingsPage(
    <SettingsPage
      title="Update"
      sections={[
        { id: "update", rows: commandRows("Run on the host", COMMAND) },
      ]}
    />,
    { client: mockClient({}) },
  );
  expect(screen.getByText(`Run on the host: ${COMMAND}`)).toBeTruthy();
  expect(mockToasts).toEqual([]);

  fireEvent.press(screen.getByRole("button", { name: "Copy command" }));
  expect(jest.mocked(Clipboard.setStringAsync).mock.calls).toEqual([[COMMAND]]);
  expect(mockToasts).toEqual([{ title: "Copied", tone: "success" }]);
});
