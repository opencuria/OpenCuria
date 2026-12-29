import { describe, expect, it } from "vitest";
import { messageSkills, steerSkills } from "../src/messageSkills";

const review = { id: "3f2b8c1e-review", name: "Review" };
const deploy = { id: "9a7d4e5f-deploy", name: "Deploy" };

describe("messageSkills", () => {
  it("names the skills of a prompt in the order they were chosen", () => {
    expect(
      messageSkills({ role: "user", skill_ids: [deploy.id, review.id] }, [
        review,
        deploy,
      ]),
    ).toEqual([deploy, review]);
  });

  it("shows a short id for a skill that is no longer available", () => {
    expect(
      messageSkills({ role: "user", skill_ids: [review.id] }, [deploy]),
    ).toEqual([{ id: review.id, name: "3f2b8c1e" }]);
  });

  it("has none for answers and prompts without skills", () => {
    expect(
      messageSkills({ role: "assistant", skill_ids: [review.id] }, [review]),
    ).toEqual([]);
    expect(messageSkills({ role: "user" }, [review])).toEqual([]);
  });
});

describe("steerSkills", () => {
  it("names the skills of a steer, live and from a timeline", () => {
    const sent = { skill_ids: [deploy.id, "gone-skill-id"] };
    const named = [deploy, { id: "gone-skill-id", name: "gone-ski" }];
    expect(steerSkills({ meta: sent }, [review, deploy])).toEqual(named);
    expect(steerSkills({ meta: {}, display: sent }, [review, deploy])).toEqual(
      named,
    );
  });

  it("has none without skills or with a value it does not know", () => {
    expect(steerSkills({ meta: { steer_id: "s1" } }, [review])).toEqual([]);
    expect(steerSkills({ meta: { skill_ids: "x" } }, [review])).toEqual([]);
    expect(steerSkills({ meta: { skill_ids: [1] } }, [review])).toEqual([]);
  });
});
