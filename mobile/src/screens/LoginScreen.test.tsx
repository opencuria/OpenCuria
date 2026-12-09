import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { rejectHaptic } from "../platform/haptics";
import { ThemeProvider } from "../ui/theme";
import { LoginScreen } from "./LoginScreen";
import { LoginStage } from "./LoginStage";
import { useSession } from "../state/session/SessionContext";
import { buildSessionValue } from "../state/session/sessionValue.fixtures";

type Fixtures = typeof import("../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconsHidden(),
);
jest.mock("react-native-safe-area-context", () => ({
  ...jest.requireActual<typeof import("react-native-safe-area-context")>(
    "react-native-safe-area-context",
  ),
  ...jest.requireActual<Fixtures>("../ui/testing.fixtures").noSafeAreaInsets(),
}));
jest.mock("../state/session/SessionContext", () => ({
  ...jest.requireActual<typeof import("../state/session/SessionContext")>(
    "../state/session/SessionContext",
  ),
  useSession: jest.fn(),
}));
jest.mock("../platform/haptics", () => ({ rejectHaptic: jest.fn() }));
jest.mock("./LoginStage", () => ({
  STAGE_GROUND: "#0B0A14",
  LoginStage: jest.fn(() => null),
}));

const mockUseSession = jest.mocked(useSession);
const mockStage = jest.mocked(LoginStage);
const login = jest.fn().mockResolvedValue(undefined);

function mockSession(error: string | null = null) {
  mockUseSession.mockReturnValue(buildSessionValue({ login, error }));
}

function renderLogin() {
  mockSession();
  return render(
    <ThemeProvider initialMode="light">
      <LoginScreen />
    </ThemeProvider>,
  );
}

beforeEach(() => {
  login.mockClear();
  mockStage.mockClear();
  (rejectHaptic as jest.Mock).mockClear();
});

describe("LoginScreen", () => {
  it("asks for the server first when none is configured", () => {
    renderLogin();
    expect(screen.getByTestId("login-server")).toBeTruthy();
    expect(screen.getByText("your server")).toBeTruthy();
    expect(screen.getByTestId("login-submit")).toBeDisabled();
  });

  it("marks a local plain-HTTP server and signs in with it", async () => {
    renderLogin();
    fireEvent.changeText(
      screen.getByTestId("login-server"),
      "192.168.1.20:8000",
    );
    expect(screen.getByText("http://192.168.1.20:8000")).toBeTruthy();
    fireEvent.changeText(screen.getByTestId("login-email"), " me@example.com ");
    fireEvent.changeText(screen.getByTestId("login-password"), "secret");
    fireEvent.press(screen.getByTestId("login-submit"));
    await waitFor(() => {
      expect(login).toHaveBeenCalledWith(
        "192.168.1.20:8000",
        " me@example.com ",
        "secret",
      );
    });
    await waitFor(() => {
      expect(screen.getByTestId("login-submit")).toBeEnabled();
    });
  });

  it("reopens a hidden server field when its URL is rejected", () => {
    const view = renderLogin();
    fireEvent.changeText(
      screen.getByTestId("login-server"),
      "http://example.com",
    );
    fireEvent.press(screen.getByTestId("login-server-toggle"));
    expect(screen.queryByTestId("login-server")).toBeNull();

    mockSession("Use https://");
    view.rerender(
      <ThemeProvider initialMode="light">
        <LoginScreen />
      </ThemeProvider>,
    );
    expect(screen.getByTestId("login-server")).toBeTruthy();
    expect(screen.getByTestId("login-error")).toBeTruthy();
  });

  it("signals a rejected sign-in, but not an error it opened with", async () => {
    mockSession("Your session expired.");
    const view = render(
      <ThemeProvider initialMode="light">
        <LoginScreen />
      </ThemeProvider>,
    );
    expect(rejectHaptic).not.toHaveBeenCalled();

    fireEvent.changeText(screen.getByTestId("login-server"), "curia.example");
    fireEvent.changeText(screen.getByTestId("login-email"), "me@example.com");
    fireEvent.changeText(screen.getByTestId("login-password"), "wrong");
    fireEvent.press(screen.getByTestId("login-submit"));
    await waitFor(() => {
      expect(login).toHaveBeenCalled();
    });
    mockSession("Invalid email or password.");
    view.rerender(
      <ThemeProvider initialMode="light">
        <LoginScreen />
      </ThemeProvider>,
    );
    expect(rejectHaptic).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Invalid email or password.")).toBeTruthy();
  });
});
