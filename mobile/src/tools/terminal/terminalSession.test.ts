import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@opencuria/client/api";
import { __values } from "../../platform/test-mocks/expo-secure-store";
import { encodeTerminalInput } from "../utf8";
import {
  TerminalSession,
  getTerminalSession,
  leaveTerminalSessions,
  releaseTerminalSessions,
  type TerminalClient,
} from "./terminalSession";

/** A realtime listener; any payload the test emits reaches it as it is. */
interface Listener {
  deliver(payload: unknown): void;
}

const mine = { workspace_id: "ws", terminal_id: "mine" };
const bytes = (text: string) => Buffer.from(text, "utf8").toString("base64");

/** The server's side of one client: its answers, its events, what it got. */
function serverSide() {
  const handlers = new Map<string, Set<Listener>>();
  let starts = 0;
  const terminal = {
    start: vi.fn<TerminalClient["terminal"]["start"]>(() => {
      starts += 1;
      return Promise.resolve({ task_id: `t${String(starts)}` });
    }),
    close: vi.fn<TerminalClient["terminal"]["close"]>(() => true),
  };
  const commands: { event: string; payload: unknown }[] = [];
  const version = vi.fn<TerminalClient["instance"]["version"]>(() =>
    Promise.resolve({ version: "1.2", major: 1 }),
  );
  const realtime = {
    isConnected: true,
    subscribeWorkspace: vi.fn(() => () => undefined),
    on: (event: string, handler: (payload: never) => void) => {
      const set = handlers.get(event) ?? new Set<Listener>();
      const listener: Listener = { deliver: handler };
      set.add(listener);
      handlers.set(event, set);
      return () => set.delete(listener);
    },
    emit: (event: string, payload: unknown) => {
      if (realtime.isConnected) commands.push({ event, payload });
      return realtime.isConnected;
    },
  };
  const client: TerminalClient = { terminal, realtime, instance: { version } };
  const emit = (event: string, payload: unknown) => {
    for (const listener of [...(handlers.get(event) ?? [])])
      listener.deliver(payload);
  };
  return {
    ...{ client, terminal, version, emit },
    /** Commands of one kind since the last look. */
    sent: (kind: string) => {
      const found = commands.filter(
        (item) => item.event === `frontend:terminal_${kind}`,
      );
      for (const item of found) commands.splice(commands.indexOf(item), 1);
      return found.map((item) => item.payload);
    },
    started: async (task: string, id = "mine", position?: number) => {
      emit("terminal:started", {
        workspace_id: "ws",
        terminal_id: id,
        task_id: task,
        ...(position === undefined ? {} : { position }),
      });
      await flush();
    },
    output: (text: string, position?: number) => {
      emit("terminal:output", {
        ...mine,
        data: bytes(text),
        ...(position === undefined ? {} : { position }),
      });
    },
    disconnect: () => {
      realtime.isConnected = false;
      emit("disconnect", "transport close");
    },
    connect: () => {
      realtime.isConnected = true;
      emit("connect", undefined);
    },
  };
}

type Server = ReturnType<typeof serverSide>;

const flush = () => vi.advanceTimersByTimeAsync(0);
const sessions: TerminalSession[] = [];

function sessionOf(server: Server): TerminalSession {
  const session = new TerminalSession(server.client, "ws");
  sessions.push(session);
  return session;
}

/** A session whose shell runs and printed "$ ". */
async function running(server: Server) {
  const session = sessionOf(server);
  session.start();
  await flush();
  await server.started("t1", "mine", 0);
  server.output("$ ", 0);
  return session;
}

/** The system ended the app: nothing is closed, and a new process begins. */
function restartedApp(session: TerminalSession): Server {
  session.leave();
  return serverSide();
}

beforeEach(() => {
  vi.useFakeTimers();
  __values.clear();
});

afterEach(async () => {
  for (const session of sessions.splice(0)) session.dispose();
  await flush();
  vi.useRealTimers();
});

describe("TerminalSession", () => {
  it("starts a shell in the measured size and shows only its output", async () => {
    const server = serverSide();
    const session = sessionOf(server);
    const output: string[] = [];
    session.onOutput((data) => output.push(data));
    session.resize({ cols: 100.6, rows: 30 });
    session.start();
    session.start();
    await flush();
    expect(server.terminal.start.mock.calls).toEqual([["ws", 100, 30]]);
    await server.started("t-other", "other", 0);
    expect(session.getSnapshot().status).toBe("starting");
    await server.started("t1", "mine", 0);
    expect(session.getSnapshot()).toMatchObject({
      status: "running",
      terminalId: "mine",
    });
    expect(server.sent("resize")).toEqual([{ ...mine, cols: 100, rows: 30 }]);

    const euro = Buffer.from("€", "utf8");
    server.emit("terminal:output", {
      ...mine,
      data: euro.subarray(0, 1).toString("base64"),
      position: 0,
    });
    server.emit("terminal:output", {
      ...mine,
      data: euro.subarray(1).toString("base64"),
      position: 1,
    });
    server.emit("terminal:output", {
      ...mine,
      terminal_id: "foreign",
      data: bytes("x"),
      position: 0,
    });
    expect(output.join("")).toBe("€");
    expect(session.getHistory()).toBe("€");
    expect(session.write("ls\r")).toBe(true);
    expect(session.write("")).toBe(false);
    expect(server.sent("input")).toEqual([
      { ...mine, data: encodeTerminalInput("ls\r") },
    ]);
  });

  it("prints a refused command of its own shell and keeps the shell", async () => {
    const server = serverSide();
    const session = await running(server);
    session.write("ls");
    const refusal = { error: "The workspace is busy.", code: "busy" };
    server.emit("terminal:error", { ...mine, terminal_id: "x", ...refusal });
    server.emit("terminal:error", { ...mine, ...refusal });
    expect(session.getHistory()).toBe(
      "$ \r\n\u001b[31m[The workspace is busy.]\u001b[0m\r\n",
    );
    expect(session.getSnapshot().status).toBe("running");
  });

  it("goes on in the same shell after a lost connection, output and typing complete", async () => {
    const server = serverSide();
    const session = await running(server);
    server.disconnect();
    expect(session.write("ls\r")).toBe(true);
    expect(session.getSnapshot().interrupted).toBe(false);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(session.getSnapshot()).toMatchObject({
      status: "running",
      interrupted: true,
    });

    server.connect();
    await flush();
    expect(server.sent("attach")).toEqual([{ ...mine, position: 2 }]);
    expect(server.sent("input")).toEqual([]);
    server.emit("terminal:attached", { ...mine, position: 2 });
    expect(session.getSnapshot()).toMatchObject({
      status: "running",
      interrupted: false,
      terminalId: "mine",
    });
    expect(server.sent("input")).toEqual([
      { ...mine, data: encodeTerminalInput("ls\r") },
    ]);
    // The runner repeats from there; what is known already is left out.
    server.output("$ a.txt", 0);
    expect(session.getHistory()).toBe("$ a.txt");
    expect(server.terminal.start).toHaveBeenCalledTimes(1);
  });

  it("does not mention a short interruption", async () => {
    const server = serverSide();
    const session = await running(server);
    const seen: boolean[] = [];
    session.subscribe(() => seen.push(session.getSnapshot().interrupted));
    server.disconnect();
    await vi.advanceTimersByTimeAsync(500);
    server.connect();
    server.emit("terminal:attached", { ...mine, position: 2 });
    await vi.advanceTimersByTimeAsync(2_000);
    expect(seen).not.toContain(true);
  });

  it("says when output is missing", async () => {
    const server = serverSide();
    const session = await running(server);
    server.disconnect();
    server.connect();
    server.emit("terminal:attached", { ...mine, position: 90 });
    server.output("end", 90);
    expect(session.getHistory()).toBe(
      "$ \r\n\u001b[33m[Some output is missing here]\u001b[0m\r\nend",
    );
  });

  it.each([
    ["idle", "Terminal closed after inactivity"],
    ["detached", "Terminal closed after a long interruption"],
    [undefined, "Terminal session ended"],
  ])(
    "tells the end of the shell (%s) and offers a new one",
    async (reason, text) => {
      const server = serverSide();
      const session = await running(server);
      server.emit("terminal:closed", {
        ...mine,
        ...(reason ? { reason } : {}),
      });
      expect(session.getSnapshot()).toMatchObject({
        status: "ended",
        terminalId: null,
      });
      expect(session.getHistory()).toContain(`[${text}]`);
      expect(session.write("x")).toBe(false);

      const { generation } = session.getSnapshot();
      session.start();
      await flush();
      expect(session.getSnapshot()).toMatchObject({
        status: "starting",
        generation: generation + 1,
      });
      expect(session.getHistory()).toBe("");
      expect(server.terminal.start).toHaveBeenCalledTimes(2);
    },
  );

  it("reports a failed start, and tries again only when asked", async () => {
    const server = serverSide();
    const session = sessionOf(server);
    session.start();
    await flush();
    server.emit("workspace:error", {
      workspace_id: "ws",
      task_id: "t1",
      error: "Runner offline",
    });
    await flush();
    expect(session.getSnapshot()).toMatchObject({
      status: "error",
      error: "Runner offline",
    });
    server.disconnect();
    server.connect();
    await flush();
    expect(server.terminal.start).toHaveBeenCalledTimes(1);
    session.start();
    await flush();
    await server.started("t2", "mine", 0);
    expect(session.getSnapshot()).toMatchObject({
      status: "running",
      error: null,
    });
  });

  it("starts by itself once a silent server is back", async () => {
    const server = serverSide();
    server.terminal.start.mockRejectedValueOnce(
      new ApiRequestError(502, "Bad Gateway"),
    );
    const session = sessionOf(server);
    session.start();
    await flush();
    expect(session.getSnapshot()).toMatchObject({
      status: "error",
      error: "The server did not answer. Check your connection and try again.",
    });
    server.disconnect();
    server.connect();
    await flush();
    await server.started("t1", "mine", 0);
    expect(session.getSnapshot().status).toBe("running");
  });

  it("starts on the next connection when there is none, or when it broke meanwhile", async () => {
    const server = serverSide();
    server.disconnect();
    const session = sessionOf(server);
    session.start();
    await flush();
    expect(server.terminal.start).not.toHaveBeenCalled();
    server.connect();
    await flush();
    expect(server.terminal.start).toHaveBeenCalledTimes(1);

    server.disconnect();
    server.connect();
    await flush();
    expect(server.terminal.start).toHaveBeenCalledTimes(2);
    // The shell of the first request starts after all: nobody shows it.
    await server.started("t1", "late", 0);
    expect(server.terminal.close).toHaveBeenCalledWith("ws", "late");
    await server.started("t2", "mine", 0);
    expect(session.getSnapshot()).toMatchObject({
      status: "running",
      terminalId: "mine",
    });
  });

  it("restarts with a clean screen and closes the old shell", async () => {
    const server = serverSide();
    const session = await running(server);
    session.restart();
    await flush();
    expect(server.sent("close")).toEqual([mine]);
    expect(session.getHistory()).toBe("");
    await server.started("t2", "next", 0);
    expect(session.getSnapshot()).toMatchObject({
      status: "running",
      terminalId: "next",
    });
  });

  it("goes back to the shell it had open after the system ended the app", async () => {
    const before = serverSide();
    const session = await running(before);
    await flush();
    const server = restartedApp(session);
    expect(before.sent("close")).toEqual([]);

    const again = sessionOf(server);
    again.start();
    await flush();
    expect(server.sent("attach")).toEqual([{ ...mine, position: null }]);
    expect(again.getSnapshot().status).toBe("starting");
    server.emit("terminal:attached", { ...mine, position: 0 });
    server.output("$ still here", 0);
    expect(again.getSnapshot()).toMatchObject({
      status: "running",
      terminalId: "mine",
    });
    expect(again.getHistory()).toBe("$ still here");
    // The emulator answers questions out of that old output: not for the shell.
    again.write("\u001b[0n");
    expect(server.sent("input")).toEqual([]);
    expect(server.terminal.start).not.toHaveBeenCalled();
  });

  it("starts a new shell without a word when the one left open is gone", async () => {
    const server = restartedApp(await running(serverSide()));
    const session = sessionOf(server);
    session.start();
    await flush();
    server.emit("terminal:closed", { ...mine, reason: "unknown" });
    await flush();
    await server.started("t1", "next", 0);
    expect(session.getSnapshot()).toMatchObject({
      status: "running",
      terminalId: "next",
    });
    expect(session.getHistory()).toBe("");
  });

  it("does not look for a shell that was closed", async () => {
    const before = serverSide();
    const session = await running(before);
    session.dispose();
    session.dispose();
    expect(before.sent("close")).toEqual([mine]);
    await flush();
    const server = serverSide();
    sessionOf(server).start();
    await flush();
    expect(server.sent("attach")).toEqual([]);
    expect(server.terminal.start).toHaveBeenCalledTimes(1);
  });

  it("starts a shell when what was left open cannot be read", async () => {
    const server = restartedApp(await running(serverSide()));
    server.version.mockRejectedValue(new Error("Broken"));
    sessionOf(server).start();
    await flush();
    expect(server.sent("attach")).toEqual([]);
    expect(server.terminal.start).toHaveBeenCalledTimes(1);
  });

  it("a restart during the look back wins", async () => {
    const server = restartedApp(await running(serverSide()));
    const session = sessionOf(server);
    session.start();
    session.restart();
    await flush();
    expect(server.sent("attach")).toEqual([]);
    expect(server.terminal.start).toHaveBeenCalledTimes(1);
  });

  describe("LEGACY(server-without-version)", () => {
    const old = () => {
      const server = serverSide();
      server.version.mockRejectedValue(
        new ApiRequestError(404, "Not Found", "not_found"),
      );
      return server;
    };

    it("opens a new shell after a lost connection, which ended the old one", async () => {
      const server = old();
      const session = sessionOf(server);
      session.start();
      await flush();
      await server.started("t1");
      server.output("$ ");
      server.disconnect();
      server.connect();
      await flush();
      expect(server.sent("close")).toEqual([mine]);
      expect(server.terminal.start).toHaveBeenCalledTimes(2);
      await server.started("t2", "next");
      expect(session.getSnapshot()).toMatchObject({
        status: "running",
        interrupted: false,
        terminalId: "next",
      });
      expect(session.getHistory()).toBe(
        "$ \r\n\u001b[33m[Connection restored — started a new shell]\u001b[0m\r\n",
      );
    });

    it("does not ask for a shell left open", async () => {
      restartedApp(await running(serverSide()));
      const server = old();
      sessionOf(server).start();
      await flush();
      expect(server.sent("attach")).toEqual([]);
      expect(server.terminal.start).toHaveBeenCalledTimes(1);
    });
  });
});

describe("the sessions of a client", () => {
  /** The workspace's shell of `server`, running. */
  async function shared(server: Server) {
    const session = getTerminalSession(server.client, "ws");
    sessions.push(session);
    session.start();
    await flush();
    await server.started("t1", "mine", 0);
    return session;
  }

  it("keeps one per workspace until the client is released", async () => {
    const server = serverSide();
    const first = await shared(server);
    expect(getTerminalSession(server.client, "ws")).toBe(first);
    releaseTerminalSessions(server.client);
    releaseTerminalSessions(server.client);
    expect(server.sent("close")).toEqual([mine]);
    expect(getTerminalSession(server.client, "ws")).not.toBe(first);
  });

  it("leaves its shells running for screens that come back", async () => {
    const server = serverSide();
    const first = await shared(server);
    leaveTerminalSessions(server.client);
    expect(server.sent("close")).toEqual([]);
    await flush();
    const next = getTerminalSession(server.client, "ws");
    sessions.push(next);
    expect(next).not.toBe(first);
    next.start();
    await flush();
    expect(server.sent("attach")).toEqual([{ ...mine, position: null }]);
  });
});
