/** A terminal client double with realtime events the test emits, shared by the terminal tests. */
import { act } from "@testing-library/react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { actAsync } from "../../ui/testing.fixtures";
import { releaseTerminalSessions } from "./terminalSession";

/** A realtime listener; any payload the test emits reaches it as it is. */
interface Listener {
  deliver(payload: unknown): void;
}

type Terminal = OpenCuriaClient["terminal"];
type Command<T> = [workspaceId: string, terminalId: string, detail: T];

/** What a command of the realtime contract says besides its address. */
interface CommandPayload {
  workspace_id: string;
  terminal_id: string;
  data?: string;
  cols?: number;
  rows?: number;
  position?: number | null;
}

function newFake() {
  const listeners = new Map<string, Set<Listener>>();
  const command = <T>() => jest.fn<undefined, Command<T>>();
  /** The start request, and the commands the server got. */
  const terminal = {
    start: jest.fn<
      ReturnType<Terminal["start"]>,
      Parameters<Terminal["start"]>
    >(() => Promise.resolve({ task_id: "task" })),
    close: jest.fn<boolean, Parameters<Terminal["close"]>>(() => true),
    input: command<string | undefined>(),
    resize: command<{ cols?: number; rows?: number }>(),
    attach: command<number | null | undefined>(),
  };
  const emit = (event: string, payload: unknown) => {
    for (const listener of listeners.get(event) ?? [])
      listener.deliver(payload);
  };
  const realtime = {
    isConnected: true,
    subscribeWorkspace: () => () => undefined,
    on: (event: string, handler: (payload: never) => void) => {
      const set = listeners.get(event) ?? new Set<Listener>();
      const listener: Listener = { deliver: handler };
      set.add(listener);
      listeners.set(event, set);
      return () => set.delete(listener);
    },
    emit: (event: string, payload: unknown) => {
      const sent = payload as CommandPayload;
      const { workspace_id: workspace, terminal_id: id } = sent;
      if (event === "frontend:terminal_input")
        terminal.input(workspace, id, sent.data);
      if (event === "frontend:terminal_resize")
        terminal.resize(workspace, id, sent);
      if (event === "frontend:terminal_attach")
        terminal.attach(workspace, id, sent.position);
      if (event === "frontend:terminal_close") terminal.close(workspace, id);
      return realtime.isConnected;
    },
  };
  const client = {
    terminal,
    realtime,
    instance: {
      version: jest.fn(() => Promise.resolve({ version: "1.0", major: 1 })),
    },
  };
  /** The connection is lost, or there again. */
  const connect = (connected: boolean) => {
    realtime.isConnected = connected;
    emit(connected ? "connect" : "disconnect", undefined);
  };
  return { client, terminal, emit, connect };
}

export type Fake = ReturnType<typeof newFake>;

const fakes: Fake[] = [];

export function fakeClient(): Fake {
  const fake = newFake();
  fakes.push(fake);
  return fake;
}

/** Ends the sessions of every client so far and the starts still on their way. */
export function releaseFakes() {
  for (const { client, emit } of fakes.splice(0)) {
    releaseTerminalSessions(client);
    emit("workspace:error", {
      workspace_id: "ws",
      task_id: "task",
      error: "The test is over",
    });
  }
}

/** Lets a session look up the shell left open and take the server's answers. */
export async function settled() {
  for (let turn = 0; turn < 10; turn += 1) await actAsync(() => undefined);
}

/** The shell asked for started: the server reported this connection's terminal. */
export async function started(fake: Fake) {
  await settled();
  act(() => {
    fake.emit("terminal:started", {
      workspace_id: "ws",
      terminal_id: "term",
      task_id: "task",
      position: 0,
    });
  });
  await settled();
}

export const base64 = (text: string) =>
  Buffer.from(text, "utf8").toString("base64");
