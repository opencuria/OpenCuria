import { fireEvent, render, screen } from "@testing-library/react-native";
import { TEST_LOGINS_NOTE } from "@opencuria/chat-core/testLogins";
import { buildClient } from "@opencuria/client/client.fixtures";
import type {
  DesktopLoginFill,
  DesktopLoginFillResult,
  DesktopLogins,
} from "@opencuria/client/logins";
import { showToast } from "../../ui/toast";
import { ThemeProvider } from "../../ui/theme";
import { actAsync } from "../../ui/testing.fixtures";
import {
  APP_FILE,
  testLogin,
  testLoginFile,
} from "../../workspaces/testLogins.fixtures";
import { DesktopLoginsSheet } from "./DesktopLoginsSheet";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("expo-clipboard", () => ({ setStringAsync: jest.fn() }));
jest.mock("../../ui/toast", () => ({
  ...jest.requireActual<typeof import("../../ui/toast")>("../../ui/toast"),
  showToast: jest.fn(),
}));

const ORIGIN = "http://localhost:5173";
const ADMIN = `${APP_FILE}#Admin`;
const github = { id: "cred-1", name: "GitHub", username: "octocat" };

function page(overrides: Partial<DesktopLogins> = {}): DesktopLogins {
  return {
    origin: ORIGIN,
    test_logins: [testLoginFile([testLogin()])],
    website_logins: [github],
    ...overrides,
  };
}

function filled(
  status: DesktopLoginFillResult["status"],
): Promise<DesktopLoginFillResult> {
  return Promise.resolve({ status, origin: ORIGIN, filled: [] });
}

async function renderSheet(load: () => Promise<DesktopLogins>) {
  const desktop = jest.fn<Promise<DesktopLogins>, [string]>(load);
  const fillDesktop = jest.fn<
    Promise<DesktopLoginFillResult>,
    [string, DesktopLoginFill]
  >(() => filled("filled"));
  const onClose = jest.fn();
  render(
    <ThemeProvider>
      <DesktopLoginsSheet
        client={buildClient({ logins: { desktop, fillDesktop } })}
        workspaceId="ws"
        viewerClientId="viewer-1"
        onClose={onClose}
      />
    </ThemeProvider>,
  );
  await actAsync(() => undefined);
  return { desktop, fillDesktop, onClose };
}

const press = (testID: string) =>
  actAsync(() => {
    fireEvent.press(screen.getByTestId(testID));
  });

describe("DesktopLoginsSheet", () => {
  it("lists the page's test and website logins with what test logins fill", async () => {
    const { desktop } = await renderSheet(() =>
      Promise.resolve(
        page({
          test_logins: [
            testLoginFile([testLogin()], ["Login 2: password is missing"]),
          ],
        }),
      ),
    );
    expect(desktop).toHaveBeenCalledWith("ws");
    expect(screen.getByTestId("desktop-logins-sheet")).toBeTruthy();
    expect(screen.getByText(`Page: ${ORIGIN}`)).toBeTruthy();
    expect(screen.getByText("Test logins")).toBeTruthy();
    expect(screen.getByText("admin@example.com")).toBeTruthy();
    expect(screen.getByText("s3cret")).toBeTruthy();
    expect(
      screen.getByTestId(`test-login-copy-password:${ADMIN}`),
    ).toBeTruthy();
    expect(screen.getByText("Website logins")).toBeTruthy();
    expect(screen.getByText("octocat")).toBeTruthy();
    expect(screen.getByTestId("website-login-fill:cred-1")).toBeTruthy();
    expect(
      screen.getByText(`${APP_FILE}: Login 2: password is missing`),
    ).toBeTruthy();
    expect(screen.getByText(TEST_LOGINS_NOTE)).toBeTruthy();
  });

  it("fills a test login, closes and reports it", async () => {
    const { fillDesktop, onClose } = await renderSheet(() =>
      Promise.resolve(page()),
    );
    await press(`test-login-fill:${ADMIN}`);
    expect(fillDesktop).toHaveBeenCalledWith("ws", {
      viewer_client_id: "viewer-1",
      origin: ORIGIN,
      test_login: "Admin",
    });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(showToast).toHaveBeenCalledWith({
      title: "Login filled",
      message: "Check the page and sign in.",
      tone: "success",
    });
  });

  it("fills a website login by its credential and names what went wrong", async () => {
    const { fillDesktop, onClose } = await renderSheet(() =>
      Promise.resolve(page()),
    );
    fillDesktop.mockImplementationOnce(() => filled("no_login_form"));
    await press("website-login-fill:cred-1");
    expect(fillDesktop).toHaveBeenCalledWith("ws", {
      viewer_client_id: "viewer-1",
      origin: ORIGIN,
      credential_id: "cred-1",
    });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(showToast).toHaveBeenCalledWith({
      title: "No login form",
      message: "Open the page with the login form first.",
      tone: "warning",
    });
  });

  it("fills one login at a time and stays open when the request fails", async () => {
    const { fillDesktop, onClose } = await renderSheet(() =>
      Promise.resolve(page()),
    );
    let fail: (cause: Error) => void = () => undefined;
    fillDesktop.mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          fail = reject;
        }),
    );
    await press("website-login-fill:cred-1");
    // A row stays pressable while the other login fills.
    await press(`test-login:${ADMIN}`);
    expect(fillDesktop).toHaveBeenCalledTimes(1);
    await actAsync(() => {
      fail(new Error("Desktop is busy"));
    });
    expect(onClose).not.toHaveBeenCalled();
    expect(showToast).toHaveBeenCalledWith({
      title: "Not filled",
      message: "Desktop is busy",
      tone: "error",
    });
    await press(`test-login:${ADMIN}`);
    expect(fillDesktop).toHaveBeenCalledTimes(2);
  });

  it("asks for a page while the browser shows none", async () => {
    await renderSheet(() => Promise.resolve(page({ origin: null })));
    expect(screen.getByText("No page open")).toBeTruthy();
    expect(
      screen.getByText("Open a page in the desktop browser first."),
    ).toBeTruthy();
  });

  it("says when no login fits the page", async () => {
    await renderSheet(() =>
      Promise.resolve(page({ test_logins: [], website_logins: [] })),
    );
    expect(screen.getByText("No logins for this page")).toBeTruthy();
    expect(screen.getByText(`${ORIGIN}\n${TEST_LOGINS_NOTE}`)).toBeTruthy();
  });

  it("names a failed load and retries it", async () => {
    const { desktop } = await renderSheet(() =>
      Promise.reject(new Error("Desktop is not running")),
    );
    expect(screen.getByText("Couldn’t load logins")).toBeTruthy();
    expect(screen.getByText("Desktop is not running")).toBeTruthy();
    desktop.mockImplementationOnce(() => Promise.resolve(page()));
    await actAsync(() => {
      fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    });
    expect(desktop).toHaveBeenCalledTimes(2);
    expect(screen.getByText(`Page: ${ORIGIN}`)).toBeTruthy();
  });
});
