import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { describe, expect, it, vi } from "vitest";

// The script published apps run; not tested next to it because inspector/ is
// an Android asset directory, so every file in it ships inside the app.
const SCRIPT = readFileSync(
  new URL(
    "../../modules/opencuria-app-runtime/inspector/app-inspector.js",
    import.meta.url,
  ),
  "utf8",
);

type Listener = () => void;

/** React Native's XMLHttpRequest, as far as the inspector touches it. */
class FakeRequest {
  status = 0;
  private readonly listeners: Listener[] = [];

  open(method: string, url: string): void {
    this.opened = { method, url };
  }

  send(): void {
    this.sent = true;
  }

  addEventListener(_event: "loadend", listener: Listener): void {
    this.listeners.push(listener);
  }

  finish(status: number): void {
    this.status = status;
    for (const listener of this.listeners) listener();
  }

  opened: { method: string; url: string } | null = null;
  sent = false;
}

interface Runtime {
  reports: Record<string, unknown>[];
  logged: unknown[][];
  timers: (() => void)[];
  global: Record<string, unknown>;
  run(): void;
}

/** A published app's JavaScript globals, with the parts present so far. */
function appRuntime(parts: Record<string, unknown> = {}): Runtime {
  const reports: Record<string, unknown>[] = [];
  const logged: unknown[][] = [];
  const timers: (() => void)[] = [];
  const global: Record<string, unknown> = {
    __opencuriaInspectorReport: (json: string) => {
      const event: unknown = JSON.parse(json);
      if (typeof event === "object" && event !== null)
        reports.push({ ...event });
    },
    nativeLoggingHook: (...args: unknown[]) => {
      logged.push(args);
    },
    setTimeout: (callback: () => void) => {
      timers.push(callback);
    },
    ...parts,
  };
  runInNewContext("", global);
  return {
    reports,
    logged,
    timers,
    global,
    run: () => {
      runInNewContext(SCRIPT, global);
    },
  };
}

/** An error of the app's own realm, as its code would throw it. */
function appError(app: Runtime, message: string): unknown {
  const error: unknown = runInNewContext(
    `new Error(${JSON.stringify(message)})`,
    app.global,
  );
  return error;
}

/** Calls a function the inspector installed on the app's globals. */
function call(
  owner: Record<string, unknown>,
  name: string,
  ...args: unknown[]
) {
  const target = owner[name];
  if (typeof target !== "function") throw new Error(`${name} is missing`);
  const result: unknown = Reflect.apply(target, owner, args);
  return result;
}

function errorUtils() {
  let handler: unknown = vi.fn();
  return {
    previous: handler,
    getGlobalHandler: () => handler,
    setGlobalHandler: (next: unknown) => {
      handler = next;
    },
    handler: () => handler,
  };
}

describe("app inspector", () => {
  it("reports console lines and still logs them natively", () => {
    const app = appRuntime();
    app.run();
    call(app.global, "nativeLoggingHook", "hello", 2);
    expect(app.reports).toEqual([
      expect.objectContaining({ kind: "log", level: "warn", message: "hello" }),
    ]);
    expect(app.logged).toEqual([["hello", 2]]);
  });

  it("hooks each part once across both runs", () => {
    const app = appRuntime({ XMLHttpRequest: FakeRequest });
    app.run();
    app.run();
    call(app.global, "nativeLoggingHook", "once", 1);
    expect(app.reports).toHaveLength(1);
    expect(app.logged).toHaveLength(1);
  });

  it("reports requests without query values, headers or bodies", () => {
    const app = appRuntime({ XMLHttpRequest: FakeRequest });
    app.run();
    const request = new FakeRequest();
    request.open("post", "https://api.example.test/items?token=secret&q=1#x");
    request.send();
    request.finish(201);
    expect(request.opened?.url).toContain("token=secret");
    expect(request.sent).toBe(true);
    expect(app.reports).toEqual([
      expect.objectContaining({
        kind: "network",
        method: "POST",
        url: "https://api.example.test/items?token=…&q=…",
        status: 201,
        message: "",
      }),
    ]);
    const failed = new FakeRequest();
    failed.open("get", "https://api.example.test/");
    failed.send();
    failed.finish(0);
    expect(app.reports[1]).toMatchObject({
      status: 0,
      message: "Network request failed",
    });
  });

  it("reports native fetch results and failures", async () => {
    const fetch = vi.fn();
    const app = appRuntime({ XMLHttpRequest: FakeRequest, fetch });
    fetch
      .mockResolvedValueOnce({ status: 404 })
      .mockRejectedValueOnce(appError(app, "offline"));
    app.run();
    await expect(
      call(app.global, "fetch", "https://example.test/a?id=7", {
        method: "put",
      }),
    ).resolves.toEqual({ status: 404 });
    await expect(
      call(app.global, "fetch", { url: "https://example.test/b" }),
    ).rejects.toThrow("offline");
    expect(app.reports).toEqual([
      expect.objectContaining({
        kind: "network",
        method: "PUT",
        url: "https://example.test/a?id=…",
        status: 404,
      }),
      expect.objectContaining({
        method: "GET",
        url: "https://example.test/b",
        status: 0,
        message: "offline",
      }),
    ]);
  });

  it("leaves React Native's fetch polyfill to the request hook", () => {
    const fetch = Object.assign(vi.fn(), { polyfill: true });
    const app = appRuntime({ XMLHttpRequest: FakeRequest, fetch });
    app.run();
    expect(app.global["fetch"]).toBe(fetch);
  });

  it("reports uncaught errors before the app's own handler", () => {
    const errors = errorUtils();
    const app = appRuntime({ ErrorUtils: errors });
    app.run();
    const boom = appError(app, "boom");
    call({ handle: errors.handler() }, "handle", boom, true);
    expect(app.reports).toEqual([
      expect.objectContaining({
        kind: "error",
        level: "error",
        message: "Fatal: boom",
      }),
    ]);
    expect(errors.previous).toHaveBeenCalledWith(boom, true);
  });

  it("hooks requests and errors once the bundle provides them", () => {
    const app = appRuntime();
    app.run();
    expect(app.timers).toHaveLength(1);
    app.global["XMLHttpRequest"] = FakeRequest;
    app.global["ErrorUtils"] = errorUtils();
    app.global["fetch"] = vi.fn();
    app.timers[0]?.();
    expect(app.timers).toHaveLength(1);
    const request = new FakeRequest();
    request.open("get", "https://example.test/");
    request.send();
    request.finish(200);
    expect(app.reports).toEqual([
      expect.objectContaining({ kind: "network", status: 200 }),
    ]);
  });

  it("gives up retrying after a hundred attempts", () => {
    const app = appRuntime();
    app.run();
    for (let attempt = 0; attempt < 120; attempt++) app.timers[attempt]?.();
    expect(app.timers).toHaveLength(100);
  });

  it("sends at most forty events per second", () => {
    const app = appRuntime();
    app.run();
    for (let line = 0; line < 50; line++)
      call(app.global, "nativeLoggingHook", `line ${String(line)}`, 1);
    expect(app.reports.length).toBeLessThanOrEqual(40);
    expect(app.logged).toHaveLength(50);
  });
});
