import { describe, expect, it } from "vitest";
import { harnessMessageIn } from "../src/harness";

describe("harnessMessageIn", () => {
  it("sends only the run options a turn sets", () => {
    expect(harnessMessageIn("Hi", {})).toStrictEqual({ prompt: "Hi" });
    expect(
      harnessMessageIn("Hi", {
        mode: "plan",
        model: undefined,
        reasoningEffort: "high",
        skillIds: ["skill-1"],
      }),
    ).toStrictEqual({
      prompt: "Hi",
      mode: "plan",
      reasoning_effort: "high",
      skill_ids: ["skill-1"],
    });
  });

  it("names the message so that it may be sent repeatedly", () => {
    expect(harnessMessageIn("Hi", {}, "m-1")).toStrictEqual({
      prompt: "Hi",
      client_message_id: "m-1",
    });
  });

  it("keeps explicit empty values", () => {
    expect(
      harnessMessageIn("Hi", { model: "", reasoningEffort: "", skillIds: [] }),
    ).toStrictEqual({
      prompt: "Hi",
      model: "",
      reasoning_effort: "",
      skill_ids: [],
    });
  });
});
