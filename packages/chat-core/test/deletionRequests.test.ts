import { describe, expect, it } from "vitest";
import {
  REQUESTABLE_DELETION_PHASES,
  activeDeletionRequest,
  deletionPhaseLabel,
  isDeletionTargetKind,
} from "../src/deletionRequests";

const target = { target_type: "assignment", target_id: "build-1" };
const request = (phase: string, target_id = "build-1") => ({
  id: `${target_id}-${phase}`,
  target_type: "assignment",
  target_id,
  phase,
});

describe("deletion requests", () => {
  it("finds the target's request that is still underway", () => {
    expect(
      activeDeletionRequest(
        [
          request("completed"),
          request("cancelled"),
          request("waiting_dependency", "build-2"),
          request("failed"),
        ],
        target,
      )?.id,
    ).toBe("build-1-failed");
    expect(activeDeletionRequest([request("completed")], target)).toBeNull();
  });

  it("lets a failed or reconfirmation request be asked again, not a running one", () => {
    expect(REQUESTABLE_DELETION_PHASES.has("failed")).toBe(true);
    expect(REQUESTABLE_DELETION_PHASES.has("reconfirmation_required")).toBe(
      true,
    );
    expect(REQUESTABLE_DELETION_PHASES.has("executing")).toBe(false);
  });

  it("labels known phases and reads unknown ones as words", () => {
    expect(deletionPhaseLabel("waiting_dependency")).toBe(
      "Waiting until unused",
    );
    expect(deletionPhaseLabel("new_phase")).toBe("New phase");
  });

  it("accepts only deletion target kinds from routes", () => {
    expect(isDeletionTargetKind("captured_image")).toBe(true);
    expect(isDeletionTargetKind("toString")).toBe(false);
  });
});
