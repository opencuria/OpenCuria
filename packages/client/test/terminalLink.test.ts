import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TerminalLink, type TerminalLinkOptions } from "../src/terminalLink";
import {
  clientOptions,
  fetchStub,
  MockSocket,
  mockSocketFactory,
  socketAt,
} from "./testUtils";

const ADDRESS = { workspace_id: "ws", terminal_id: "t1" };

/** What the runner prints: the bytes of `text` from `position` on. */
function output(text: string, position?: number) {
  return {
    ...ADDRESS,
    data: btoa(text),
    ...(position === undefined ? {} : { position }),
  };
}

function decode(data: string): Uint8Array {
  return Uint8Array.from(atob(data), (char) => char.charCodeAt(0));
}

/** A link over a real client and a socket the test plays the server on. */
function setup(options: Partial<TerminalLinkOptions> = {}, connected = true) {
  const sockets: MockSocket[] = [];
  const client = clientOptions().create(fetchStub(), {
    socketFactory: mockSocketFactory(sockets),
  });
  client.realtime.connect();
  const socket = socketAt(sockets, 0);
  if (connected) socket.connect();
  const screen = { text: "", skipped: 0, live: [] as boolean[] };
  const onClosed = vi.fn<(reason: string) => void>();
  const onRefused = vi.fn<(error: string) => void>();
  const link = new TerminalLink({
    realtime: client.realtime,
    workspaceId: "ws",
    terminalId: "t1",
    decode,
    onOutput: (bytes) => {
      screen.text += new TextDecoder().decode(bytes);
    },
    onSkipped: () => {
      screen.skipped += 1;
    },
    onLive: (live) => {
      screen.live.push(live);
    },
    onClosed,
    onRefused,
    ...options,
  });
  /** Emits of one kind since the last look. */
  const sent = (event: string) => {
    const found = socket.emitted
      .filter((item) => item.event === `frontend:terminal_${event}`)
      .map((item) => item.data);
    socket.emitted = socket.emitted.filter(
      (item) => item.event !== `frontend:terminal_${event}`,
    );
    return found;
  };
  const drop = () => {
    socket.connected = false;
    socket.active = true;
    socket.trigger("disconnect", "transport close");
  };
  return { client, socket, link, screen, sent, drop, onClosed, onRefused };
}

const STARTED = { started: { position: 0 } };

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("a shell this connection started", () => {
  it("is live at once and shows its output", () => {
    const { socket, link, screen, sent } = setup(STARTED);
    expect(link.terminalId).toBe("t1");
    expect(screen.live).toEqual([true]);
    expect(sent("attach")).toEqual([]);
    expect(link.isStaleAnswer("\u001b[0n")).toBe(false);
    link.write("bHM=");
    link.resize(90, 20);
    link.resize(90, 20);
    expect(sent("input")).toEqual([{ ...ADDRESS, data: "bHM=" }]);
    expect(sent("resize")).toEqual([{ ...ADDRESS, cols: 90, rows: 20 }]);
    socket.trigger("terminal:output", output("$ ls\n", 0));
    socket.trigger("terminal:output", output("a.txt\n", 5));
    expect(screen.text).toBe("$ ls\na.txt\n");
  });

  it("ignores other shells and workspaces", () => {
    const { socket, screen, onClosed } = setup(STARTED);
    socket.trigger("terminal:output", {
      ...output("no", 0),
      terminal_id: "t2",
    });
    socket.trigger("terminal:output", {
      ...output("no", 0),
      workspace_id: "other",
    });
    socket.trigger("terminal:closed", { ...ADDRESS, terminal_id: "t2" });
    expect(screen.text).toBe("");
    expect(onClosed).not.toHaveBeenCalled();
  });

  it("goes on where the screen ends after a lost connection", () => {
    const { socket, link, screen, sent, drop } = setup(STARTED);
    link.resize(80, 24);
    socket.trigger("terminal:output", output("one ", 0));
    sent("resize");
    drop();
    expect(screen.live).toEqual([true, false]);
    link.write("YQ==");
    link.write("Yg==");
    link.resize(100, 30);
    socket.connect();
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: 4 }]);
    // Nothing typed goes out before the server knows this connection.
    expect(sent("input")).toEqual([]);

    // Output may overtake the answer; the runner repeats what was missed.
    socket.trigger("terminal:output", output("three", 8));
    socket.trigger("terminal:output", output("ne two ", 1));
    expect(screen.text).toBe("one ");
    socket.trigger("terminal:attached", { ...ADDRESS, position: 4 });
    expect(screen.text).toBe("one two three");
    expect(screen.skipped).toBe(0);
    expect(screen.live).toEqual([true, false, true]);
    expect(sent("input")).toEqual([
      { ...ADDRESS, data: "YQ==" },
      { ...ADDRESS, data: "Yg==" },
    ]);
    expect(sent("resize")).toEqual([{ ...ADDRESS, cols: 100, rows: 30 }]);

    // A repeated chunk is shown once.
    socket.trigger("terminal:output", output("three", 8));
    expect(screen.text).toBe("one two three");
  });

  it("sends its size again, which a dying connection may have lost", () => {
    const { socket, link, sent, drop } = setup(STARTED);
    link.resize(80, 24);
    link.resize(160, 50);
    expect(sent("resize")).toHaveLength(2);
    drop();
    socket.connect();
    socket.trigger("terminal:attached", { ...ADDRESS, position: 0 });
    link.resize(160, 50);
    expect(sent("resize")).toEqual([{ ...ADDRESS, cols: 160, rows: 50 }]);
  });

  it("tells when the runner no longer keeps what was missed", () => {
    const { socket, screen, drop } = setup(STARTED);
    socket.trigger("terminal:output", output("one ", 0));
    drop();
    socket.connect();
    socket.trigger("terminal:attached", { ...ADDRESS, position: 1_000 });
    socket.trigger("terminal:output", output("late", 1_000));
    expect(screen.skipped).toBe(1);
    expect(screen.text).toBe("one late");
  });

  it("asks again when a chunk is missing", async () => {
    const { socket, screen, sent } = setup(STARTED);
    socket.trigger("terminal:output", output("b", 1));
    expect(screen.text).toBe("");
    // The missing one was only late.
    socket.trigger("terminal:output", output("a", 0));
    expect(screen.text).toBe("ab");
    await vi.advanceTimersByTimeAsync(5_000);
    expect(sent("attach")).toEqual([]);

    socket.trigger("terminal:output", output("d", 3));
    socket.trigger("terminal:output", output("e", 4));
    await vi.advanceTimersByTimeAsync(1_999);
    expect(sent("attach")).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: 2 }]);
    socket.trigger("terminal:attached", { ...ADDRESS, position: 2 });
    socket.trigger("terminal:output", output("cde", 2));
    expect(screen.text).toBe("abcde");
  });

  it("keeps a bounded amount of typed text while away", () => {
    const { socket, link, sent, drop } = setup(STARTED);
    drop();
    link.write("a".repeat(60_000));
    link.write("b".repeat(10_000));
    link.write("c");
    socket.connect();
    socket.trigger("terminal:attached", { ...ADDRESS, position: 0 });
    expect(sent("input")).toEqual([
      { ...ADDRESS, data: "a".repeat(60_000) },
      { ...ADDRESS, data: "c" },
    ]);
  });
});

describe("a shell from before", () => {
  it("is attached from its first kept output on", () => {
    const { socket, screen, sent } = setup();
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: null }]);
    expect(screen.live).toEqual([]);
    socket.trigger("terminal:attached", { ...ADDRESS, position: 500 });
    socket.trigger("terminal:output", output("$ ", 500));
    expect(screen).toEqual({ text: "$ ", skipped: 0, live: [true] });
  });

  it("tells the answers to old output from what is typed", async () => {
    const { socket, link } = setup();
    const answers = [
      "\u001b[?1;2c",
      "\u001b[>0;276;0c",
      "\u001b[0n",
      "\u001b[12;40R",
      "\u001b[?25;1$y",
      "\u001b]11;rgb:1c1c/1c1c/1f1f\u001b\\",
      "\u001bP1$r0m\u001b\\",
    ];
    const typed = ["c", "\r", "\u001b", "\u001b[A", "\u001b[1;5C", "\u001bP"];
    const stale = () =>
      [...answers, ...typed].filter((t) => link.isStaleAnswer(t));

    expect(stale()).toEqual([]);
    socket.trigger("terminal:attached", { ...ADDRESS, position: 500 });
    expect(stale()).toEqual(answers);

    // Old output goes on for as long as it keeps coming.
    await vi.advanceTimersByTimeAsync(900);
    socket.trigger("terminal:output", output("vim", 500));
    await vi.advanceTimersByTimeAsync(999);
    expect(stale()).toEqual(answers);
    await vi.advanceTimersByTimeAsync(1);
    expect(stale()).toEqual([]);

    // What follows is new, whatever it asks.
    socket.trigger("terminal:output", output("vim", 503));
    expect(stale()).toEqual([]);
  });

  it("answers again although the output never pauses", async () => {
    const { socket, link } = setup();
    socket.trigger("terminal:attached", { ...ADDRESS, position: 0 });
    for (let position = 0; position < 20; position += 1) {
      expect(link.isStaleAnswer("\u001b[0n")).toBe(true);
      await vi.advanceTimersByTimeAsync(500);
      socket.trigger("terminal:output", output("y", position));
    }
    await vi.advanceTimersByTimeAsync(0);
    expect(link.isStaleAnswer("\u001b[0n")).toBe(false);
  });

  it("waits for the first connection", () => {
    const { socket, sent } = setup({}, false);
    expect(sent("attach")).toEqual([]);
    socket.connect();
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: null }]);
  });

  it("is asked for again while the runner is away", async () => {
    const { socket, sent, onRefused } = setup();
    sent("attach");
    const refuse = () => {
      socket.trigger("terminal:error", { ...ADDRESS, error: "Runner offline" });
    };
    for (const delay of [1_000, 2_000, 4_000, 8_000, 15_000, 15_000]) {
      refuse();
      await vi.advanceTimersByTimeAsync(delay - 1);
      expect(sent("attach")).toEqual([]);
      await vi.advanceTimersByTimeAsync(1);
      expect(sent("attach")).toHaveLength(1);
    }
    expect(onRefused).not.toHaveBeenCalled();

    // No answer at all.
    await vi.advanceTimersByTimeAsync(44_999);
    expect(sent("attach")).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(sent("attach")).toHaveLength(1);
  });

  it("ends when it is gone", async () => {
    const { socket, link, sent, onClosed } = setup();
    sent("attach");
    socket.trigger("terminal:closed", { ...ADDRESS, reason: "unknown" });
    expect(onClosed).toHaveBeenCalledExactlyOnceWith("unknown");
    link.write("bHM=");
    link.close();
    await vi.runAllTimersAsync();
    socket.trigger("terminal:closed", { ...ADDRESS, reason: "unknown" });
    expect(onClosed).toHaveBeenCalledTimes(1);
    expect(sent("input")).toEqual([]);
    expect(sent("close")).toEqual([]);
    expect(sent("attach")).toEqual([]);
  });
});

describe("the end of a link", () => {
  it("ends the shell on close", () => {
    const { socket, link, sent, onClosed } = setup(STARTED);
    link.close();
    expect(sent("close")).toEqual([ADDRESS]);
    socket.trigger("terminal:closed", { ...ADDRESS, reason: "closed" });
    expect(onClosed).not.toHaveBeenCalled();
  });

  it("leaves the shell alone on dispose", async () => {
    const { socket, link, screen, sent, drop } = setup();
    link.dispose();
    drop();
    socket.connect();
    socket.trigger("terminal:output", output("x", 0));
    await vi.runAllTimersAsync();
    expect(sent("close")).toEqual([]);
    expect(sent("attach")).toHaveLength(1);
    expect(screen.text).toBe("");
  });

  it("names the reason of a shell that ended", () => {
    const { socket, onClosed } = setup(STARTED);
    socket.trigger("terminal:closed", ADDRESS);
    expect(onClosed).toHaveBeenCalledExactlyOnceWith("");
  });

  it("says once that typed keys were refused, keeps the next ones and goes on", async () => {
    const { socket, link, screen, sent, onRefused } = setup(STARTED);
    link.resize(100, 30);
    for (const key of ["bA==", "cw==", "DQ=="]) link.write(key);
    expect(sent("input")).toHaveLength(3);
    // The server refuses all that waits in its row, one by one.
    for (const error of ["Runner offline", "Not sent", "Not sent"])
      socket.trigger("terminal:error", { ...ADDRESS, error });
    expect(onRefused).toHaveBeenCalledExactlyOnceWith("Runner offline");
    expect(screen.live).toEqual([true, false]);

    link.write("cHdk");
    expect(sent("input")).toEqual([]);
    expect(sent("resize")).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: 0 }]);
    socket.trigger("terminal:attached", { ...ADDRESS, position: 0 });
    expect(sent("input")).toEqual([{ ...ADDRESS, data: "cHdk" }]);
    // The size may be among what was refused.
    expect(sent("resize")).toEqual([{ ...ADDRESS, cols: 100, rows: 30 }]);
    expect(screen.live).toEqual([true, false, true]);
  });
});

describe("a runner that restarts", () => {
  const runner = (status: string, workspace = "ws") =>
    [
      `runner:${status}`,
      { workspace_id: workspace, runner_id: "runner" },
    ] as const;

  it("is waited for: typed keys and output are complete afterwards", async () => {
    const { socket, link, screen, sent, onRefused } = setup(STARTED);
    socket.trigger("terminal:output", output("$ ", 0));
    socket.trigger(...runner("offline", "other"));
    expect(screen.live).toEqual([true]);

    socket.trigger(...runner("offline"));
    expect(screen.live).toEqual([true, false]);
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: 2 }]);
    link.write("bHM=");
    // Away for longer than the server waits: nothing typed was lost.
    socket.trigger("terminal:error", { ...ADDRESS, error: "Runner offline" });
    expect(onRefused).not.toHaveBeenCalled();
    expect(sent("input")).toEqual([]);

    socket.trigger(...runner("online"));
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: 2 }]);
    socket.trigger("terminal:output", output("done", 2));
    socket.trigger("terminal:attached", { ...ADDRESS, position: 2 });
    expect(screen.text).toBe("$ done");
    expect(sent("input")).toEqual([{ ...ADDRESS, data: "bHM=" }]);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(sent("attach")).toEqual([]);
  });

  it("refuses what was typed right before", () => {
    const { socket, link, sent, onRefused } = setup(STARTED);
    link.write("bHM=");
    socket.trigger(...runner("offline"));
    expect(sent("attach")).toHaveLength(1);
    for (const error of ["Runner offline", "Not sent"])
      socket.trigger("terminal:error", { ...ADDRESS, error });
    expect(onRefused).toHaveBeenCalledExactlyOnceWith("Runner offline");
  });

  it("refuses nothing that an earlier interruption brought through", () => {
    const { socket, link, onRefused } = setup(STARTED);
    link.write("bHM=");
    socket.trigger(...runner("offline"));
    socket.trigger("terminal:attached", { ...ADDRESS, position: 0 });
    socket.trigger(...runner("offline"));
    socket.trigger("terminal:error", { ...ADDRESS, error: "Runner offline" });
    expect(onRefused).not.toHaveBeenCalled();
  });
});

describe("runners before 1.0", () => {
  // LEGACY(runner-without-capabilities)
  it("keep their shell on screen, nobody could attach to it again", async () => {
    const { socket, link, screen, sent, onRefused } = setup({ started: {} });
    link.write("bHM=");
    socket.trigger("runner:offline", { workspace_id: "ws", runner_id: "r" });
    socket.trigger("terminal:error", { ...ADDRESS, error: "Runner offline" });
    expect(onRefused).toHaveBeenCalledExactlyOnceWith("Runner offline");
    await vi.advanceTimersByTimeAsync(60_000);
    expect(sent("attach")).toEqual([]);
    expect(screen.live).toEqual([true]);
  });

  // LEGACY(runner-without-capabilities)
  it("send output without positions, shown as it comes", () => {
    const { socket, screen, sent, drop, onClosed } = setup({ started: {} });
    socket.trigger("terminal:output", output("a"));
    socket.trigger("terminal:output", output("a"));
    expect(screen.text).toBe("aa");
    drop();
    socket.connect();
    expect(sent("attach")).toEqual([{ ...ADDRESS, position: null }]);
    socket.trigger("terminal:closed", { ...ADDRESS, reason: "unknown" });
    expect(onClosed).toHaveBeenCalledExactlyOnceWith("unknown");
  });
});
