import { Alert, type AlertButton } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { showToast } from "../ui/toast";
import { ThemeProvider } from "../ui/theme";
import { present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";
import {
  ScheduledTaskSheet,
  type ScheduledTaskSheetProps,
} from "./ScheduledTaskSheet";
import {
  NOW,
  api,
  asClient,
  billing,
  catalog,
  deps,
  mockClient,
  run,
  skills,
  workspace,
} from "./scheduledTasks.fixtures";

jest.mock("lucide-react-native", () =>
  jest
    .requireActual<
      typeof import("../ui/testing.fixtures")
    >("../ui/testing.fixtures")
    .lucideIconsHidden(),
);
jest.mock("react-native-safe-area-context", () =>
  jest
    .requireActual<
      typeof import("../ui/testing.fixtures")
    >("../ui/testing.fixtures")
    .noSafeAreaInsets(),
);
jest.mock("../ui/toast", () => ({
  ...jest.requireActual<typeof import("../ui/toast")>("../ui/toast"),
  showToast: jest.fn(),
}));

const toast = jest.mocked(showToast);

function renderTaskSheet(
  props: Partial<ScheduledTaskSheetProps> = {},
  client = mockClient(),
) {
  const handlers = {
    onClose: jest.fn(),
    onSaved: jest.fn(),
    onDeleted: jest.fn(),
    onOpenChat: jest.fn(),
  };
  const tree = render(
    <ThemeProvider>
      <ScheduledTaskSheet
        task={deps}
        visible
        client={asClient(client)}
        workspaces={[billing, api]}
        skills={skills}
        catalog={catalog}
        {...handlers}
        {...props}
      />
    </ThemeProvider>,
  );
  return { client, tree, ...handlers };
}

const save = () => screen.getByTestId("scheduled-task-save");
const close = () =>
  present(screen.getAllByRole("button", { name: "Close" }).at(-1));

function alertButton(text: string): AlertButton {
  const alert = jest.mocked(Alert.alert);
  return present(alert.mock.calls.at(-1)?.[2]?.find((b) => b.text === text));
}

beforeEach(() => {
  toast.mockClear();
  jest.useFakeTimers({ now: NOW, advanceTimers: true });
  jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
});
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe("ScheduledTaskSheet", () => {
  it("renders nothing while hidden", () => {
    const { tree, client } = renderTaskSheet({ visible: false });
    expect(tree.toJSON()).toBeNull();
    expect(client.scheduledTasks.runs).not.toHaveBeenCalled();
  });

  it("creates a task in the only usable workspace and names the next run", async () => {
    const stopped = workspace("ws-old", "old", "deleting");
    const { client, onSaved, onClose } = renderTaskSheet({
      task: null,
      workspaces: [billing, stopped],
    });
    expect(screen.getByText("New scheduled task")).toBeTruthy();
    expect(client.scheduledTasks.runs).not.toHaveBeenCalled();
    expect(save()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Name"), "Brief");
    fireEvent.changeText(screen.getByLabelText("Prompt"), "Summarize.");
    expect(save()).toBeEnabled();
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(client.scheduledTasks.create).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "Brief",
        prompt: "Summarize.",
        workspace_id: billing.id,
      }),
    );
    expect(onSaved).toHaveBeenCalledWith(
      expect.objectContaining({ id: "task-new" }),
    );
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(toast).toHaveBeenCalledWith(
      expect.objectContaining({
        title: "Scheduled",
        message: expect.stringMatching(/^Next run /) as unknown,
      }),
    );
  });

  it("asks before discarding a new task and closes a clean one at once", () => {
    const { onClose } = renderTaskSheet({ task: null });
    fireEvent.press(close());
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(Alert.alert).not.toHaveBeenCalled();
    fireEvent.changeText(screen.getByLabelText("Name"), "Brief");
    fireEvent.press(close());
    expect(jest.mocked(Alert.alert).mock.calls.at(-1)?.slice(0, 2)).toEqual([
      "Discard changes?",
      "This scheduled task is not created yet.",
    ]);
    alertButton("Discard").onPress?.();
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("saves only the changed fields of a task and reports a failure", async () => {
    const { client, onSaved, onClose } = renderTaskSheet();
    expect(save()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Name"), "Deps");
    fireEvent.press(close());
    expect(jest.mocked(Alert.alert).mock.calls.at(-1)?.[1]).toBe(
      "Your changes to this scheduled task are not saved.",
    );
    client.scheduledTasks.update.mockRejectedValueOnce(new Error("Conflict"));
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(client.scheduledTasks.update).toHaveBeenCalledWith(deps.id, {
      name: "Deps",
    });
    expect(onSaved).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(toast).toHaveBeenLastCalledWith({
      title: "Could not save task",
      message: "Conflict",
      tone: "error",
    });
    expect(save()).toBeEnabled();
  });

  it("follows server changes until the form is edited", () => {
    const { tree } = renderTaskSheet();
    const rerender = (name: string) => {
      tree.rerender(
        <ThemeProvider>
          <ScheduledTaskSheet
            task={{ ...deps, name }}
            visible
            client={asClient(mockClient())}
            workspaces={[billing, api]}
            skills={skills}
            catalog={catalog}
            onClose={jest.fn()}
            onSaved={jest.fn()}
            onDeleted={jest.fn()}
            onOpenChat={jest.fn()}
          />
        </ThemeProvider>,
      );
    };
    rerender("Renamed on the server");
    expect(screen.getByLabelText("Name").props).toMatchObject({
      value: "Renamed on the server",
    });
    fireEvent.changeText(screen.getByLabelText("Name"), "Mine");
    rerender("Renamed again");
    expect(screen.getByLabelText("Name").props).toMatchObject({
      value: "Mine",
    });
  });

  it("polls the runs while one is active", async () => {
    const client = mockClient();
    client.scheduledTasks.runs.mockResolvedValue([
      run({ id: "active", status: "running", finished_at: null }),
    ]);
    renderTaskSheet({}, client);
    await actAsync(() => undefined);
    expect(client.scheduledTasks.runs).toHaveBeenCalledTimes(1);
    await actAsync(() => {
      jest.advanceTimersByTime(10_000);
    });
    expect(client.scheduledTasks.runs).toHaveBeenCalledTimes(2);
    client.scheduledTasks.runs.mockRejectedValue(new Error("Offline"));
    await actAsync(() => {
      jest.advanceTimersByTime(10_000);
    });
    // A failed poll keeps the runs shown.
    expect(client.scheduledTasks.runs).toHaveBeenCalledTimes(3);
    expect(screen.getByTestId("run-active")).toBeTruthy();
  });

  it("explains a failed load of the runs", async () => {
    const client = mockClient();
    client.scheduledTasks.runs.mockRejectedValue(new Error(""));
    renderTaskSheet({}, client);
    await actAsync(() => undefined);
    expect(screen.getByText("Could not load runs.")).toBeTruthy();
  });

  it("stops polling once the runs settle", async () => {
    const { client } = renderTaskSheet();
    await actAsync(() => undefined);
    expect(client.scheduledTasks.runs).toHaveBeenCalledTimes(1);
    await actAsync(() => {
      jest.advanceTimersByTime(30_000);
    });
    expect(client.scheduledTasks.runs).toHaveBeenCalledTimes(1);
  });

  it("hides workspaces that are going away", () => {
    const leaving: Workspace = workspace("ws-gone", "gone", "pending_deletion");
    renderTaskSheet({ task: null, workspaces: [billing, api, leaving] });
    expect(screen.queryByText("gone")).toBeNull();
  });
});
