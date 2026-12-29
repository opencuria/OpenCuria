import type { components } from "@opencuria/chat-core/generated/openapi";
import type { ApiClient } from "./api";

type Schemas = components["schemas"];
/** A process's web preview; opening its URL needs the login of its owner or a member it is shared with. */
export type Preview = Schemas["PreviewOut"];
/** A single-use URL that logs a browser into a preview. */
export type PreviewEntry = Schemas["PreviewEntryOut"];

/**
 * Web previews of persistent workspace processes. A preview lives on its own
 * origin; `entry` returns the URL that logs this browser in there (an iframe
 * or a new tab) and lands on `path`.
 */
export function createPreviewsApi(api: () => ApiClient) {
  return {
    /** The preview of a process (UUID or name), assigned on first use. */
    open: (
      workspaceId: string,
      process: string,
      signal?: AbortSignal,
    ): Promise<Preview> =>
      api().post("/previews/", {
        body: { workspace_id: workspaceId, process },
        signal,
      }),
    entry: (
      key: string,
      path = "/",
      signal?: AbortSignal,
    ): Promise<PreviewEntry> =>
      api().post("/previews/{key}/entry/", {
        path: { key },
        body: { path },
        signal,
      }),
  };
}
