import { describe, expect, it } from "vitest";
import { ApiRequestError } from "../src/api";
import { apiSession, fetchStub, jsonResponse } from "./testUtils";

/** The error a request fails with when the server answers `response`. */
async function failureOf(response: Response): Promise<unknown> {
  const { api } = apiSession(fetchStub(() => Promise.resolve(response)));
  return api
    .delete("/runners/{runner_id}/", { path: { runner_id: "r-1" } })
    .then(
      () => {
        throw new Error("The request succeeded");
      },
      (error: unknown) => error,
    );
}

const UNEXPLAINED = "The server answered with error 400.";

describe("API errors", () => {
  it("is an error with a status, a generic code and the raw payload", () => {
    expect(new ApiRequestError(500, "Server error")).toMatchObject({
      name: "ApiRequestError",
      message: "Server error",
      status: 500,
      code: "error",
      data: undefined,
    });
  });

  it.each([
    [
      ["body", "payload", "pointers", 0, "t_ms"],
      "pointers.0.t_ms: Field required",
    ],
    [["query", "limit"], "limit: Field required"],
    [["body", "payload"], "Field required"],
    ["body", "Field required"],
  ])("names the field of a schema error at %j", async (loc, message) => {
    const detail = [{ loc, msg: "Field required", type: "missing" }];
    await expect(
      failureOf(jsonResponse({ detail }, 422)),
    ).resolves.toMatchObject({
      status: 422,
      message,
      code: "error",
      data: { detail },
    });
  });

  it.each([
    [{ detail: "Quota reached", message: "ignored" }, "Quota reached"],
    [{ detail: { reason: "x" }, message: "Busy" }, "Busy"],
    [{ detail: [{ loc: ["body"], msg: "" }] }, UNEXPLAINED],
    [{ detail: [{ loc: ["query", "limit"], msg: 5 }] }, UNEXPLAINED],
    [{ detail: ["not a record"] }, UNEXPLAINED],
    [{ detail: [] }, UNEXPLAINED],
    [{}, UNEXPLAINED],
    [["not", "a", "record"], UNEXPLAINED],
  ])("explains %j as %j", async (body, message) => {
    await expect(failureOf(jsonResponse(body, 400))).resolves.toMatchObject({
      status: 400,
      message,
    });
  });

  it("names the status of an answer without JSON", async () => {
    await expect(
      failureOf(new Response("<html>Bad gateway</html>", { status: 502 })),
    ).resolves.toMatchObject({
      status: 502,
      message: "The server answered with error 502.",
      code: "error",
      data: undefined,
    });
  });

  it("does not take an answer that broke off for a success", async () => {
    await expect(
      failureOf(new Response('{"id":"session-', { status: 200 })),
    ).resolves.toMatchObject({
      status: 502,
      message: "The server's answer broke off. Try again.",
      code: "error",
    });
  });

  it.each([
    [{ code: "quota_exceeded" }, "quota_exceeded"],
    [{ code: "" }, "error"],
    [{ code: 429 }, "error"],
    [{}, "error"],
  ])("keeps the code of %j only when it is text", async (body, code) => {
    await expect(failureOf(jsonResponse(body, 429))).resolves.toMatchObject({
      code,
    });
  });
});
