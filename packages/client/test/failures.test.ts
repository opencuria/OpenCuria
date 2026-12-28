import { ApiRequestError } from "../src/api";
import { ConnectionError } from "../src/connection";
import { describe, expect, it } from "vitest";
import { deliveryError, errorMessage, loadFailure } from "../src/failures";

const cut = new ConnectionError();
const restarting = new ApiRequestError(502, "Bad Gateway");
const refused = new ApiRequestError(503, "The runner is offline", "runner");
const SILENT =
  "The server did not answer. Check your connection and try again.";

describe("errorMessage", () => {
  it("shows the message of a thrown Error", () => {
    expect(errorMessage(new Error("Runner offline"), "Please try again.")).toBe(
      "Runner offline",
    );
  });

  it("falls back for an Error without a message and for anything else thrown", () => {
    expect(errorMessage(new Error(""), "Please try again.")).toBe(
      "Please try again.",
    );
    expect(errorMessage("Runner offline", "Please try again.")).toBe(
      "Please try again.",
    );
    expect(errorMessage({ message: "Runner offline" }, "Fallback")).toBe(
      "Fallback",
    );
    expect(errorMessage(undefined, "Fallback")).toBe("Fallback");
    expect(errorMessage(undefined)).toBe(
      "Something went wrong. Please try again.",
    );
  });

  it("says so in plain words when the server gave no answer", () => {
    expect(errorMessage(cut, "Fallback")).toBe(SILENT);
    expect(errorMessage(restarting, "Fallback")).toBe(SILENT);
    expect(errorMessage(refused, "Fallback")).toBe("The runner is offline");
  });
});

describe("loadFailure", () => {
  it("keeps what is shown without a word while the server is away", () => {
    expect(loadFailure(cut, "Fallback", true)).toBeNull();
    expect(loadFailure(restarting, "Fallback", true)).toBeNull();
    expect(loadFailure(cut, "Fallback", false)).toBe(SILENT);
    expect(loadFailure(new Error("No access"), "Fallback", true)).toBe(
      "No access",
    );
  });
});

describe("deliveryError", () => {
  it("offers the text again after silence and names a refusal", () => {
    const kept = "The server did not answer. Your text is kept; try again.";
    expect(deliveryError(cut)).toBe(kept);
    expect(deliveryError(new ApiRequestError(0, "Slow", "timeout"))).toBe(kept);
    expect(deliveryError(new Error("Model is gone"))).toBe("Model is gone");
  });
});
