import { describe, expect, it, vi } from "vitest";
import { createMembersApi } from "../src/members";
import {
  clientOptions,
  jsonResponse,
  requestJson,
  requestUrl,
} from "./testUtils";

describe("members API", () => {
  it("manages members and invitations with encoded ids", async () => {
    const fetch = vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      Promise.resolve(
        init?.method === "DELETE"
          ? new Response(null, { status: 204 })
          : jsonResponse({ url: `${requestUrl(input)}#link` }),
      ),
    );
    const { api } = clientOptions().create(fetch);
    const members = createMembersApi(() => api);

    await members.list("org a");
    await members.changeRole("org-a", 7, "admin");
    await expect(members.remove("org-a", 7)).resolves.toBeUndefined();
    await expect(members.passwordResetLink("org-a", 7)).resolves.toEqual({
      url: "https://api.example/api/v1/organizations/org-a/members/7/password-reset-link/#link",
    });
    await members.invitations("org-a");
    await members.invite("org-a", { email: "pat@example.com", role: "member" });
    await members.resendInvitation("org-a", "i/1");
    await expect(
      members.revokeInvitation("org-a", "i/1"),
    ).resolves.toBeUndefined();

    const base = "/organizations/org-a/";
    expect(
      fetch.mock.calls.map(([input, init]) => [
        requestUrl(input).replace("https://api.example/api/v1", ""),
        init?.method ?? "GET",
        requestJson(init),
      ]),
    ).toEqual([
      ["/organizations/org%20a/members/", "GET", undefined],
      [`${base}members/7/`, "PATCH", { role: "admin" }],
      [`${base}members/7/`, "DELETE", undefined],
      [`${base}members/7/password-reset-link/`, "POST", undefined],
      [`${base}invitations/`, "GET", undefined],
      [
        `${base}invitations/`,
        "POST",
        { email: "pat@example.com", role: "member" },
      ],
      [`${base}invitations/i%2F1/resend/`, "POST", undefined],
      [`${base}invitations/i%2F1/`, "DELETE", undefined],
    ]);
  });
});
