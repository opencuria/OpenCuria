import { describe, expect, it } from "vitest";
import {
  ADMIN_PAGES,
  parseRoute,
  renderFrom,
  route,
  withArgument,
  withPair,
} from "./routes";

describe("route and parseRoute", () => {
  it("round-trip a page with an argument that holds colons", () => {
    const value = route("provider-account", "openrouter", "acc-1");
    expect(value).toBe("provider-account:openrouter:acc-1");
    expect(parseRoute(value)).toEqual({
      page: "provider-account",
      argument: "openrouter:acc-1",
    });
  });

  it("parse a page without argument", () => {
    expect(route("plugins")).toBe("plugins");
    expect(parseRoute("plugins")).toEqual({ page: "plugins", argument: "" });
    expect(parseRoute("plugin:")).toEqual({ page: "plugin", argument: "" });
  });
});

describe("route pages", () => {
  const pages = {
    plugin: withArgument((id) => `plugin ${id}`),
    "provider-account": withPair((provider, id) => `${provider}/${id}`),
  };

  it("draw a page of the group from its argument", () => {
    expect(renderFrom(pages, "plugin", "p-1")).toBe("plugin p-1");
    expect(renderFrom(pages, "provider-account", "openrouter:a:b")).toBe(
      "openrouter/a:b",
    );
  });

  it("draw nothing when the argument does not fit", () => {
    expect(renderFrom(pages, "plugin", "")).toBeUndefined();
    expect(renderFrom(pages, "provider-account", "openrouter")).toBeUndefined();
    expect(
      renderFrom(pages, "provider-account", "openrouter:"),
    ).toBeUndefined();
    expect(renderFrom(pages, "provider-account", ":acc-1")).toBeUndefined();
  });

  it("leave pages of other groups and inherited names alone", () => {
    expect(renderFrom(pages, "runner", "r-1")).toBeUndefined();
    expect(renderFrom(pages, "toString", "x")).toBeUndefined();
    expect(renderFrom(pages, "constructor", "x")).toBeUndefined();
  });
});

describe("ADMIN_PAGES", () => {
  it("holds the organization settings and leaves personal pages to members", () => {
    for (const page of ["policy", "agents", "runners", "runner-token"])
      expect(ADMIN_PAGES.has(page)).toBe(true);
    for (const page of ["plugins", "api-keys", "credentials", "profile"])
      expect(ADMIN_PAGES.has(page)).toBe(false);
  });
});
