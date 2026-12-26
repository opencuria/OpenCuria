import {
  mockController,
  mockUseSession,
  runningWorkspace,
  mockClient,
  sessionValue,
  publishSnapshot,
  resetMainScreenMocks,
} from "./MainScreen.fixtures";
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { actAsync } from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";
import { MainScreen } from "./MainScreen";
import { buildHarnessSession } from "@opencuria/chat-core/harness.fixtures";

beforeEach(resetMainScreenMocks);

describe("steering and send later", () => {
  async function renderOpenChat(status: "busy" | "idle") {
    const client = mockClient();
    mockUseSession.mockReturnValue(sessionValue(client));
    const tree = render(
      <ThemeProvider>
        <MainScreen />
      </ThemeProvider>,
    );
    await waitFor(() => {
      expect(mockController.newChat).toHaveBeenCalled();
    });
    await actAsync(() => {
      publishSnapshot({
        activeSessionId: "session-a",
        activeSession: buildHarnessSession({
          id: "session-a",
          workspace_id: runningWorkspace.id,
          title: "Release notes",
          harness_id: "native",
          model: "native-model",
          reasoning_effort: "medium",
          mode: "build",
          status,
          skill_ids: [],
        }),
        busy: status === "busy",
      });
    });
    return { client, tree };
  }

  it("steers a running chat and gives queued messages back on stop", async () => {
    const { tree } = await renderOpenChat("busy");
    expect(screen.getByTestId("composer-steering")).toHaveTextContent(
      "steering",
    );
    expect(screen.getByTestId("composer-state")).toHaveTextContent(
      "Steer the agent…|ready",
    );

    fireEvent.press(screen.getByTestId("test-send"));
    await waitFor(() => {
      expect(mockController.steer).toHaveBeenCalledWith(
        "hello from mobile",
        expect.objectContaining({ harnessId: "native", skillIds: [] }),
      );
    });
    expect(mockController.send).not.toHaveBeenCalled();

    mockController.stop.mockResolvedValueOnce([
      { content: "Use pnpm" },
      { content: "Add tests" },
    ]);
    fireEvent.press(screen.getByTestId("test-stop"));
    await waitFor(() => {
      expect(screen.getByTestId("composer-draft")).toHaveTextContent(
        "Use pnpm Add tests",
      );
    });
    tree.unmount();
  });

  it("schedules into an open chat and edits a scheduled message back into the draft", async () => {
    const { tree } = await renderOpenChat("idle");
    expect(screen.getByTestId("composer-steering")).toHaveTextContent("idle");

    fireEvent.press(screen.getByTestId("test-schedule"));
    await waitFor(() => {
      expect(mockController.schedule).toHaveBeenCalledWith(
        "later please",
        new Date("2099-01-02T08:00:00.000Z"),
        expect.objectContaining({ harnessId: "native", mode: "build" }),
      );
    });

    mockController.withdrawScheduled.mockResolvedValueOnce({
      id: "later-1",
      content: "Check the deploy",
      skill_ids: [],
    });
    fireEvent.press(screen.getByTestId("test-queue-edit"));
    await waitFor(() => {
      expect(screen.getByTestId("composer-draft")).toHaveTextContent(
        "Check the deploy",
      );
    });
    expect(mockController.withdrawScheduled).toHaveBeenCalledWith("later-1");
    tree.unmount();
  });
});
