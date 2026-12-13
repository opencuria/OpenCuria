import { describe, expect, it, vi } from "vitest";
import {
  apiSession,
  fetchStub,
  isRefresh,
  jsonResponse,
  refreshCount,
} from "./testUtils";

/** A server whose refresh endpoint rejects every token and whose resources answer 401. */
function rejectingServer() {
  return fetchStub((input) =>
    Promise.resolve(
      jsonResponse(
        { detail: isRefresh(input) ? "invalid refresh" : "expired" },
        401,
      ),
    ),
  );
}

describe("API context", () => {
  it("announces organization, API base and sign-in changes, not token rotation", () => {
    const { api, session } = apiSession(fetchStub());
    const changed = vi.fn();
    const detach = api.onContextChange(changed);
    const first = api.getContext().generation;
    expect(changed).not.toHaveBeenCalled();

    session.organization = "org-b";
    api.getContext();
    session.apiBaseUrl = "https://other.example/api/v1";
    api.getContext();
    expect(changed).toHaveBeenCalledTimes(2);

    session.access = "rotated-access";
    session.refresh = "rotated-refresh";
    api.getContext();
    // An expired access token alone does not end the session.
    session.access = null;
    api.getContext();
    expect(changed).toHaveBeenCalledTimes(2);

    session.refresh = null;
    api.getContext();
    session.access = "signed-in-access";
    api.getContext();
    expect(changed).toHaveBeenCalledTimes(4);
    expect(api.getContext().generation).toBe(first + 4);

    detach();
    session.organization = "org-c";
    api.getContext();
    expect(changed).toHaveBeenCalledTimes(4);
  });

  it("starts a new context when told that the tokens changed", () => {
    const { api } = apiSession(fetchStub());
    const changed = vi.fn();
    api.onContextChange(changed);
    const before = api.getContext().generation;
    api.notifyTokensChanged();
    expect(changed).toHaveBeenCalledOnce();
    expect(api.getContext().generation).toBe(before + 1);
  });

  it("ends a session once per context, again after an organization switch", async () => {
    const fetch = rejectingServer();
    const { api, session, onAuthenticationExpired } = apiSession(fetch);
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    expect(onAuthenticationExpired).toHaveBeenCalledOnce();
    expect(refreshCount(fetch)).toBe(1);

    session.organization = "org-b";
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    expect(onAuthenticationExpired).toHaveBeenCalledTimes(2);
    expect(refreshCount(fetch)).toBe(2);
  });

  it("ends a session again after a new sign-in and an organization switch", async () => {
    const { api, session, onAuthenticationExpired } =
      apiSession(rejectingServer());
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    session.access = "second-access";
    session.refresh = "second-refresh";
    api.notifyTokensChanged();
    session.organization = "org-b";
    await expect(api.get("/skills/")).rejects.toMatchObject({ status: 401 });
    expect(onAuthenticationExpired).toHaveBeenCalledTimes(2);
  });
});
