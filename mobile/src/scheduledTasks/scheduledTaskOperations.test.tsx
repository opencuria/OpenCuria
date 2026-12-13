import { Alert, type AlertButton } from "react-native";
import { showToast } from "../ui/toast";
import { present } from "../platform/expectations.fixtures";
import {
  confirmDeleteTask,
  runTaskNow,
  setTaskEnabled,
} from "./scheduledTaskOperations";
import {
  NOW,
  api,
  asClient,
  at,
  billing,
  deps,
  mockClient,
  run,
} from "./scheduledTasks.fixtures";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

const toast = jest.mocked(showToast);

beforeEach(() => {
  toast.mockClear();
  jest.useFakeTimers({ now: NOW });
});
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe("runTaskNow", () => {
  it("names a started, queued or skipped run", async () => {
    const client = mockClient();
    client.scheduledTasks.run
      .mockResolvedValueOnce(run({ status: "running" }))
      .mockResolvedValueOnce(run({ status: "claimed" }))
      .mockResolvedValueOnce(run({ status: "skipped", reason: "busy_slot" }))
      .mockResolvedValueOnce(run({ status: "skipped", error: "No runner." }))
      .mockResolvedValueOnce(run({ status: "skipped", reason: "" }));
    for (let index = 0; index < 5; index += 1)
      await runTaskNow(asClient(client), deps, billing);
    expect(client.scheduledTasks.run).toHaveBeenCalledWith(deps.id);
    expect(toast.mock.calls.map(([options]) => options)).toEqual([
      {
        title: "Run started",
        message: "Dependency review is running in a new chat.",
        tone: "success",
      },
      {
        title: "Run queued",
        message: "Dependency review starts as soon as its workspace is ready.",
        tone: "success",
      },
      { title: "Run skipped", message: "busy slot", tone: "warning" },
      { title: "Run skipped", message: "No runner.", tone: "warning" },
      {
        title: "Run skipped",
        message: "The task did not start.",
        tone: "warning",
      },
    ]);
  });

  it("says a stopped workspace starts first and resolves to the run", async () => {
    const client = mockClient();
    const started = await runTaskNow(asClient(client), deps, api);
    expect(started).toMatchObject({ status: "running" });
    expect(toast.mock.calls[0]?.[0]).toEqual({
      title: "Starting workspace",
      message:
        "api-gateway starts before the run begins. This can take a minute.",
      tone: "info",
    });
    toast.mockClear();
    await runTaskNow(asClient(client), deps);
    expect(toast.mock.calls.map(([options]) => options.title)).toEqual([
      "Run started",
    ]);
  });

  it("reports a failure and resolves to null", async () => {
    const client = mockClient();
    client.scheduledTasks.run.mockRejectedValueOnce(new Error("Quota hit"));
    await expect(runTaskNow(asClient(client), deps, billing)).resolves.toBe(
      null,
    );
    expect(toast).toHaveBeenLastCalledWith({
      title: "Could not run task",
      message: "Quota hit",
      tone: "error",
    });
  });
});

describe("setTaskEnabled", () => {
  it("resumes with the next run and pauses with a note", async () => {
    const client = mockClient();
    client.scheduledTasks.update
      .mockResolvedValueOnce({ ...deps, next_run_at: at(3, 14, 30) })
      .mockResolvedValueOnce({ ...deps, next_run_at: "" })
      .mockResolvedValueOnce({ ...deps, enabled: false });
    const resumed = await setTaskEnabled(asClient(client), deps, true);
    await setTaskEnabled(asClient(client), deps, true);
    await setTaskEnabled(asClient(client), deps, false);
    expect(resumed).toMatchObject({ id: deps.id });
    expect(client.scheduledTasks.update.mock.calls).toEqual([
      [deps.id, { enabled: true }],
      [deps.id, { enabled: true }],
      [deps.id, { enabled: false }],
    ]);
    const [first, second, third] = toast.mock.calls.map(([options]) => options);
    expect(first).toMatchObject({ title: "Resumed", tone: "success" });
    expect(first?.message).toMatch(/^Next run .+\.$/);
    expect(second).toEqual({
      title: "Resumed",
      message: undefined,
      tone: "success",
    });
    expect(third).toEqual({
      title: "Paused",
      message: "Dependency review won’t run until you resume it.",
      tone: "info",
    });
  });

  it("names the failed direction and resolves to null", async () => {
    const client = mockClient();
    client.scheduledTasks.update
      .mockRejectedValueOnce(new Error("Gone"))
      .mockRejectedValueOnce(new Error(""));
    await expect(setTaskEnabled(asClient(client), deps, true)).resolves.toBe(
      null,
    );
    await expect(setTaskEnabled(asClient(client), deps, false)).resolves.toBe(
      null,
    );
    expect(toast.mock.calls.map(([options]) => options)).toEqual([
      { title: "Could not resume task", message: "Gone", tone: "error" },
      {
        title: "Could not pause task",
        message: "Please try again.",
        tone: "error",
      },
    ]);
  });
});

describe("confirmDeleteTask", () => {
  function askToDelete(client = mockClient(), onAccepted = jest.fn()) {
    const alert = jest
      .spyOn(Alert, "alert")
      .mockImplementation(() => undefined);
    const answer = confirmDeleteTask(asClient(client), deps, onAccepted);
    const call = present(alert.mock.calls[0]);
    const button = (text: string): AlertButton =>
      present(call[2]?.find((entry) => entry.text === text));
    return { client, onAccepted, answer, call, button };
  }

  it("asks first, deletes on confirmation and closes before the toast", async () => {
    const order: string[] = [];
    const onAccepted = jest.fn(() => order.push("accepted"));
    toast.mockImplementation(() => order.push("toast"));
    const { client, answer, call, button } = askToDelete(
      mockClient(),
      onAccepted,
    );
    expect(call[0]).toBe("Delete “Dependency review”?");
    expect(call[1]).toBe(
      "The schedule is removed. Chats from earlier runs stay.",
    );
    expect(client.scheduledTasks.delete).not.toHaveBeenCalled();
    button("Delete").onPress?.();
    await expect(answer).resolves.toBe(true);
    expect(client.scheduledTasks.delete).toHaveBeenCalledWith(deps.id);
    expect(order).toEqual(["accepted", "toast"]);
    expect(toast).toHaveBeenCalledWith({
      title: "Scheduled task deleted",
      tone: "info",
    });
  });

  it("resolves false when cancelled or dismissed", async () => {
    const cancelled = askToDelete();
    cancelled.button("Cancel").onPress?.();
    await expect(cancelled.answer).resolves.toBe(false);
    jest.restoreAllMocks();
    const dismissed = askToDelete();
    dismissed.call[3]?.onDismiss?.();
    await expect(dismissed.answer).resolves.toBe(false);
    expect(cancelled.client.scheduledTasks.delete).not.toHaveBeenCalled();
    expect(dismissed.onAccepted).not.toHaveBeenCalled();
  });

  it("reports a failed delete and keeps the sheet", async () => {
    const client = mockClient();
    client.scheduledTasks.delete.mockRejectedValueOnce(new Error("Locked"));
    const { answer, onAccepted, button } = askToDelete(client);
    button("Delete").onPress?.();
    await expect(answer).resolves.toBe(false);
    expect(onAccepted).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith({
      title: "Could not delete task",
      message: "Locked",
      tone: "error",
    });
  });
});
