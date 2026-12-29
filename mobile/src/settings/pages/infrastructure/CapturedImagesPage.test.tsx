import { act, fireEvent, screen } from "@testing-library/react-native";
import { mockClient, pushedChoice, renderSettingsPage } from "../../testUtils";
import { CapturedImagesPage } from "./CapturedImagesPage";
import { image, workspace } from "./infrastructure.fixtures";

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

describe("captured images", () => {
  it("captures a capturable workspace in the existing sheet", async () => {
    const { navigation } = renderSettingsPage(<CapturedImagesPage />, {
      client: mockClient({
        images: { listCaptured: jest.fn(() => Promise.resolve([image])) },
      }),
      environment: {
        workspaces: [
          workspace({}),
          workspace({
            id: "w2",
            name: "busy",
            active_operation: "capturing_image",
          }),
          // Images belong to the workspace's owner, who captures them.
          workspace({ id: "w3", name: "shared", access: "manage" }),
        ],
      },
    });
    expect(
      await screen.findByRole("button", {
        name: "node-dev, v2 · 2 versions · 3.0 GiB · used by 1 workspace",
      }),
    ).toBeTruthy();
    fireEvent.press(screen.getByTestId("capture-image"));
    const choice = pushedChoice(navigation);
    expect(choice.groups[0]?.options.map((option) => option.label)).toEqual([
      "api",
    ]);
    act(() => {
      choice.onSelect("w1");
    });
    expect(navigation.present).toHaveBeenCalledTimes(1);
  });
});
