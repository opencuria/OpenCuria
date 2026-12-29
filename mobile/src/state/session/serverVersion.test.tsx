import { act, renderHook } from "@testing-library/react-native";
import { ApiRequestError } from "@opencuria/client/api";
import { ConnectionError } from "@opencuria/client/connection";
import { mockClient } from "../../settings/testUtils";
import {
  appRelease,
  keepsTerminals,
  knowsMessageIds,
  serverVersion,
  useVersionCheck,
  versionProblem,
} from "./serverVersion";

jest.mock("expo-constants", () => ({
  __esModule: true,
  default: { expoConfig: { extra: { opencuriaVersion: "1.4" } } },
}));

type Version = Awaited<ReturnType<typeof serverVersion>>;

/** A server's version requests; a test answers them in turn. */
function instance() {
  return { version: jest.fn<Promise<NonNullable<Version>>, []>() };
}
const running = (version: string) => ({
  version,
  major: Number(version.split(".")[0]),
});
const missing = () => new ApiRequestError(404, "Not Found");
const away = () => new ConnectionError();

describe("serverVersion", () => {
  it("asks a server once until it is asked again", async () => {
    const server = instance();
    server.version.mockResolvedValueOnce(running("1.4"));
    await expect(serverVersion(server)).resolves.toEqual(running("1.4"));
    await expect(serverVersion(server)).resolves.toEqual(running("1.4"));
    expect(server.version).toHaveBeenCalledTimes(1);
    server.version.mockResolvedValueOnce(running("1.5"));
    await expect(serverVersion(server, true)).resolves.toEqual(running("1.5"));
    await expect(serverVersion(server)).resolves.toEqual(running("1.5"));
  });

  it("keeps the last answer while the server is away, and asks when it had none", async () => {
    const server = instance();
    server.version.mockRejectedValueOnce(away());
    await expect(serverVersion(server)).rejects.toThrow(ConnectionError);
    server.version.mockResolvedValueOnce(running("1.4"));
    await expect(serverVersion(server)).resolves.toEqual(running("1.4"));
    server.version.mockRejectedValueOnce(away());
    await expect(serverVersion(server, true)).rejects.toThrow(ConnectionError);
    await expect(serverVersion(server)).resolves.toEqual(running("1.4"));
    expect(server.version).toHaveBeenCalledTimes(3);
  });

  it("answers from what it knows while the server is asked again", async () => {
    const server = instance();
    server.version.mockResolvedValueOnce(running("1.4"));
    await serverVersion(server);
    const answers: ((error: Error) => void)[] = [];
    server.version.mockImplementation(
      () =>
        new Promise((_, reject) => {
          answers.push(reject);
        }),
    );
    const checks = [serverVersion(server, true), serverVersion(server, true)];
    const ended = Promise.allSettled(checks);
    // A message that leaves meanwhile does not depend on these checks.
    await expect(knowsMessageIds(server)).resolves.toBe(true);
    for (const fail of answers) fail(away());
    await expect(ended).resolves.toMatchObject([
      { status: "rejected" },
      { status: "rejected" },
    ]);
    await expect(knowsMessageIds(server)).resolves.toBe(true);
    expect(server.version).toHaveBeenCalledTimes(3);
  });

  it("asks a server that is not known once for everyone who waits", async () => {
    const server = instance();
    server.version.mockResolvedValueOnce(running("1.4"));
    await expect(
      Promise.all([knowsMessageIds(server), keepsTerminals(server)]),
    ).resolves.toEqual([true, true]);
    expect(server.version).toHaveBeenCalledTimes(1);
  });

  it("keeps the answer to its last question", async () => {
    const server = instance();
    const answers: ((version: ReturnType<typeof running>) => void)[] = [];
    server.version.mockImplementation(
      () =>
        new Promise((resolve) => {
          answers.push(resolve);
        }),
    );
    const checks = [serverVersion(server, true), serverVersion(server, true)];
    answers[1]?.(running("1.5"));
    answers[0]?.(running("1.4"));
    await Promise.all(checks);
    await expect(serverVersion(server)).resolves.toEqual(running("1.5"));
  });

  it("knows a server before 1.0 by its missing endpoint", async () => {
    // LEGACY(server-without-version)
    const old = instance();
    old.version.mockRejectedValueOnce(missing());
    await expect(serverVersion(old)).resolves.toBeNull();
    await expect(knowsMessageIds(old)).resolves.toBe(false);
    await expect(keepsTerminals(old)).resolves.toBe(false);

    const current = instance();
    current.version.mockResolvedValueOnce(running("1.0"));
    await expect(knowsMessageIds(current)).resolves.toBe(true);
    await expect(keepsTerminals(current)).resolves.toBe(true);
  });
});

describe("versionProblem", () => {
  it.each<[string, string]>([
    ["1.4", "1.0"],
    ["1.0", "1.9"],
    ["1.4-dev.12", "1.4"],
    // Checkouts are the newest there is.
    ["0.0-local", "2.0"],
    ["1.4", "0.0-local"],
  ])("app %s works with server %s", (app, server) => {
    expect(versionProblem(running(server), app)).toBeNull();
  });

  it("works with a server before 1.0 as before", () => {
    // LEGACY(server-without-version)
    expect(versionProblem(null, "1.4")).toBeNull();
  });

  it("asks to update the app for a server of a newer major version", () => {
    expect(appRelease()).toBe("1.4");
    expect(versionProblem(running("2.0"))).toEqual({
      title: "Please update the app",
      message:
        "This server runs OpenCuria 2.0. Version 1.4 of the app does not work with it any more.",
    });
  });

  it("says that a server of an older major version needs the update", () => {
    expect(versionProblem(running("1.9"), "2.1")).toEqual({
      title: "This server is too old",
      message:
        "It runs OpenCuria 1.9, and this app needs at least 2.0. Ask whoever runs the server to update it.",
    });
  });
});

describe("useVersionCheck", () => {
  function setup(offline = false) {
    const server = instance();
    const reconnects = new Set<() => void>();
    const client = mockClient({
      instance: server,
      realtime: {
        onReconnect: (listener: () => void) => {
          reconnects.add(listener);
          return () => reconnects.delete(listener);
        },
      },
    });
    server.version.mockResolvedValue(running("1.4"));
    const hook = renderHook(
      (props: { client: typeof client | null; offline: boolean }) =>
        useVersionCheck(props.client, props.offline),
      { initialProps: { client, offline } },
    );
    const settle = () => act(() => Promise.resolve());
    return { server, reconnects, client, hook, settle };
  }

  it("follows a server that comes back with another version", async () => {
    const { server, reconnects, hook, settle } = setup();
    await settle();
    expect(hook.result.current.versionProblem).toBeNull();

    server.version.mockResolvedValue(running("2.0"));
    act(() => {
      for (const reconnected of reconnects) reconnected();
    });
    await settle();
    expect(hook.result.current.versionProblem?.title).toBe(
      "Please update the app",
    );

    server.version.mockResolvedValue(running("1.5"));
    await act(() => hook.result.current.checkVersion());
    expect(hook.result.current.versionProblem).toBeNull();
  });

  it("asks when the app is online again and keeps what it knew without an answer", async () => {
    const { server, client, hook, settle } = setup(true);
    await settle();
    expect(server.version).not.toHaveBeenCalled();
    server.version.mockResolvedValue(running("2.0"));
    hook.rerender({ client, offline: false });
    await settle();
    expect(hook.result.current.versionProblem).not.toBeNull();
    server.version.mockRejectedValue(away());
    await act(() => hook.result.current.checkVersion());
    expect(hook.result.current.versionProblem).not.toBeNull();
  });

  it("forgets the server with its sign-in", async () => {
    const { server, reconnects, hook, settle } = setup();
    server.version.mockResolvedValue(running("2.0"));
    await settle();
    hook.rerender({ client: null, offline: false });
    expect(hook.result.current.versionProblem).toBeNull();
    expect(reconnects.size).toBe(0);
    await act(() => hook.result.current.checkVersion());
    expect(hook.result.current.versionProblem).toBeNull();
  });
});
