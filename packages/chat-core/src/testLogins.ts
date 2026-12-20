/**
 * Login menus of the web and native clients: the test logins of the user's
 * app (`.opencuria/test-logins.json` in its repository; test data, shown and
 * copied) and, in the desktop browser, website logins (filled only, never
 * shown). The server picks what fits a page; clients list and fill.
 */

import type { components } from "./generated/openapi";

type Schemas = components["schemas"];
type TestLogin = Schemas["TestLoginOut"];
type TestLoginFile = Schemas["TestLoginFileOut"];
type DesktopFillStatus = Schemas["DesktopLoginFillOut"]["status"];

/** Where a repository keeps its test logins. */
export const TEST_LOGINS_FILE = ".opencuria/test-logins.json";

/** What the menus say about test logins and real accounts. */
export const TEST_LOGINS_NOTE =
  "Test logins fill only this workspace's local apps. Store real accounts as website logins.";

/** A test login and the file it comes from. */
export interface TestLoginEntry {
  login: TestLogin;
  path: string;
  /** Unique within a listing (files may repeat a name). */
  key: string;
}

/** Every login of the files, in file order. */
export function testLoginEntries(
  files: readonly TestLoginFile[],
): TestLoginEntry[] {
  return files.flatMap((file) =>
    file.logins.map((login) => ({
      login,
      path: file.path,
      key: `${file.path}#${login.name}`,
    })),
  );
}

/** The files' skipped entries, each naming its file. */
export function testLoginErrors(files: readonly TestLoginFile[]): string[] {
  return files.flatMap((file) =>
    file.errors.map((error) => `${file.path}: ${error}`),
  );
}

/** The web app's message that fills a test login into a preview page. */
export function previewFillMessage(login: TestLogin): {
  type: "opencuria:preview-fill-login";
  username: string;
  password: string;
} {
  return {
    type: "opencuria:preview-fill-login",
    username: login.username,
    password: login.password,
  };
}

/** The fields a preview page's bridge filled, or null for other messages. */
export function previewFilledFields(data: unknown): string[] | null {
  if (!data || typeof data !== "object") return null;
  const message = data as Readonly<Record<string, unknown>>;
  if (message["type"] !== "opencuria:preview-login-filled") return null;
  const filled = message["filled"];
  return Array.isArray(filled)
    ? filled.filter((kind): kind is string => typeof kind === "string")
    : [];
}

/** How a client reports a fill. */
export interface FillNotice {
  ok: boolean;
  title: string;
  detail: string;
}

const FILL_NOTICES: Record<DesktopFillStatus, Omit<FillNotice, "ok">> = {
  filled: { title: "Login filled", detail: "Check the page and sign in." },
  no_login_form: {
    title: "No login form",
    detail: "Open the page with the login form first.",
  },
  origin_not_allowed: {
    title: "Not filled",
    detail: "This login is not allowed on this page.",
  },
  origin_changed: {
    title: "The tab changed",
    detail: "Open the login menu again.",
  },
  login_not_found: {
    title: "Login not found",
    detail: "Open the login menu again.",
  },
  browser_unavailable: {
    title: "Browser not open",
    detail: "Open the login page in the desktop browser first.",
  },
  failed: {
    title: "Not filled",
    detail: "The browser did not answer; try again.",
  },
};

/** What a desktop fill did, in words. */
export function desktopFillNotice(status: DesktopFillStatus): FillNotice {
  return { ok: status === "filled", ...FILL_NOTICES[status] };
}

/** What a preview fill did, in words (the bridge reports the filled fields). */
export function previewFillNotice(filled: readonly string[]): FillNotice {
  return filled.length
    ? desktopFillNotice("filled")
    : desktopFillNotice("no_login_form");
}
