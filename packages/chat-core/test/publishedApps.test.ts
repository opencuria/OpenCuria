import { describe, expect, it } from "vitest";

import type { HarnessPart } from "@opencuria/chat-core/harness";
import { messagePublishedApps } from "@opencuria/chat-core/publishedApps";

const TODO_APP = {
  app_id: "app-1",
  version_id: "v-2",
  name: "Todo",
  version: 2,
  version_name: "1.1.0",
};

/** A finished text part. */
function textPart(id: string): HarnessPart {
  return {
    id,
    session_id: "s1",
    type: "text",
    state: "completed",
    title: "",
    output: id,
  };
}

/** A finished `app_publish` tool part showing `app` (merged over the Todo app). */
function publishPart(
  id: string,
  app: Record<string, string | number> | string,
  extra: Partial<HarnessPart> = {},
): HarnessPart {
  return {
    id,
    session_id: "s1",
    type: "tool",
    tool: "mcp_opencuria_mcp_app_publish",
    state: "completed",
    title: "",
    output: "",
    display: {
      tool: "mcp_opencuria_mcp_app_publish",
      app: typeof app === "string" ? app : { ...TODO_APP, ...app },
    },
    ...extra,
  };
}

describe("messagePublishedApps", () => {
  it("lists every app of a message once, newest version, in first-sent order", () => {
    const apps = messagePublishedApps([
      publishPart("todo-2", { version_id: "v-3", version: 3 }, { position: 5 }),
      textPart("between"),
      publishPart("todo-1", {}, { position: 1 }),
      publishPart(
        "notes",
        {
          app_id: "app-2",
          version_id: "n-1",
          name: "Notes",
          version: 1,
          version_name: "",
        },
        { position: 3 },
      ),
      publishPart(
        "failed",
        { app_id: "app-3" },
        { position: 4, state: "error" },
      ),
    ]);
    expect(apps).toEqual([
      {
        appId: "app-1",
        versionId: "v-3",
        name: "Todo",
        version: 3,
        versionName: "1.1.0",
      },
      {
        appId: "app-2",
        versionId: "n-1",
        name: "Notes",
        version: 1,
        versionName: "",
      },
    ]);
  });

  it("reads only finished publish parts that name both ids", () => {
    expect(
      messagePublishedApps([
        textPart("no apps"),
        publishPart("running", {}, { state: "running" }),
        publishPart("no-version", { version_id: "" }),
        publishPart("no-app", { app_id: 7 }),
        publishPart("string", "app-1"),
        {
          ...textPart("no-display"),
          type: "tool",
          tool: "mcp_opencuria_mcp_app_publish",
        },
      ]),
    ).toEqual([]);
  });

  it("falls back to a generic name and an unknown version number", () => {
    expect(
      messagePublishedApps([
        publishPart("p", { name: "", version: "3", version_name: 1 }),
      ]),
    ).toEqual([
      {
        appId: "app-1",
        versionId: "v-2",
        name: "App",
        version: null,
        versionName: "",
      },
    ]);
  });
});
