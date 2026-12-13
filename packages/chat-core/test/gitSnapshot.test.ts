import { describe, expect, it } from "vitest";
import { normalizeRepoSnapshot } from "../src/gitModel";
import { INITIAL_GIT_SNAPSHOT, selectedGitRepo } from "../src/gitSnapshot";
import type { GitRepoSummary } from "../src/gitTypes";

const SUMMARY: GitRepoSummary = {
  id: "repo-1",
  name: "app",
  path: "/workspace/app",
  currentBranch: "main",
  headHash: "c1",
};

describe("selectedGitRepo", () => {
  it("is null until a known repository is selected", () => {
    expect(selectedGitRepo(INITIAL_GIT_SNAPSHOT)).toBeNull();
    expect(
      selectedGitRepo({
        ...INITIAL_GIT_SNAPSHOT,
        repos: [SUMMARY],
        selectedRepoId: "gone",
      }),
    ).toBeNull();
  });

  it("shows the summary until the details load, then the details", () => {
    const snapshot = {
      ...INITIAL_GIT_SNAPSHOT,
      repos: [SUMMARY],
      selectedRepoId: "repo-1",
    };
    expect(selectedGitRepo(snapshot)).toMatchObject({
      id: "repo-1",
      path: "/workspace/app",
      currentBranch: "main",
      headHash: "c1",
      branches: [],
      changes: [],
      hasMore: true,
    });
    const details = normalizeRepoSnapshot({
      id: "repo-1",
      name: "app",
      path: "/workspace/app",
      current_branch: "dev",
      has_more: false,
    });
    expect(
      selectedGitRepo({
        ...snapshot,
        repoDetails: { "/workspace/app": details },
      }),
    ).toBe(details);
  });
});
