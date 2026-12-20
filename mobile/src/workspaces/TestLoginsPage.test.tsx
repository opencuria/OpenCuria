import { fireEvent, render, screen } from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import { buildClient } from "@opencuria/client/client.fixtures";
import type { TestLogins } from "@opencuria/client/logins";
import { ThemeProvider } from "../ui/theme";
import { actAsync } from "../ui/testing.fixtures";
import { TestLoginsPage } from "./TestLoginsPage";
import { APP_FILE, testLogin, testLoginFile } from "./testLogins.fixtures";

jest.mock("expo-clipboard", () => ({ setStringAsync: jest.fn() }));
jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

function renderPage(workspace: jest.Mock<Promise<TestLogins>, [string]>) {
  render(
    <ThemeProvider>
      <TestLoginsPage
        client={buildClient({ logins: { workspace } })}
        workspaceId="ws"
      />
    </ThemeProvider>,
  );
}

const loaded = (files: TestLogins["files"]) =>
  jest.fn<Promise<TestLogins>, [string]>(() =>
    Promise.resolve({ origin: null, files }),
  );

describe("TestLoginsPage", () => {
  it("lists the workspace's test logins with Copy and the skipped entries", async () => {
    const workspace = loaded([
      testLoginFile(
        [testLogin({ note: "Sees every project" })],
        ["Login 2: password is missing"],
      ),
    ]);
    renderPage(workspace);
    await actAsync(() => undefined);
    expect(workspace).toHaveBeenCalledWith("ws");
    expect(screen.getByTestId("workspace-test-logins-page")).toBeTruthy();
    expect(screen.getByText("Admin: http://localhost:5173")).toBeTruthy();
    expect(screen.getByText("Sees every project")).toBeTruthy();
    expect(
      screen.getByText(`${APP_FILE}: Login 2: password is missing`),
    ).toBeTruthy();
    fireEvent.press(
      screen.getByTestId(`test-login-copy-password:${APP_FILE}#Admin`),
    );
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith("s3cret");
  });

  it("says where test logins come from while there are none", async () => {
    renderPage(loaded([]));
    await actAsync(() => undefined);
    expect(screen.getByText("No test logins")).toBeTruthy();
    expect(
      screen.getByText(
        "Add test accounts of your app to .opencuria/test-logins.json in its repository.",
      ),
    ).toBeTruthy();
  });

  it("names a failed load and retries it", async () => {
    const workspace = jest
      .fn<Promise<TestLogins>, [string]>()
      .mockRejectedValueOnce(new Error("Workspace is stopped"))
      .mockResolvedValueOnce({
        origin: null,
        files: [testLoginFile([testLogin()])],
      });
    renderPage(workspace);
    await actAsync(() => undefined);
    expect(screen.getByText("Couldn’t load test logins")).toBeTruthy();
    expect(screen.getByText("Workspace is stopped")).toBeTruthy();
    await actAsync(() => {
      fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    });
    expect(workspace).toHaveBeenCalledTimes(2);
    expect(screen.getByText("Admin: http://localhost:5173")).toBeTruthy();
  });
});
