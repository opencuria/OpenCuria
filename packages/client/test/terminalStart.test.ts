import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { requestTerminal } from "../src/terminalStart";
import {
  clientOptions,
  deferred,
  fetchStub,
  jsonResponse,
  MockSocket,
  mockSocketFactory,
  socketAt,
} from "./testUtils";

const GRID = { cols: 100, rows: 30 };

/** A real client whose start request the test answers, and its socket. */
function setup() {
  const sockets: MockSocket[] = [];
  const answer = deferred<Response>();
  const client = clientOptions().create(
    fetchStub(() => answer.promise),
    { socketFactory: mockSocketFactory(sockets) },
  );
  client.realtime.connect();
  const socket = socketAt(sockets, 0);
  socket.connect();
  const started = (
    terminalId: string,
    taskId: string | undefined,
    position?: number,
  ) => {
    socket.trigger("terminal:started", {
      workspace_id: "ws",
      terminal_id: terminalId,
      ...(taskId === undefined ? {} : { task_id: taskId }),
      ...(position === undefined ? {} : { position }),
    });
  };
  const failed = (error: string, taskId: string, workspaceId = "ws") => {
    socket.trigger("workspace:error", {
      workspace_id: workspaceId,
      task_id: taskId,
      error,
    });
  };
  const closed = () =>
    socket.emitted
      .filter((item) => item.event === "frontend:terminal_close")
      .map((item) => item.data);
  return {
    ...{ client, socket, started, failed, closed },
    answer: (taskId: string) => {
      answer.resolve(jsonResponse({ task_id: taskId }));
      return vi.advanceTimersByTimeAsync(0);
    },
    refuse: (status: number, detail: string) => {
      answer.resolve(jsonResponse({ detail }, status));
    },
  };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("requestTerminal", () => {
  it("adopts only its own start, however early it is announced", async () => {
    const { client, socket, started, answer } = setup();
    const request = requestTerminal(client, "ws", GRID);
    started("unnamed", undefined, 0);
    started("theirs", "other", 0);
    socket.trigger("terminal:started", {
      workspace_id: "elsewhere",
      terminal_id: "foreign",
      task_id: "task-1",
      position: 0,
    });
    started("mine", "task-1", 0);
    await answer("task-1");
    await expect(request.started).resolves.toEqual({
      terminalId: "mine",
      position: 0,
    });
  });

  it("takes shells of runners that do not number their output", async () => {
    const { client, started, answer } = setup();
    const request = requestTerminal(client, "ws", GRID);
    await answer("task-1");
    started("theirs", "other");
    started("mine", "task-1");
    await expect(request.started).resolves.toEqual({
      terminalId: "mine",
      position: undefined,
    });
  });

  it.each([
    ["SSH down", "SSH down"],
    ["", "Failed to start terminal"],
  ])("fails with what the runner said (%j)", async (error, message) => {
    const { client, failed, answer } = setup();
    const request = requestTerminal(client, "ws", GRID);
    failed("Other workspace", "task-1", "ws-2");
    failed("Other task", "task-0");
    failed(error, "task-1");
    const outcome = expect(request.started).rejects.toThrow(message);
    await answer("task-1");
    await outcome;
  });

  it("fails with what the server said", async () => {
    const { client, refuse } = setup();
    refuse(409, "Workspace is stopped");
    await expect(requestTerminal(client, "ws", GRID).started).rejects.toThrow(
      "Workspace is stopped",
    );
  });

  it("does not wait forever", async () => {
    const { client, started, answer, closed } = setup();
    const request = requestTerminal(client, "ws", GRID);
    const outcome = expect(request.started).rejects.toThrow(
      "did not start in time",
    );
    await answer("task-1");
    await vi.advanceTimersByTimeAsync(120_000);
    await outcome;
    started("late", "task-1", 0);
    expect(closed()).toEqual([]);
  });

  it("closes a shell that starts after nobody waits for it", async () => {
    const { client, started, answer, closed } = setup();
    const request = requestTerminal(client, "ws", GRID);
    request.abandon();
    await answer("task-1");
    expect(closed()).toEqual([]);
    started("late", "task-1", 0);
    expect(closed()).toEqual([{ workspace_id: "ws", terminal_id: "late" }]);
  });
});
