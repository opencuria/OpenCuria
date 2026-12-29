import { describe, expect, it, vi } from "vitest";
import { connect, ConnectionError, type FetchLike } from "../src/connection";

/** What the runtimes throw when the connection is cut. */
const CUT = {
  browser: new TypeError("Failed to fetch"),
  expo: new Error("fetch failed: The network connection was lost."),
};

describe("connect", () => {
  it("returns the answer, whatever its status", async () => {
    const answer = new Response("", { status: 502 });
    const fetch = vi.fn<FetchLike>(() => Promise.resolve(answer));
    await expect(connect(fetch, "/x", { method: "PUT" })).resolves.toBe(answer);
    expect(fetch).toHaveBeenCalledWith("/x", { method: "PUT" });
  });

  it.each(Object.entries(CUT))(
    "names a cut connection the same way in the runtime %s",
    async (_, cause) => {
      const failed = connect(() => Promise.reject(cause), "/x", {});
      await expect(failed).rejects.toBeInstanceOf(ConnectionError);
      await expect(failed).rejects.toMatchObject({
        name: "ConnectionError",
        code: "network",
        cause,
      });
    },
  );

  it("keeps the caller's abort apart, which Expo reports like a cut connection", async () => {
    const stop = new AbortController();
    const reason = new Error("left the page");
    const left = connect(
      () => {
        stop.abort(reason);
        return Promise.reject(CUT.expo);
      },
      "/x",
      { signal: stop.signal },
    );
    await expect(left).rejects.toBe(reason);
  });
});
