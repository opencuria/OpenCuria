import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  CLIENT_EVENT_NAMES,
  SERVER_EVENT_NAMES,
} from "@opencuria/chat-core/generated/realtimeFrontend";

/**
 * The web and mobile clients use exactly the /frontend events of the realtime
 * contract (`contracts/realtime/frontend.schema.json`): every server event is
 * consumed and every client command is sent somewhere, and no client listens
 * to or sends an event the contract does not declare.
 */
const REPO = new URL("../../../", import.meta.url);
const CLIENT_SOURCES = ["webapp/src/", "mobile/src/", "packages/client/src/"];
/** Socket.IO's own connection events, not part of the contract. */
const TRANSPORT_EVENTS = new Set(["connect", "connect_error", "disconnect"]);
/** Server events no client consumes yet, with the reason. */
const IGNORED_SERVER_EVENTS = new Map([
  [
    "terminal:error",
    "rejected terminal commands; clients follow terminal:closed instead",
  ],
]);

/** An event-name string literal: `"workspace:status_changed"`, `"harness.todo_updated"`. */
const EVENT_LITERAL = /["']([a-z_]+[:.][a-z_]+)["']/g;
/** A listener registered by name: `on("x", ...)`, `onEvent('x', ...)`. */
const LISTENER = /\bon(?:Event)?\(\s*["']([^"']+)["']/g;

function productionSources(): string[] {
  return CLIENT_SOURCES.flatMap((root) => {
    const dir = new URL(root, REPO);
    return readdirSync(dir, { recursive: true, encoding: "utf8" })
      .filter(
        (path) =>
          /\.(ts|tsx|vue)$/.test(path) &&
          !/\.(test|fixtures)\.tsx?$/.test(path) &&
          !path
            .split(/[\\/]/)
            .some((part) => ["node_modules", "test-mocks"].includes(part)),
      )
      .map((path) => readFileSync(new URL(path, dir), "utf8"));
  });
}

function matches(sources: string[], pattern: RegExp): Set<string> {
  return new Set(
    sources.flatMap((source) =>
      [...source.matchAll(pattern)].map((match) => match[1] ?? ""),
    ),
  );
}

describe("realtime catalogue", () => {
  const sources = productionSources();
  const literals = matches(sources, EVENT_LITERAL);

  it("listens only to declared server events", () => {
    const declared = new Set<string>(SERVER_EVENT_NAMES);
    const undeclared = [...matches(sources, LISTENER)].filter(
      (event) => !declared.has(event) && !TRANSPORT_EVENTS.has(event),
    );
    expect(undeclared).toEqual([]);
  });

  it("consumes every server event", () => {
    const unused = SERVER_EVENT_NAMES.filter(
      (event) => !literals.has(event) && !IGNORED_SERVER_EVENTS.has(event),
    );
    expect(unused).toEqual([]);
    const consumed = [...IGNORED_SERVER_EVENTS.keys()].filter((event) =>
      literals.has(event),
    );
    expect(consumed, "stale ignore entries").toEqual([]);
  });

  it("sends exactly the declared client commands", () => {
    const declared = new Set<string>(CLIENT_EVENT_NAMES);
    const sent = [...literals].filter((event) => event.startsWith("frontend:"));
    expect(sent.filter((event) => !declared.has(event))).toEqual([]);
    expect(CLIENT_EVENT_NAMES.filter((event) => !sent.includes(event))).toEqual(
      [],
    );
  });
});
