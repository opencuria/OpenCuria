import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { ResourceStore } from "../../resources";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { NewRunnerPage, RunnerTokenPage } from "./NewRunnerPage";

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

describe("runners", () => {
  it("registers a runner and shows its token once", async () => {
    const resources = new ResourceStore();
    const create = jest.fn(() =>
      Promise.resolve({
        id: "r9",
        name: "lab",
        api_token: "tok_123",
        control_plane_version: "1.0.0",
      }),
    );
    const client = mockClient({
      runners: { list: jest.fn(() => Promise.resolve([])), create },
    });
    const { navigation, unmount } = renderSettingsPage(<NewRunnerPage />, {
      client,
      environment: { resources },
    });
    fireEvent.changeText(screen.getByLabelText("Name (optional)"), "lab");
    fireEvent.press(screen.getByTestId("create-runner"));
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith({ name: "lab" });
    });
    expect(navigation.replace).toHaveBeenCalledWith("runner-token:r9");
    unmount();
    renderSettingsPage(<RunnerTokenPage runnerId="r9" />, {
      client,
      environment: { resources },
    });
    expect(screen.getByText("API token: tok_123")).toBeTruthy();
  });
});
