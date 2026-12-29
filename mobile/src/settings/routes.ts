import type React from "react";

/**
 * Settings routes. A route is "<page>" or "<page>:<argument>", e.g.
 * "plugin:<id>" or "provider-account:openrouter:<id>"; arguments may contain
 * further colons.
 */
export function route(page: string, ...args: string[]): string {
  return [page, ...args].join(":");
}

/** Splits a route into its page and its argument (everything after the first colon). */
export function parseRoute(value: string): { page: string; argument: string } {
  const index = value.indexOf(":");
  return index < 0
    ? { page: value, argument: "" }
    : { page: value.slice(0, index), argument: value.slice(index + 1) };
}

/**
 * Pages with settings only organization admins may change. Members never see
 * links to them, and opening one anyway shows "Page unavailable".
 */
const ADMIN_PAGES: ReadonlySet<string> = new Set([
  "policy",
  "agents",
  "image-definitions",
  "image-definition",
  "image-definition-editor",
  "image-definition-rebuild",
  "build-log",
  "runners",
  "runner",
  "runner-new",
  "runner-token",
  "runner-limits",
  "runner-operation",
  "credential-services",
  "credential-service-new",
]);

/** Pages about the whole installation, for instance admins only. */
const INSTANCE_PAGES: ReadonlySet<string> = new Set(["instance"]);

/** Whether the user may open `page`; the server enforces it again. */
export function mayOpenPage(
  page: string,
  user: { isAdmin: boolean; isInstanceAdmin: boolean },
): boolean {
  if (INSTANCE_PAGES.has(page)) return user.isInstanceAdmin;
  return user.isAdmin || !ADMIN_PAGES.has(page);
}

/** A page of a route group drawn from its argument; `undefined` if it does not fit. */
type RoutePage = (argument: string) => React.ReactNode;

/** A page that needs an argument, e.g. "plugin:<id>". */
export function withArgument(
  render: (argument: string) => React.ReactNode,
): RoutePage {
  return (argument) => (argument ? render(argument) : undefined);
}

/** A page whose argument is "<first>:<rest>", both required. */
export function withPair(
  render: (first: string, rest: string) => React.ReactNode,
): RoutePage {
  return (argument) => {
    const index = argument.indexOf(":");
    const first = index < 0 ? argument : argument.slice(0, index);
    const rest = index < 0 ? "" : argument.slice(index + 1);
    return first && rest ? render(first, rest) : undefined;
  };
}

/** Draws `page` from a group's table; `undefined` for pages it does not own. */
export function renderFrom(
  pages: Readonly<Record<string, RoutePage>>,
  page: string,
  argument: string,
): React.ReactNode {
  return Object.hasOwn(pages, page) ? pages[page]?.(argument) : undefined;
}
