import { ActivityIndicator, Text } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { RootScreen } from "./RootScreen";

// The session decides the screen; the screens themselves have their own tests.
const mockSession = {
  booting: false,
  signingIn: false,
  session: null as { serverUrl: string } | null,
  user: null as { id: string } | null,
  error: null as string | null,
  sessionExpired: false,
  client: null as { name: string } | null,
  versionProblem: null as { title: string; message: string } | null,
  checkVersion: jest.fn(() => Promise.resolve()),
  retry: jest.fn(() => Promise.resolve()),
  signOut: jest.fn(() => Promise.resolve()),
};
jest.mock("../state/session/SessionContext", () => ({
  useSession: () => mockSession,
}));
/** A stand-in screen that shows its name. */
function mockScreen(name: string) {
  return function Screen() {
    return <Text>{name}</Text>;
  };
}
jest.mock("./LoginScreen", () => ({ LoginScreen: mockScreen("Login screen") }));
jest.mock("./MainScreen", () => ({ MainScreen: mockScreen("Main screen") }));
jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
const mockOfflineApps = jest.fn<undefined, [unknown]>();
jest.mock("../apps/OfflineAppsButton", () => ({
  OfflineAppsButton: (props: unknown) => {
    mockOfflineApps(props);
    return mockScreen("Installed apps")();
  },
}));

const SESSION = { serverUrl: "https://cloud.example" };
const USER = { id: "u1" };

function show(state: Partial<typeof mockSession>) {
  Object.assign(mockSession, {
    booting: false,
    signingIn: false,
    session: null,
    user: null,
    error: null,
    sessionExpired: false,
    client: null,
    versionProblem: null,
    ...state,
  });
  render(
    <ThemeProvider initialMode="dark">
      <RootScreen />
    </ThemeProvider>,
  );
}

beforeEach(() => jest.clearAllMocks());

describe("RootScreen", () => {
  it("asks to sign in without a session or after it expired", () => {
    show({});
    expect(screen.getByText("Login screen")).toBeTruthy();
    for (const booting of [false, true]) {
      show({ booting, session: SESSION, user: USER, sessionExpired: true });
      expect(screen.getByText("Login screen")).toBeTruthy();
    }
  });

  it("keeps the login form on screen while signing in, even while booting", () => {
    show({ signingIn: true, booting: true, session: SESSION });
    expect(screen.getByText("Login screen")).toBeTruthy();
  });

  it.each([
    ["is read", null],
    ["boots", SESSION],
  ])("spins while the stored session %s", (_state, session) => {
    show({ booting: true, session });
    expect(screen.queryByText("Login screen")).toBeNull();
    expect(screen.queryByText("Main screen")).toBeNull();
    expect(screen.UNSAFE_getByType(ActivityIndicator)).toBeTruthy();
  });

  it("shows the main screen for a signed-in user, also while refreshing", () => {
    show({ session: SESSION, user: USER });
    expect(screen.getByText("Main screen")).toBeTruthy();
    show({ booting: true, session: SESSION, user: USER, signingIn: true });
    expect(screen.getByText("Main screen")).toBeTruthy();
  });

  it("offers retry, installed apps and sign out when the profile cannot load", () => {
    const client = { name: "client" };
    show({ session: SESSION, client, error: "Server unreachable." });
    expect(screen.getByTestId("session-error")).toHaveTextContent(
      "Server unreachable.",
    );
    fireEvent.press(screen.getByTestId("session-retry"));
    expect(mockSession.retry).toHaveBeenCalledTimes(1);
    fireEvent.press(screen.getByTestId("session-sign-out"));
    expect(mockSession.signOut).toHaveBeenCalledTimes(1);
    expect(mockOfflineApps).toHaveBeenLastCalledWith({
      client,
      session: SESSION,
    });
  });

  it("explains a missing profile", () => {
    show({ session: SESSION });
    expect(screen.getByTestId("session-error")).toHaveTextContent(
      "Could not load your profile.",
    );
    expect(screen.getByTestId("session-retry")).not.toBeDisabled();
  });

  it("shows the retry busy while a failed profile boots again", () => {
    show({
      session: SESSION,
      user: USER,
      error: "Server unreachable.",
      booting: true,
    });
    expect(screen.getByTestId("session-retry")).toBeBusy();
    expect(screen.getByText("Retry connection…")).toBeTruthy();
  });

  it("says which side to update instead of showing an app that cannot work", async () => {
    const versionProblem = {
      title: "Please update the app",
      message: "This server runs OpenCuria 2.0.",
    };
    const client = { name: "client" };
    show({ session: SESSION, user: USER, client, versionProblem });
    expect(screen.getByRole("header")).toHaveTextContent(versionProblem.title);
    expect(screen.getByText(versionProblem.message)).toBeTruthy();
    expect(screen.queryByText("Main screen")).toBeNull();
    // Installed apps work without the server.
    expect(mockOfflineApps).toHaveBeenLastCalledWith({
      client,
      session: SESSION,
    });

    let checked: () => void = () => undefined;
    mockSession.checkVersion.mockReturnValueOnce(
      new Promise<void>((resolve) => {
        checked = resolve;
      }),
    );
    fireEvent.press(screen.getByTestId("version-check"));
    expect(screen.getByTestId("version-check")).toBeBusy();
    await act(async () => {
      checked();
      await Promise.resolve();
    });
    expect(screen.getByTestId("version-check")).not.toBeBusy();

    fireEvent.press(screen.getByTestId("version-sign-out"));
    expect(mockSession.signOut).toHaveBeenCalledTimes(1);
  });

  it("explains the versions also when the profile cannot load, not on the login form", () => {
    const versionProblem = {
      title: "This server is too old",
      message: "It runs OpenCuria 1.4.",
    };
    show({ session: SESSION, error: "Not found.", versionProblem });
    expect(screen.getByText(versionProblem.title)).toBeTruthy();
    show({ session: SESSION, sessionExpired: true, versionProblem });
    expect(screen.getByText("Login screen")).toBeTruthy();
  });
});
