import { describe, expect, it, vi } from "vitest";
import {
  availabilityMessage,
  createPushProxy,
  pushAvailability,
  PushHandles,
  type ProxyRegistration,
  type PushProxy,
} from "./pushProxy";

const input: ProxyRegistration = {
  platform: "ios",
  app_id: "com.opencuria.mobile",
  environment: "production",
  kind: "alert",
  token: "ab".repeat(32),
  server_key: "server-key",
};

function respond(status: number, body: unknown) {
  return vi.fn(() =>
    Promise.resolve(new Response(JSON.stringify(body), { status })),
  );
}

describe("push proxy registration", () => {
  it("posts the native token only to the built-in proxy and returns its handle", async () => {
    const fetch = respond(201, { handle: "sealed_handle-1" });
    const proxy = createPushProxy("https://Push.Example.test/", fetch);
    await expect(proxy.register(input)).resolves.toBe("sealed_handle-1");
    expect(fetch).toHaveBeenCalledWith(
      "https://push.example.test/v1/registrations",
      expect.objectContaining({ method: "POST", body: JSON.stringify(input) }),
    );
  });

  it.each([
    [
      respond(422, { error: "unsupported_app" }),
      /does not support this app build/,
    ],
    [respond(429, { error: "rate_limited" }), /busy/],
    [respond(201, { handle: "not a handle" }), /could not register/],
    [respond(500, {}), /could not register/],
    [
      vi.fn(() => Promise.reject(new TypeError("Network request failed"))),
      /Could not reach the push service at push\.example\.test/,
    ],
  ])(
    "explains failures without exposing the token (%#)",
    async (fetch, message) => {
      const proxy = createPushProxy("https://push.example.test", fetch);
      const error = await proxy.register(input).then(
        () => null,
        (cause: unknown) => cause,
      );
      expect(error).toBeInstanceOf(Error);
      const text = error instanceof Error ? error.message : "";
      expect(text).toMatch(message);
      expect(text).not.toContain(input.token);
    },
  );

  it("refuses to register without a valid built-in proxy URL", async () => {
    const fetch = respond(201, { handle: "h" });
    await expect(createPushProxy("", fetch).register(input)).rejects.toThrow(
      /no valid push service URL/,
    );
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("push proxy handles", () => {
  it("asks the proxy once per destination, forgetting the oldest", async () => {
    const register = vi.fn((value: ProxyRegistration) =>
      Promise.resolve(`${value.kind}-${value.environment}`),
    );
    const proxy = { url: "https://push.example.test", register };
    const handles = new PushHandles(proxy, 2);
    await expect(handles.get(input)).resolves.toBe("alert-production");
    await handles.get(input);
    expect(register).toHaveBeenCalledOnce();
    await expect(handles.get({ ...input, kind: "activity" })).resolves.toBe(
      "activity-production",
    );
    await handles.get({ ...input, environment: "sandbox" });
    expect(register).toHaveBeenCalledTimes(3);
    await handles.get(input);
    expect(register).toHaveBeenCalledTimes(4);
    handles.clear();
    await handles.get(input);
    expect(register).toHaveBeenCalledTimes(5);
  });

  it("caches nothing the proxy refused", async () => {
    const register = vi
      .fn<PushProxy["register"]>()
      .mockRejectedValueOnce(new Error("busy"))
      .mockResolvedValueOnce("sealed");
    const proxy = { url: "https://push.example.test", register };
    const handles = new PushHandles(proxy);
    await expect(handles.get(input)).rejects.toThrow("busy");
    await expect(handles.get(input)).resolves.toBe("sealed");
  });
});

describe("push proxy availability", () => {
  it("compares proxy origins, not spelling", () => {
    expect(
      pushAvailability(
        { proxy_url: "https://PUSH.opencuria.dev/v1", server_key: "k" },
        "https://push.opencuria.dev",
      ),
    ).toBe("available");
    // A URL that is not http(s) has no origin and matches nothing.
    expect(
      pushAvailability(
        { proxy_url: "ftp://push.opencuria.dev", server_key: "k" },
        "ftp://push.opencuria.dev",
      ),
    ).toBe("mismatch");
    expect(
      pushAvailability(
        { proxy_url: "https://push.opencuria.dev", server_key: "k" },
        "https://Push.OpenCuria.dev/",
      ),
    ).toBe("available");
    expect(
      pushAvailability(
        { proxy_url: "https://push.example.com", server_key: "k" },
        "https://push.opencuria.dev",
      ),
    ).toBe("mismatch");
    expect(
      pushAvailability(
        { proxy_url: null, server_key: null },
        "https://push.opencuria.dev",
      ),
    ).toBe("off");
  });

  it("names both proxies when they differ", () => {
    expect(
      availabilityMessage(
        "mismatch",
        { proxy_url: "https://push.example.com", server_key: "k" },
        "https://push.opencuria.dev",
      ),
    ).toBe(
      "This server sends notifications through push.example.com, but this app uses push.opencuria.dev.",
    );
    expect(
      availabilityMessage(
        "mismatch",
        { proxy_url: "not a url", server_key: "k" },
        "https://push.opencuria.dev",
      ),
    ).toBe(
      "This server sends notifications through an unknown push service, but this app uses push.opencuria.dev.",
    );
    expect(availabilityMessage("available", null, "")).toBeNull();
  });
});
