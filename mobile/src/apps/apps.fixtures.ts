/** Published apps, installed copies and account scopes for the apps tests. */
import type { PublishedApp } from "@opencuria/client/types/apps";
import { appScope } from "../state/session/accountScope";
import type { InstalledApp } from "./appInstaller";

export const SCOPE = appScope("https://curia.test", "org", 7);
export const OTHER_SCOPE = appScope("https://other.example/api/v1", "org", 3);

export function published(id: string, name: string, number = 1): PublishedApp {
  return {
    id,
    name,
    slug: name.toLowerCase(),
    workspace_id: "ws",
    workspace_name: "dev",
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
    latest_version: {
      id: `${id}-v${String(number)}`,
      number,
      version_name: `1.${String(number)}.0`,
      sdk_version: "57.0.0",
      notes: "",
      created_at: "2026-11-01T00:00:00Z",
      icon_sha256: null,
      platforms: { android: 2_000_000, ios: 2_000_000 },
    },
  };
}

export function installed(
  appId: string,
  name: string,
  number = 1,
): InstalledApp {
  return {
    appId,
    scope: SCOPE,
    name,
    slug: name.toLowerCase(),
    versionId: `${appId}-v${String(number)}`,
    versionNumber: number,
    versionName: `1.${String(number)}.0`,
    sdkVersion: "57.0.0",
    publishedAt: "2026-10-01T00:00:00Z",
    installedAt: "2026-10-02T00:00:00Z",
    updatedAt: "2026-10-02T00:00:00Z",
    hasIcon: false,
  };
}

/** The app runtime's launches and data removals, recorded. */
export const appRuntimeCalls = {
  open: jest.fn<Promise<void>, [unknown]>(() => Promise.resolve()),
  clear: jest.fn<Promise<void>, [string]>(() => Promise.resolve()),
};

/** `./appRuntime` for jest.mock: apps run, launches go to `appRuntimeCalls`. */
export function appRuntimeStandIn() {
  return {
    isAppRuntimeAvailable: () => true,
    openInstalledApp: (request: unknown) => appRuntimeCalls.open(request),
    clearAppRuntimeData: (appId: string) => appRuntimeCalls.clear(appId),
  };
}
