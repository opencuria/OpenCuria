/** Whether this app and its server can work together. */
import { useCallback, useEffect, useState } from "react";
import Constants from "expo-constants";
import { DEVELOPMENT_VERSION } from "@opencuria/chat-core/runnerUpdate";
import { ApiRequestError } from "@opencuria/client/api";
import type { OpenCuriaClient } from "@opencuria/client/client";

type InstanceApi = Pick<OpenCuriaClient["instance"], "version">;
type ServerVersion = Awaited<ReturnType<InstanceApi["version"]>>;

/** Why this app cannot work with its server, for display. */
export interface VersionProblem {
  title: string;
  message: string;
}

const extra = Constants.expoConfig?.extra as
  | { opencuriaVersion?: string }
  | undefined;

/** The release this build belongs to (app.config.ts). */
export function appRelease(): string {
  return extra?.opencuriaVersion ?? DEVELOPMENT_VERSION;
}

/** What a server said last, and the newest question it has not answered. */
interface KnownServer {
  version?: ServerVersion | null;
  asking?: Promise<ServerVersion | null>;
}

const knownServers = new WeakMap<InstanceApi, KnownServer>();

async function askVersion(
  instance: InstanceApi,
): Promise<ServerVersion | null> {
  try {
    return await instance.version();
  } catch (error) {
    // LEGACY(server-without-version): a server before 1.0 does not have it.
    if (error instanceof ApiRequestError && error.status === 404) return null;
    throw error;
  }
}

/**
 * What the server runs; null before 1.0. It changes only when the server
 * restarts, so the last answer holds until the server gives another one, also
 * while it is asked `again` or away.
 */
export async function serverVersion(
  instance: InstanceApi,
  again = false,
): Promise<ServerVersion | null> {
  const known: KnownServer = knownServers.get(instance) ?? {};
  knownServers.set(instance, known);
  if (!again && known.version !== undefined) return known.version;
  if (!again && known.asking) return known.asking;
  const asking = askVersion(instance);
  known.asking = asking;
  try {
    const version = await asking;
    if (known.asking === asking || known.version === undefined)
      known.version = version;
    return version;
  } finally {
    if (known.asking === asking) delete known.asking;
  }
}

/** Whether the server counts a message that arrives twice once. */
export async function knowsMessageIds(instance: InstanceApi): Promise<boolean> {
  // LEGACY(server-without-version): it does not read a message's own id.
  return (await serverVersion(instance)) !== null;
}

/** Whether the server gives a client its running shell back. */
export async function keepsTerminals(instance: InstanceApi): Promise<boolean> {
  // LEGACY(server-without-version): it ends a shell with its connection.
  return (await serverVersion(instance)) !== null;
}

const majorOf = (version: string) => Number(version.split(".")[0]);

/**
 * Every app works with every server of its major version. Local checkouts, of
 * either side, are never too old.
 */
export function versionProblem(
  server: ServerVersion | null,
  app = appRelease(),
): VersionProblem | null {
  // LEGACY(server-without-version): the app works with it as before.
  if (server === null) return null;
  if (app === DEVELOPMENT_VERSION || server.version === DEVELOPMENT_VERSION)
    return null;
  const needed = majorOf(app);
  if (server.major > needed)
    return {
      title: "Please update the app",
      message: `This server runs OpenCuria ${server.version}. Version ${app} of the app does not work with it any more.`,
    };
  if (server.major < needed)
    return {
      title: "This server is too old",
      message: `It runs OpenCuria ${server.version}, and this app needs at least ${String(needed)}.0. Ask whoever runs the server to update it.`,
    };
  return null;
}

/**
 * Checks the server's version at sign-in and whenever the server comes back.
 * Without an answer nothing changes; being offline has its own display.
 */
export function useVersionCheck(
  client: OpenCuriaClient | null,
  offline: boolean,
) {
  const [found, setFound] = useState<{
    client: OpenCuriaClient;
    problem: VersionProblem | null;
  } | null>(null);
  const check = useCallback(async (): Promise<void> => {
    if (!client) return;
    try {
      const problem = versionProblem(
        await serverVersion(client.instance, true),
      );
      setFound({ client, problem });
    } catch {
      // Away; its return asks again.
    }
  }, [client]);
  useEffect(() => {
    if (!client || offline) return;
    let active = true;
    const run = () => {
      if (active) void check();
    };
    run();
    const stop = client.realtime.onReconnect(run);
    return () => {
      active = false;
      stop();
    };
  }, [client, offline, check]);
  return {
    versionProblem: found?.client === client ? found.problem : null,
    checkVersion: check,
  };
}
