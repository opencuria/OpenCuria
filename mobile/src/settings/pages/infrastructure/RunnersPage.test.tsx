import { fireEvent, screen } from "@testing-library/react-native";
import { mockClient, renderSettingsPage } from "../../testUtils";
import { RunnersPage } from "./RunnersPage";
import { instanceRunner, runner, updatable } from "./infrastructure.fixtures";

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
  it("lists runners with their connection and scope and opens one", async () => {
    const offline = {
      ...runner,
      id: "r2",
      name: "Lab",
      status: "offline" as const,
      connected_at: null,
      disconnected_at: null,
    };
    const { navigation } = renderSettingsPage(<RunnersPage />, {
      client: mockClient({
        runners: {
          list: jest.fn(() =>
            Promise.resolve([runner, offline, instanceRunner]),
          ),
          latestMetrics: jest.fn(() => Promise.resolve(null)),
        },
      }),
    });
    fireEvent.press(
      await screen.findByRole("button", { name: /^Office, Online · / }),
    );
    expect(navigation.push).toHaveBeenCalledWith("runner:r1");
    expect(
      screen.getByRole("button", { name: "Lab, Never connected" }),
    ).toBeTruthy();
    // Instance runners serve every organization.
    expect(
      screen.getByRole("button", {
        name: /^Shared, Instance · all organizations · Online · /,
      }),
    ).toBeTruthy();
  });

  it("tells those who manage a runner its version and that one is to be had", async () => {
    renderSettingsPage(<RunnersPage />, {
      client: mockClient({
        runners: {
          list: jest.fn(() => Promise.resolve([updatable(), instanceRunner])),
          latestMetrics: jest.fn(() => Promise.resolve(null)),
        },
      }),
    });
    expect(
      await screen.findByRole("button", {
        name: /^Office, Online · Version 1\.4 · Connected /,
      }),
    ).toBeTruthy();
    expect(screen.getAllByText("Update")).toHaveLength(1);
    expect(
      screen.queryByRole("button", { name: /^Shared, .*Version/ }),
    ).toBeNull();
  });
});
