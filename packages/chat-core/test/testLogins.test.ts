import { describe, expect, it } from "vitest";
import {
  desktopFillNotice,
  previewFillMessage,
  previewFilledFields,
  previewFillNotice,
  testLoginEntries,
  testLoginErrors,
} from "../src/testLogins";

const admin = {
  name: "Admin",
  origin: "http://localhost:5173",
  username: "admin@example.com",
  password: "admin",
  note: "Role admin",
};
const files = [
  {
    path: "/workspace/app/.opencuria/test-logins.json",
    logins: [admin],
    errors: [],
  },
  {
    path: "/workspace/api/.opencuria/test-logins.json",
    logins: [{ ...admin, origin: "http://localhost:8000" }],
    errors: [
      "Login 2: origin must be a local origin like http://localhost:5173",
    ],
  },
];

describe("test logins", () => {
  it("lists every login with its file and a unique key", () => {
    expect(
      testLoginEntries(files).map(({ login, path, key }) => [
        login.origin,
        path,
        key,
      ]),
    ).toEqual([
      [
        "http://localhost:5173",
        "/workspace/app/.opencuria/test-logins.json",
        "/workspace/app/.opencuria/test-logins.json#Admin",
      ],
      [
        "http://localhost:8000",
        "/workspace/api/.opencuria/test-logins.json",
        "/workspace/api/.opencuria/test-logins.json#Admin",
      ],
    ]);
  });

  it("names the file of each skipped entry", () => {
    expect(testLoginErrors(files)).toEqual([
      "/workspace/api/.opencuria/test-logins.json: Login 2: origin must be a local origin like http://localhost:5173",
    ]);
  });

  it("fills a preview through its bridge and reads the bridge's answer", () => {
    expect(previewFillMessage(admin)).toEqual({
      type: "opencuria:preview-fill-login",
      username: "admin@example.com",
      password: "admin",
    });
    expect(
      previewFilledFields({
        type: "opencuria:preview-login-filled",
        filled: ["username", 3, "password"],
      }),
    ).toEqual(["username", "password"]);
    expect(
      previewFilledFields({
        type: "opencuria:preview-login-filled",
        filled: "x",
      }),
    ).toEqual([]);
    expect(previewFilledFields({ type: "opencuria:preview-page" })).toBeNull();
    expect(previewFilledFields(null)).toBeNull();
  });

  it.each([
    ["filled", true, "Login filled"],
    ["no_login_form", false, "No login form"],
    ["origin_not_allowed", false, "Not filled"],
    ["origin_changed", false, "The tab changed"],
    ["login_not_found", false, "Login not found"],
    ["browser_unavailable", false, "Browser not open"],
    ["failed", false, "Not filled"],
  ] as const)("reports the desktop fill status %s", (status, ok, title) => {
    expect(desktopFillNotice(status)).toMatchObject({ ok, title });
  });

  it("reports whether a preview page had login fields", () => {
    expect(previewFillNotice(["username"]).ok).toBe(true);
    expect(previewFillNotice([]).title).toBe("No login form");
  });
});
