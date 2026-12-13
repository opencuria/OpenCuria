import React from "react";
import { Text } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { AppCompanionScreen } from "./AppCompanionScreen";
import { ACCOUNT, mockNative, resetCompanionMocks } from "./companion.fixtures";

type Fixtures = typeof import("../ui/testing.fixtures");
type Companion = typeof import("./companion.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("../apps/companion/companionNative", () =>
  jest.requireActual<Companion>("./companion.fixtures").companionNativeModule(),
);
jest.mock("../apps/companion/companionMemory", () => ({
  lastCompanionChat: jest.fn(() => Promise.resolve("chat-2")),
  rememberCompanionChat: jest.fn(() => Promise.resolve()),
}));
jest.mock("../state/session/SessionContext", () =>
  jest.requireActual<Companion>("./companion.fixtures").sessionModule(),
);
// The workspace chat has its own test (CompanionWorkspace.test.tsx).
const mockWorkspace = jest.fn<undefined, [Record<string, unknown>]>();
function MockWorkspace(props: Record<string, unknown>) {
  mockWorkspace(props);
  return <Text testID="workspace-chat">workspace</Text>;
}
jest.mock("./CompanionWorkspace", () => ({
  CompanionWorkspace: MockWorkspace,
}));

function renderCompanion(
  props: Partial<React.ComponentProps<typeof AppCompanionScreen>> = {},
) {
  return render(
    <ThemeProvider>
      <AppCompanionScreen
        appId="app-1"
        appName="Todo Demo"
        versionName="1.0.2"
        workspaceId="ws-1"
        scope={ACCOUNT}
        {...props}
      />
    </ThemeProvider>,
  );
}

beforeEach(() => {
  resetCompanionMocks();
});

describe("AppCompanionScreen", () => {
  it("opens the app's workspace chat where it was left", async () => {
    renderCompanion();
    await screen.findByTestId("workspace-chat");
    expect(mockNative.companionReady).toHaveBeenCalled();
    expect(mockWorkspace).toHaveBeenLastCalledWith(
      expect.objectContaining({
        appId: "app-1",
        appName: "Todo Demo",
        versionName: "1.0.2",
        account: ACCOUNT,
        workspaceId: "ws-1",
        initialSessionId: "chat-2",
      }),
    );
    expect(mockWorkspace.mock.lastCall?.[0]["sheet"]).toMatchObject({
      open: true,
    });
  });

  it("explains instead of chatting when the app belongs to another account", async () => {
    renderCompanion({ scope: "https://curia.test/api/v1|org-b|9" });
    expect(
      await screen.findByText(
        "This app was installed with another OpenCuria account. Switch to that account to chat about it.",
      ),
    ).toBeTruthy();
    expect(screen.queryByTestId("workspace-chat")).toBeNull();
    expect(mockWorkspace).not.toHaveBeenCalled();
  });
});
