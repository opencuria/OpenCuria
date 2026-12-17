import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { ApiRequestError } from "@opencuria/client/api";
import type { PasswordChangeInput } from "@opencuria/client/types/account";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { PasswordPage } from "./PasswordPage";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));
const mockPush = { refresh: jest.fn(() => Promise.resolve()) };
jest.mock("../../../notifications/NotificationContext", () => ({
  useNotifications: () => ({ controller: mockPush }),
}));

function passwordPage(
  changePassword: (input: PasswordChangeInput) => Promise<void>,
) {
  return renderSettingsPage(<PasswordPage />, {
    client: mockClient({}),
    environment: { changePassword: jest.fn(changePassword) },
  });
}

function fill(current: string, next: string, confirm: string) {
  fireEvent.changeText(screen.getByLabelText("Current password"), current);
  fireEvent.changeText(screen.getByLabelText("New password"), next);
  fireEvent.changeText(screen.getByLabelText("Confirm new password"), confirm);
}

const change = () => screen.getByRole("button", { name: "Change" });

beforeEach(() => {
  mockToasts.length = 0;
  mockPush.refresh.mockClear();
});

describe("PasswordPage", () => {
  it("changes the password once both new ones match", async () => {
    const { environment, navigation } = passwordPage(() => Promise.resolve());
    expect(
      screen.getByText("Your other devices will be signed out."),
    ).toBeTruthy();
    expect(change()).toBeDisabled();
    fill("old", "new-secret", "new-secrex");
    expect(screen.getByText("The new passwords don’t match.")).toBeTruthy();
    expect(change()).toBeDisabled();
    fireEvent.changeText(
      screen.getByLabelText("Confirm new password"),
      "new-secret",
    );
    fireEvent(screen.getByLabelText("Confirm new password"), "submitEditing");
    await waitFor(() => {
      expect(navigation.pop).toHaveBeenCalled();
    });
    expect(environment.changePassword).toHaveBeenCalledTimes(1);
    expect(environment.changePassword).toHaveBeenCalledWith({
      current_password: "old",
      new_password: "new-secret",
    });
    // This device registers for pushes again under the new password.
    expect(mockPush.refresh).toHaveBeenCalledTimes(1);
    expect(mockToasts).toEqual([
      {
        title: "Password changed",
        message: "Your other devices were signed out.",
        tone: "success",
      },
    ]);
  });

  it("shows why the server refused the password and stays", async () => {
    const { navigation } = passwordPage(() =>
      Promise.reject(
        new ApiRequestError(
          400,
          "The current password is wrong.",
          "wrong_password",
        ),
      ),
    );
    fill("wrong", "new-secret", "new-secret");
    fireEvent.press(change());
    await waitFor(() => {
      expect(mockToasts).toEqual([
        {
          title: "Password not changed",
          message: "The current password is wrong.",
          tone: "error",
        },
      ]);
    });
    expect(navigation.pop).not.toHaveBeenCalled();
    expect(mockPush.refresh).not.toHaveBeenCalled();
    expect(change()).not.toBeDisabled();
  });
});
