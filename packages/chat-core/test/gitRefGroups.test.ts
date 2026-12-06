import { describe, expect, it } from "vitest";

import type { GitRefTag } from "../src/gitTypes";
import { groupRefTags, parseRemoteRef } from "../src/gitRefGroups";
import { present } from "./testUtils";

function tag(name: string, remote = false, current = false): GitRefTag {
  return { name, remote, current };
}

describe("parseRemoteRef", () => {
  it("prefers the longest known-remote prefix (origin/feature/foo)", () => {
    expect(parseRemoteRef("origin/feature/foo", ["origin"])).toEqual({
      remote: "origin",
      branch: "feature/foo",
    });
  });
});

describe("groupRefTags", () => {
  it("groups a local branch with its same-name remote into one badge", () => {
    const groups = groupRefTags(
      [tag("main", false, true), tag("origin/main", true)],
      ["origin"],
    );
    expect(groups).toHaveLength(1);
    expect(groups[0]).toMatchObject({
      local: { name: "main", current: true },
      remotes: [{ full: "origin/main", remote: "origin" }],
      isHead: false,
    });
  });

  it("collects multiple remotes into one badge, sorted by remote", () => {
    const groups = groupRefTags(
      [
        tag("main", false, true),
        tag("upstream/main", true),
        tag("origin/main", true),
      ],
      ["origin", "upstream"],
    );
    expect(groups).toHaveLength(1);
    expect(present(groups[0]).remotes).toEqual([
      { full: "origin/main", remote: "origin" },
      { full: "upstream/main", remote: "upstream" },
    ]);
  });

  it("never matches fork/main to local main (no suffix guessing)", () => {
    const groups = groupRefTags(
      [tag("main", false, true), tag("fork/main", true)],
      ["origin"],
    );
    expect(groups).toHaveLength(2);
    const local = groups.find((g) => g.local?.name === "main");
    expect(local?.remotes).toEqual([]);
    const remote = groups.find((g) => g.local === null);
    expect(remote?.remotes).toEqual([{ full: "fork/main", remote: "fork" }]);
  });

  it("keeps the HEAD pseudo-tag always separate", () => {
    const groups = groupRefTags(
      [
        tag("HEAD", false, true),
        tag("main", false, true),
        tag("origin/main", true),
      ],
      ["origin"],
    );
    expect(groups).toHaveLength(2);
    expect(groups[0]).toMatchObject({ isHead: true, local: { name: "HEAD" } });
    expect(present(groups[0]).remotes).toEqual([]);
  });
});
