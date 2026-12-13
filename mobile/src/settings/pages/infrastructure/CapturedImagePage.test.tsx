import { fireEvent, screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { CapturedImagePage } from "./CapturedImagePage";
import { image } from "./infrastructure.fixtures";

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
  it("deletes older versions and the image through the deletion page", async () => {
    const { navigation } = renderSettingsPage(
      <CapturedImagePage imageId="img" />,
      {
        client: mockClient({
          images: { listCaptured: jest.fn(() => Promise.resolve([image])) },
        }),
      },
    );
    expect(await screen.findByText("v2 · Latest")).toBeTruthy();
    // Usage is a count; which workspaces use a version stays private.
    expect(screen.getByText(/Used by 1 workspace/)).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Actions for v2 · Latest" }),
    ).toBeNull();
    fireEvent.press(
      screen.getByRole("button", {
        name: "Actions for v1 · Removed when unused",
      }),
    );
    fireEvent.press(screen.getByRole("button", { name: "Delete v1" }));
    expect(navigation.push).toHaveBeenCalledWith(
      "deletion:image:v1:node-dev%20%C2%B7%20v1",
    );
    fireEvent.press(screen.getByRole("button", { name: "Delete image" }));
    expect(navigation.push).toHaveBeenLastCalledWith(
      "deletion:captured_image:img:node-dev",
    );
    fireEvent.press(screen.getByRole("button", { name: "New workspace" }));
    expect(navigation.present).toHaveBeenCalled();
  });
});
