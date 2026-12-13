import { beforeEach, describe, expect, it, vi } from "vitest";
import type { GitTransport } from "@opencuria/chat-core/gitSnapshot";
import { __values } from "../../platform/test-mocks/expo-secure-store";
import {
  gitControllerFor,
  releaseGitControllers,
  type GitClient,
} from "./gitController";

function fakeClient(
  baseUrl = "https://server.test/api/v1",
  organizationId = "org",
): GitClient {
  const unused = () => Promise.reject(new Error("not used by this test"));
  const git: GitTransport = {
    repos: vi.fn(() =>
      Promise.resolve({
        ok: true,
        repos: ["app", "other"].map((name) => ({
          id: `/workspace/${name}`,
          path: `/workspace/${name}`,
          name,
          current_branch: "main",
          head_hash: "aaa",
        })),
      }),
    ),
    repo: unused,
    history: unused,
    commitDetails: unused,
    operation: unused,
    commitMessage: unused,
    fileContent: unused,
    fileLink: unused,
  };
  const api = {
    getContext: () => ({
      baseUrl,
      organizationId,
      accessToken: null,
      refreshToken: null,
      generation: 0,
    }),
  };
  return { api, git };
}

beforeEach(() => {
  __values.clear();
});

describe("gitControllerFor", () => {
  it.each([
    ["ws-2", "https://server.test/api/v1", "org"],
    ["ws", "https://another-server.test/api/v1", "org"],
    ["ws", "https://server.test/api/v1", "org-2"],
  ])(
    "keeps the selection per workspace %s, server %s, organization %s",
    async (workspaceId, baseUrl, organizationId) => {
      // Every client double is a new client, so each gets new controllers.
      const first = gitControllerFor(fakeClient(), "ws");
      await first.refresh({ withDetails: false });
      first.selectRepo("/workspace/other");
      first.dispose();

      const other = gitControllerFor(
        fakeClient(baseUrl, organizationId),
        workspaceId,
      );
      await other.refresh({ withDetails: false });
      expect(other.repo?.path).toBe("/workspace/app");

      const reopened = gitControllerFor(fakeClient(), "ws");
      await reopened.refresh({ withDetails: false });
      expect(reopened.repo?.path).toBe("/workspace/other");
      expect([...__values.values()]).toContain("/workspace/other");
    },
  );

  it("keeps one controller per client and workspace until they are released", () => {
    const client = fakeClient();
    const controller = gitControllerFor(client, "ws");
    expect(gitControllerFor(client, "ws")).toBe(controller);
    expect(gitControllerFor(client, "ws-2")).not.toBe(controller);
    expect(gitControllerFor(fakeClient(), "ws")).not.toBe(controller);

    const dispose = vi.spyOn(controller, "dispose");
    releaseGitControllers(client);
    expect(dispose).toHaveBeenCalledOnce();
    expect(gitControllerFor(client, "ws")).not.toBe(controller);
  });
});
