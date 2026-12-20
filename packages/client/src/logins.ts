import type { components } from "@opencuria/chat-core/generated/openapi";
import type { ApiClient } from "./api";

type Schemas = components["schemas"];
/** A test account of the user's app (test data: its password is shown). */
export type TestLogin = Schemas["TestLoginOut"];
/** One repository's `.opencuria/test-logins.json` with its skipped entries. */
export type TestLoginFile = Schemas["TestLoginFileOut"];
/** Test-login files of a workspace, or those for one local origin. */
export type TestLogins = Schemas["TestLoginsOut"];
/** The test and website logins that fit the desktop browser's active tab. */
export type DesktopLogins = Schemas["DesktopLoginsOut"];
/** A website login the desktop menu fills; its secrets are never sent. */
export type DesktopWebsiteLogin = Schemas["DesktopWebsiteLoginOut"];
/** A login to fill into the active tab: one test or one website login. */
export type DesktopLoginFill = Schemas["DesktopLoginFillIn"];
/** What filling did (a status, never a value). */
export type DesktopLoginFillResult = Schemas["DesktopLoginFillOut"];

const WORKSPACE = "/workspaces/{workspace_id}/" as const;

function at(workspaceId: string) {
  return { workspace_id: workspaceId };
}

/**
 * Logins users fill by hand: the test logins of the workspace's apps (all,
 * or those of a preview page's port) and the desktop browser's login menu.
 */
export function createLoginsApi(api: () => ApiClient) {
  return {
    /** Every repository's test logins, with the entries that were skipped. */
    workspace: (
      workspaceId: string,
      signal?: AbortSignal,
    ): Promise<TestLogins> =>
      api().get(`${WORKSPACE}test-logins/`, { path: at(workspaceId), signal }),
    /** The test logins of the workspace port a preview page shows. */
    preview: (
      key: string,
      port: number,
      signal?: AbortSignal,
    ): Promise<TestLogins> =>
      api().get("/previews/{key}/test-logins/", {
        path: { key },
        query: { port },
        signal,
      }),
    /** The logins that fit the active tab of the shared workspace browser. */
    desktop: (
      workspaceId: string,
      signal?: AbortSignal,
    ): Promise<DesktopLogins> =>
      api().get(`${WORKSPACE}desktop/logins/`, {
        path: at(workspaceId),
        signal,
      }),
    /** Fill a login into the active tab; agents wait meanwhile. */
    fillDesktop: (
      workspaceId: string,
      fill: DesktopLoginFill,
      signal?: AbortSignal,
    ): Promise<DesktopLoginFillResult> =>
      api().post(`${WORKSPACE}desktop/logins/fill/`, {
        path: at(workspaceId),
        body: fill,
        signal,
      }),
  };
}
