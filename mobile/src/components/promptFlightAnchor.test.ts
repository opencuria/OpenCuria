import { beforeEach, describe, expect, it } from "vitest";
import {
  armAnchor,
  claimAnchor,
  disarmAnchor,
  type PromptFlightAnchor,
} from "./promptFlightAnchor";

const anchor: PromptFlightAnchor = (report) => {
  report(420);
};

let key = 0;
/** A row key no earlier test has claimed. */
const row = () => `row-${String((key += 1))}`;

beforeEach(() => {
  disarmAnchor();
});

describe("prompt flight anchor", () => {
  it("hands the armed anchor to the first row that claims it, once", () => {
    armAnchor(anchor, 1000);
    expect(claimAnchor(row(), 1500)).toBe(anchor);
    expect(claimAnchor(row(), 1500)).toBeNull();
  });

  it("serves a strict-mode replay of the same mount, but not a later remount", () => {
    const sent = row();
    armAnchor(anchor, 1000);
    expect(claimAnchor(sent, 1000)).toBe(anchor);
    expect(claimAnchor(sent, 2000)).toBe(anchor);
    expect(claimAnchor(sent, 2001)).toBeNull();
  });

  it("expires an unclaimed anchor after three seconds", () => {
    armAnchor(anchor, 1000);
    expect(claimAnchor(row(), 4001)).toBeNull();
    armAnchor(anchor, 1000);
    expect(claimAnchor(row(), 4000)).toBe(anchor);
  });

  it("has nothing to claim after the composer disarmed it", () => {
    armAnchor(anchor, 1000);
    disarmAnchor();
    expect(claimAnchor(row(), 1000)).toBeNull();
  });

  it("forgets the oldest claims beyond fifty rows", () => {
    const first = row();
    armAnchor(anchor, 1000);
    claimAnchor(first, 1000);
    for (let index = 0; index < 50; index += 1) {
      armAnchor(anchor, 1000);
      claimAnchor(row(), 1000);
    }
    armAnchor(() => undefined, 1000);
    expect(claimAnchor(first, 1000)).not.toBe(anchor);
  });
});
