import { Alert } from "react-native";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import {
  actAsync,
  finishTimingAnimationsAtOnce,
} from "../../ui/testing.fixtures";
import { ThemeProvider } from "../../ui/theme";
import { ToastHost } from "../../ui/ToastHost";
import { dismissToast } from "../../ui/toast";
import type { GitClient } from "./gitController";
import type { RawGitChange } from "@opencuria/chat-core/gitTypes";
import { GitPanel } from "./GitPanel";
import { staged, modified, snapshot, fakeClient } from "./gitPanel.fixtures";
import type { GitMedia } from "./useGitActions";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-svg", () =>
  jest
    .requireActual<
      typeof import("../../ui/testing.fixtures")
    >("../../ui/testing.fixtures")
    .svgShapes(),
);
jest.mock("../../components/WorkspaceFileIcon", () => ({
  WorkspaceFileIcon: () => null,
}));
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));
// A toast stays until the test dismisses it: in a slow run its own timer
// would hide it mid-test, outside act() (toast timing has its own tests).
jest.mock("../../ui/toast", () => ({
  ...jest.requireActual<typeof import("../../ui/toast")>("../../ui/toast"),
  armToast: () => undefined,
}));

function renderPanel(client: GitClient, media: GitMedia | null = null) {
  return render(
    <ThemeProvider>
      <GitPanel
        client={client}
        workspaceId="ws"
        workspaceName="demo"
        active
        media={media}
        bottomInset={0}
      />
      <ToastHost />
    </ThemeProvider>,
  );
}

// A toast handed to a sheet's host (the diff sheet) hides in the panel's host
// at once, inside act(), instead of on a real animation timer.
beforeEach(finishTimingAnimationsAtOnce);
afterEach(() => {
  act(() => {
    dismissToast();
  });
  jest.restoreAllMocks();
});

it("shows repository, branch and outgoing commits in one row and commits like VS Code", async () => {
  const { client, git } = fakeClient();
  renderPanel(client);
  const action = await screen.findByTestId("git-action");
  expect(screen.getByLabelText("Repository app, branch main")).toBeTruthy();
  expect(screen.getByLabelText("2 commits to push")).toBeTruthy();
  expect(screen.getByText("Commit")).toBeTruthy();
  expect(screen.queryByText("/workspace/app")).toBeNull();

  // An empty message asks for one instead of committing.
  fireEvent.press(action);
  expect(git.operation).not.toHaveBeenCalledWith(
    "ws",
    expect.objectContaining({ operation: "commit" }),
  );

  fireEvent.changeText(screen.getByTestId("git-commit-message"), "Ship it");
  fireEvent.press(action);
  await waitFor(() => {
    expect(git.operation).toHaveBeenCalledWith("ws", {
      operation: "commit",
      message: "Ship it",
      repo_path: "/workspace/app",
    });
  });
  expect(await screen.findByLabelText("Committed on main")).toBeTruthy();
});

it("shows the empty state instead of loading forever without repositories", async () => {
  const { client, git } = fakeClient();
  git.repos.mockResolvedValue({ ok: true, repos: [] });
  renderPanel(client);
  expect(
    await screen.findByText("No git repositories found in this workspace."),
  ).toBeTruthy();
  expect(screen.queryByTestId("git-loading")).toBeNull();

  fireEvent.press(screen.getByTestId("git-retry"));
  await waitFor(() => {
    expect(git.repos).toHaveBeenCalledTimes(2);
  });
  expect(await screen.findByTestId("git-empty")).toBeTruthy();
});

it("offers to stage every change when nothing is staged", async () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  const { client, git } = fakeClient(snapshot({ changes: [modified] }));
  renderPanel(client);
  fireEvent.changeText(await screen.findByTestId("git-commit-message"), "Both");
  fireEvent.press(screen.getByTestId("git-action"));
  const buttons = alert.mock.calls[0]?.[2] ?? [];
  const stageAll = buttons.find(
    (button) => button.text === "Stage All & Commit",
  );
  await actAsync(() => {
    stageAll?.onPress?.();
  });
  expect(git.operation).toHaveBeenCalledWith("ws", {
    operation: "stage",
    paths: ["src/b.ts"],
    repo_path: "/workspace/app",
  });
  alert.mockRestore();
});

it("opens the other actions on hold without committing, then runs Pull", async () => {
  const { client, git } = fakeClient();
  renderPanel(client);
  fireEvent.changeText(
    await screen.findByTestId("git-commit-message"),
    "Keep draft",
  );
  expect(screen.queryByTestId("git-more-actions")).toBeNull();
  expect(screen.queryByRole("button", { name: "Pull" })).toBeNull();

  const operationsBeforeHold = git.operation.mock.calls.length;
  fireEvent(screen.getByTestId("git-action"), "longPress");
  expect(git.operation).toHaveBeenCalledTimes(operationsBeforeHold);
  expect(screen.getByRole("button", { name: "Commit & Push" })).toBeTruthy();
  fireEvent.press(screen.getByRole("button", { name: "Pull" }));
  await waitFor(() => {
    expect(git.operation).toHaveBeenCalledWith("ws", {
      operation: "pull",
      repo_path: "/workspace/app",
    });
  });
  expect(screen.getByTestId("git-commit-message")).toHaveDisplayValue(
    "Keep draft",
  );
  expect(screen.queryByRole("button", { name: "Pull" })).toBeNull();
});

it("generates a subject from the composer button and preserves it after a failed commit", async () => {
  const { client, git } = fakeClient();
  renderPanel(client);
  fireEvent.press(await screen.findByTestId("git-generate-message"));
  await waitFor(() => {
    expect(screen.getByTestId("git-commit-message")).toHaveDisplayValue(
      "Subject",
    );
  });
  git.operation.mockRejectedValueOnce(new Error("Cannot commit"));
  fireEvent.press(screen.getByTestId("git-action"));
  expect(
    await screen.findByLabelText("Commit failed, Cannot commit"),
  ).toBeTruthy();
  expect(screen.getByTestId("git-commit-message")).toHaveDisplayValue(
    "Subject",
  );
});

it("keeps a commit's files after a checkout and opens a file's diff above it", async () => {
  const { client, git } = fakeClient();
  renderPanel(client);
  fireEvent.press(await screen.findByTestId("git-graph-row"));
  expect(await screen.findByText("1 FILE CHANGED")).toBeTruthy();

  fireEvent.press(screen.getByLabelText("Actions for aaaaaaaa"));
  fireEvent.press(screen.getByLabelText("Checkout Commit"));
  await waitFor(() => {
    expect(git.commitDetails).toHaveBeenCalledTimes(2);
  });
  expect(screen.getByText("1 FILE CHANGED")).toBeTruthy();
  expect(screen.queryByText("0 FILES CHANGED")).toBeNull();

  fireEvent.press(screen.getByTestId("git-commit-file"));
  expect(await screen.findByTestId("git-diff-sheet")).toBeTruthy();
  await waitFor(() => {
    expect(git.fileContent).toHaveBeenCalledWith("ws", {
      repoPath: "/workspace/app",
      path: "src/a.ts",
      revision: "aaaaaaaa11",
    });
  });
});

it("streams the staged version of a changed image into the media cache", async () => {
  const image: RawGitChange = { ...staged, path: "assets/logo.png" };
  const { client, git } = fakeClient(snapshot({ changes: [image] }));
  const media = {
    pinLink: jest.fn(() =>
      Promise.resolve({
        uri: "file:///cache/logo.png",
        release: jest.fn(),
      }),
    ),
  };
  renderPanel(client, media);
  fireEvent.press(await screen.findByTestId("git-staged-file"));
  expect(await screen.findByLabelText("logo.png")).toBeTruthy();
  expect(git.fileLink).toHaveBeenCalledWith("ws", {
    repoPath: "/workspace/app",
    path: "assets/logo.png",
    revision: "index",
  });
  expect(media.pinLink).toHaveBeenCalledWith(
    await git.fileLink.mock.results[0]?.value,
  );
  expect(git.fileContent).not.toHaveBeenCalled();
});
