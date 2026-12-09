import { describe, expect, it } from "vitest";
import { ApiRequestError } from "../src/api";
import { apiSession, fetchStub, jsonResponse } from "./testUtils";

/** The error a request fails with when the server answers `response`. */
async function failureOf(response: Response): Promise<unknown> {
  const { api } = apiSession(fetchStub(() => Promise.resolve(response)));
  return api.get("/skills/").then(
    () => {
      throw new Error("The request succeeded");
    },
    (error: unknown) => error,
  );
}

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
    [{ detail: [{ loc: ["body"], msg: "" }] }, "Unknown error"],
    [{ detail: [{ loc: ["query", "limit"], msg: 5 }] }, "Unknown error"],
    [{ detail: ["not a record"] }, "Unknown error"],
    [{ detail: [] }, "Unknown error"],
    [{}, "Unknown error"],
    [["not", "a", "record"], "Unknown error"],
  ])("explains %j as %j", async (body, message) => {
    await expect(failureOf(jsonResponse(body, 400))).resolves.toMatchObject({
      status: 400,
      message,
    });
  });

  it("explains an answer without JSON as an unknown error", async () => {
    await expect(
      failureOf(new Response("<html>Bad gateway</html>", { status: 502 })),
    ).resolves.toMatchObject({
      status: 502,
      message: "Unknown error",
      code: "error",
      data: undefined,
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
