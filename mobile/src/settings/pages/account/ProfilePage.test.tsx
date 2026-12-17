import { act, fireEvent, screen } from "@testing-library/react-native";
import type { ProfileUpdateInput } from "@opencuria/client/types/account";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { ProfilePage } from "./ProfilePage";

jest.mock("../../../ui/toast", () => ({ showToast: jest.fn() }));

function profilePage(
  save: (input: ProfileUpdateInput) => Promise<void> = () => Promise.resolve(),
) {
  const updateProfile = jest.fn(save);
  renderSettingsPage(<ProfilePage />, {
    client: mockClient({}),
    environment: { updateProfile },
  });
  return updateProfile;
}

/** Lets the autosave's 500 ms debounce run and its save settle. */
async function autosave() {
  await act(async () => {
    jest.advanceTimersByTime(600);
    await Promise.resolve();
  });
}

beforeEach(() => {
  jest.useFakeTimers();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("ProfilePage", () => {
  it("saves the trimmed name automatically and shows the email", async () => {
    const updateProfile = profilePage();
    expect(screen.getByText("Email: ada@example.com")).toBeTruthy();
    expect(screen.getByLabelText("First name")).toHaveDisplayValue("Ada");
    expect(screen.getByText("All changes saved")).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText("Last name"), " Byron ");
    await autosave();
    expect(updateProfile).toHaveBeenCalledWith({
      first_name: "Ada",
      last_name: "Byron",
    });
    expect(screen.getByText("All changes saved")).toBeTruthy();
  });

  it("does not save a name that is too long", async () => {
    const updateProfile = profilePage();
    fireEvent.changeText(screen.getByLabelText("First name"), "A".repeat(151));
    await autosave();
    expect(updateProfile).not.toHaveBeenCalled();
    expect(
      screen.getByText("Names are at most 150 characters long."),
    ).toBeTruthy();
  });

  it("reports a name the server did not save", async () => {
    profilePage(() => Promise.reject(new Error("Offline")));
    fireEvent.changeText(screen.getByLabelText("First name"), "Augusta");
    await autosave();
    expect(screen.getByText("Changes not saved: Offline")).toBeTruthy();
  });
});
