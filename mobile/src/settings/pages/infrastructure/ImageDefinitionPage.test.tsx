import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { renderSettingsPage } from "../../testUtils";
import { ImageDefinitionPage } from "./ImageDefinitionPage";
import { build, definitionClient } from "./infrastructure.fixtures";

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

describe("image definitions", () => {
  it("offers lifecycle actions per runner to admins", async () => {
    const updateRunnerBuild = jest.fn(() => Promise.resolve(build));
    const createRunnerBuild = jest.fn(() => Promise.resolve(build));
    const { navigation } = renderSettingsPage(
      <ImageDefinitionPage definitionId="d1" />,
      {
        client: definitionClient({ updateRunnerBuild, createRunnerBuild }),
      },
    );
    fireEvent.press(await screen.findByTestId("r1-deactivate"));
    await waitFor(() => {
      expect(updateRunnerBuild).toHaveBeenCalledWith("d1", "r1", {
        action: "deactivate",
      });
    });
    fireEvent.press(screen.getByTestId("r1-rebuild"));
    expect(navigation.push).toHaveBeenCalledWith(
      "image-definition-rebuild:d1:r1",
    );
    fireEvent.press(screen.getByTestId("r2-build"));
    await waitFor(() => {
      expect(createRunnerBuild).toHaveBeenCalledWith("d1", {
        runner_id: "r2",
        activate: true,
      });
    });
    fireEvent.press(screen.getByTestId("r1-remove"));
    expect(navigation.push).toHaveBeenLastCalledWith(
      "deletion:assignment:b1:Python%20on%20Office",
    );
    fireEvent.press(screen.getByRole("button", { name: "Delete definition" }));
    expect(navigation.push).toHaveBeenLastCalledWith(
      "deletion:definition:d1:Python",
    );
  });

  it("leaves a global recipe's build on an instance runner to instance admins", async () => {
    // The fixture's definition is a global recipe (no organization).
    const { unmount } = renderSettingsPage(
      <ImageDefinitionPage definitionId="d1" />,
      { client: definitionClient() },
    );
    expect(await screen.findByTestId("r2-build")).toBeTruthy();
    expect(screen.getByText("Shared")).toBeTruthy();
    expect(screen.queryByTestId("r3-build")).toBeNull();
    unmount();
    renderSettingsPage(<ImageDefinitionPage definitionId="d1" />, {
      client: definitionClient(),
      environment: { isInstanceAdmin: true },
    });
    expect(await screen.findByTestId("r3-build")).toBeTruthy();
  });

  it("hides definition mutations from members", async () => {
    renderSettingsPage(<ImageDefinitionPage definitionId="d1" />, {
      admin: false,
      client: definitionClient(),
    });
    expect(await screen.findByText("Status: Ready")).toBeTruthy();
    expect(screen.queryByTestId("r1-deactivate")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "More for Python" }),
    ).toBeNull();
    expect(screen.queryByTestId("delete-image-definition")).toBeNull();
  });
});
