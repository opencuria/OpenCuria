import { describe, expect, it } from "vitest";
import { errorMessage } from "./errors";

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
  });
});
