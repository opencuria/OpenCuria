import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { ImageDefinitionEditorPage } from "./ImageDefinitionEditorPage";
import { definition } from "./infrastructure.fixtures";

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
  it("validates environment lines and creates a definition", async () => {
    const createDefinition = jest.fn(() =>
      Promise.resolve({ ...definition, id: "d3" }),
    );
    const { navigation } = renderSettingsPage(
      <ImageDefinitionEditorPage definitionId={null} />,
      {
        client: mockClient({
          images: {
            listDefinitions: jest.fn(() => Promise.resolve([])),
            createDefinition,
          },
        }),
      },
    );
    fireEvent.changeText(screen.getByLabelText("Name"), "Node");
    fireEvent.changeText(
      screen.getByLabelText("Baked environment variables"),
      "=broken",
    );
    expect(
      screen.getByText("Each environment line needs a KEY before its “=”."),
    ).toBeTruthy();
    expect(screen.getByTestId("save-image-definition")).toBeDisabled();
    fireEvent.changeText(
      screen.getByLabelText("Baked environment variables"),
      "NODE_ENV=production",
    );
    fireEvent.changeText(
      screen.getByLabelText("Pre-installed packages"),
      "nodejs, , git",
    );
    fireEvent.press(screen.getByTestId("save-image-definition"));
    await waitFor(() => {
      expect(createDefinition).toHaveBeenCalledWith({
        name: "Node",
        description: "",
        base_distro: "ubuntu:22.04",
        packages: ["nodejs", "git"],
        env_vars: { NODE_ENV: "production" },
        custom_init_script: "",
      });
    });
    expect(navigation.replace).toHaveBeenCalledWith("image-definition:d3");
  });
});
