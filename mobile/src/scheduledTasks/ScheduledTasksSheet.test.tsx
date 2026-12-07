import React from "react";
import { Alert, type AlertButton } from "react-native";
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { ThemeProvider } from "../ui/theme";
import { ScheduledTasksSheet } from "./ScheduledTasksSheet";
import { clockParts, formatRunClock } from "./scheduledTaskPresentation";
import { useScheduledTasks } from "./useScheduledTasks";
import { present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";
import {
  NOW,
  billing,
  api,
  deps,
  flaky,
  skills,
  catalog,
  mockClient,
  asClient,
} from "./scheduledTasks.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

function Harness({
  client,
  onOpenChat,
}: {
  client: ReturnType<typeof mockClient>;
  onOpenChat: (workspaceId: string, sessionId: string) => void;
}): React.JSX.Element {
  const schedules = useScheduledTasks(asClient(client), "server:org");
  return (
    <ScheduledTasksSheet
      visible
      onClose={jest.fn()}
      client={asClient(client)}
      schedules={schedules}
      workspaces={[billing, api]}
      skills={skills}
      catalog={catalog}
      defaultWorkspaceId={billing.id}
      onOpenChat={onOpenChat}
    />
  );
}

function renderSheet(client = mockClient()) {
  const onOpenChat = jest.fn();
  const tree = render(
    <ThemeProvider>
      <Harness client={client} onOpenChat={onOpenChat} />
    </ThemeProvider>,
  );
  return { client, tree, onOpenChat };
}

/** Press the button of the alert currently shown. */
function alertButton(
  alert: jest.SpyInstance<void, Parameters<typeof Alert.alert>>,
  text: string,
): AlertButton {
  const buttons = alert.mock.calls.at(-1)?.[2];
  return present(buttons?.find((button) => button.text === text));
}

beforeEach(() => {
  jest.useFakeTimers({ now: NOW, advanceTimers: true });
});
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

it("lists an agenda led by run times and opens a task with its runs", async () => {
  const { client, onOpenChat, tree } = renderSheet();
  await waitFor(() => {
    expect(screen.getByText("Running now")).toBeTruthy();
  });
  expect(screen.getByText("Today")).toBeTruthy();
  expect(screen.getByText("Paused")).toBeTruthy();
  const time = formatRunClock(new Date(deps.next_run_at));
  const clock = clockParts(new Date(deps.next_run_at));
  fireEvent.press(
    screen.getByRole("button", {
      name: `${[clock.time, clock.period].filter(Boolean).join(" ")}, Dependency review, Weekdays · 14:30 · billing-service`,
    }),
  );

  await waitFor(() => {
    expect(client.scheduledTasks.runs).toHaveBeenCalledWith(deps.id);
  });
  expect(screen.getByText("Scheduled task")).toBeTruthy();
  await waitFor(() => {
    expect(
      screen.getByText(`Last run failed · Next run today at ${time}`),
    ).toBeTruthy();
  });
  expect(screen.getByText("Failed")).toBeTruthy();
  fireEvent.press(screen.getByRole("button", { name: /^Failed, / }));
  // The chat lives in the workspace the run used, not the task's current one.
  expect(onOpenChat).toHaveBeenCalledWith("ws-before", "session-failed");
  tree.unmount();
});

it("creates a task from native schedule controls", async () => {
  const { client, tree } = renderSheet();
  await waitFor(() => {
    expect(screen.getByText("Today")).toBeTruthy();
  });
  fireEvent.press(screen.getByTestId("new-scheduled-task"));
  expect(screen.getByTestId("scheduled-task-sheet")).toBeTruthy();
  const save = screen.getByTestId("scheduled-task-save");
  expect(save).toBeDisabled();

  fireEvent.changeText(screen.getByLabelText("Name"), "Morning brief");
  fireEvent.changeText(
    screen.getByLabelText("Prompt"),
    "Summarize overnight alerts.",
  );
  fireEvent.press(screen.getByRole("radio", { name: "At set times" }));
  fireEvent.press(screen.getByRole("checkbox", { name: "Saturday" }));
  fireEvent.press(screen.getByRole("checkbox", { name: "Sunday" }));
  fireEvent.changeText(screen.getByLabelText("Time"), "08:15");
  fireEvent.press(
    screen.getByRole("switch", { name: "Code review checklist" }),
  );
  expect(screen.getByText("Weekdays")).toBeTruthy();

  await actAsync(() => {
    fireEvent.press(screen.getByTestId("scheduled-task-save"));
  });
  expect(client.scheduledTasks.create).toHaveBeenCalledWith(
    expect.objectContaining({
      name: "Morning brief",
      workspace_id: billing.id,
      prompt: "Summarize overnight alerts.",
      mode: "build",
      harness_id: "native",
      model: "sonnet",
      reasoning_effort: "high",
      skill_ids: ["skill-review"],
      recurrence: "weekly",
      weekdays: [0, 1, 2, 3, 4],
      local_time: "08:15",
      enabled: true,
    }),
  );
  await waitFor(() => {
    expect(screen.getByText("Morning brief")).toBeTruthy();
  });
  expect(screen.queryByTestId("scheduled-task-sheet")).toBeNull();
  tree.unmount();
});

it("runs, pauses and deletes a task from its row menu", async () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  const { client, tree } = renderSheet();
  await waitFor(() => {
    expect(screen.getByText("Today")).toBeTruthy();
  });

  fireEvent.press(
    screen.getByRole("button", { name: "Actions for Dependency review" }),
  );
  fireEvent.press(screen.getByRole("button", { name: "Run now" }));
  await waitFor(() => {
    expect(client.scheduledTasks.run).toHaveBeenCalledWith(deps.id);
  });

  fireEvent.press(
    screen.getByRole("button", { name: "Actions for Dependency review" }),
  );
  fireEvent.press(screen.getByRole("button", { name: "Pause" }));
  await waitFor(() => {
    expect(client.scheduledTasks.update).toHaveBeenCalledWith(deps.id, {
      enabled: false,
    });
  });
  // The paused task moves out of today's agenda.
  await waitFor(() => {
    expect(screen.queryByText("Today")).toBeNull();
  });

  fireEvent.press(
    screen.getByRole("button", { name: "Actions for Flaky test triage" }),
  );
  fireEvent.press(screen.getByRole("button", { name: "Delete" }));
  expect(alert.mock.calls.at(-1)?.[0]).toBe("Delete “Flaky test triage”?");
  expect(client.scheduledTasks.delete).not.toHaveBeenCalled();
  await actAsync(() => {
    alertButton(alert, "Delete").onPress?.();
  });
  expect(client.scheduledTasks.delete).toHaveBeenCalledWith(flaky.id);
  await waitFor(() => {
    expect(screen.queryByText("Flaky test triage")).toBeNull();
  });
  tree.unmount();
});

it("saves only changed fields and asks before discarding edits", async () => {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  const { client, tree } = renderSheet();
  await waitFor(() => {
    expect(screen.getByText("Today")).toBeTruthy();
  });
  fireEvent.press(screen.getByRole("button", { name: /Dependency review, / }));
  await waitFor(() => {
    expect(screen.getByText("Scheduled task")).toBeTruthy();
  });
  const save = () => screen.getByTestId("scheduled-task-save");
  expect(save()).toBeDisabled();

  fireEvent.changeText(screen.getByLabelText("Name"), "Deps");
  // Run now uses the saved settings, so it waits for the edit to be saved.
  expect(screen.getByTestId("task-header-run")).toBeDisabled();
  const close = present(
    screen.getAllByRole("button", { name: "Close" }).at(-1),
  );
  fireEvent.press(close);
  expect(alert.mock.calls.at(-1)?.[0]).toBe("Discard changes?");

  await actAsync(() => {
    fireEvent.press(save());
  });
  expect(client.scheduledTasks.update).toHaveBeenCalledWith(deps.id, {
    name: "Deps",
  });
  await waitFor(() => {
    expect(screen.queryByText("Scheduled task")).toBeNull();
  });
  expect(screen.getByText("Deps")).toBeTruthy();
  tree.unmount();
});

it("explains a failed load and retries", async () => {
  const client = mockClient();
  client.scheduledTasks.list
    .mockRejectedValueOnce(new Error("Server unavailable"))
    .mockResolvedValueOnce([deps]);
  const { tree } = renderSheet(client);
  await waitFor(() => {
    expect(screen.getByText("Couldn’t load scheduled tasks")).toBeTruthy();
  });
  expect(screen.getByText("Server unavailable")).toBeTruthy();
  await actAsync(() => {
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
  });
  await waitFor(() => {
    expect(screen.getByText("Dependency review")).toBeTruthy();
  });
  tree.unmount();
});
