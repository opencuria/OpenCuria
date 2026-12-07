/** A terminal client double with realtime events the test emits, shared by the terminal tests. */
import { act } from "@testing-library/react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";

/** A realtime listener; any payload the test emits reaches it as it is. */
interface Listener {
  deliver(payload: unknown): void;
}

type Terminal = OpenCuriaClient["terminal"];

export function fakeClient() {
  const listeners = new Map<string, Set<Listener>>();
  const terminal = {
    start: jest.fn<
      ReturnType<Terminal["start"]>,
      Parameters<Terminal["start"]>
    >(() => Promise.resolve({ task_id: "task" })),
    input: jest.fn<boolean, Parameters<Terminal["input"]>>(() => true),
    resize: jest.fn<boolean, Parameters<Terminal["resize"]>>(() => true),
    close: jest.fn<boolean, Parameters<Terminal["close"]>>(() => true),
  };
  const client = {
    terminal,
    realtime: {
      subscribeWorkspace: () => () => undefined,
      on: (event: string, handler: (payload: never) => void) => {
        const set = listeners.get(event) ?? new Set<Listener>();
        const listener: Listener = { deliver: handler };
        set.add(listener);
        listeners.set(event, set);
        return () => set.delete(listener);
      },
      onReconnect: () => () => undefined,
    },
  };
  const emit = (event: string, payload: unknown) => {
    for (const listener of listeners.get(event) ?? [])
      listener.deliver(payload);
  };
  return { client, terminal, emit };
}

export type Fake = ReturnType<typeof fakeClient>;

/** The shell started: the server reported this connection's terminal. */
export function started(fake: Fake) {
  act(() => {
    fake.emit("terminal:started", {
      workspace_id: "ws",
      terminal_id: "term",
      task_id: "task",
    });
  });
}

export const base64 = (text: string) =>
  Buffer.from(text, "utf8").toString("base64");
