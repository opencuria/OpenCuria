import { describe, expect, it } from "vitest";
import { appScope, scopeServerLabel } from "./accountScope";

describe("appScope", () => {
  it("joins server, organization and user", () => {
    expect(appScope("https://curia.example/api/v1", "org-1", 7)).toBe(
      "https://curia.example/api/v1|org-1|7",
    );
    expect(appScope("https://curia.example/api/v1", "org-1", "u-7")).toBe(
      "https://curia.example/api/v1|org-1|u-7",
    );
  });

  it("keeps an account without organization or user apart from one with them", () => {
    const anonymous = appScope("https://curia.example/api/v1", null, undefined);
    expect(anonymous).toBe("https://curia.example/api/v1||");
    expect(anonymous).not.toBe(
      appScope("https://curia.example/api/v1", "org-1", 7),
    );
  });
});

describe("scopeServerLabel", () => {
  it("names the server as people know it, without scheme and API path", () => {
    expect(
      scopeServerLabel(appScope("https://curia.example/api/v1", "o", 1)),
    ).toBe("curia.example");
    expect(
      scopeServerLabel(appScope("http://nas:8000/api/v1", null, null)),
    ).toBe("http://nas:8000");
  });

  it("says another server when the scope has no server", () => {
    expect(scopeServerLabel(appScope("", "org-1", 7))).toBe("another server");
    expect(scopeServerLabel("")).toBe("another server");
  });
});
