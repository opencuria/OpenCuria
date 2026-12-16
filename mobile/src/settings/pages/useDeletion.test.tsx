import { act, render, waitFor } from "@testing-library/react-native";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  DeletionGraph,
  DeletionRequest,
} from "@opencuria/client/types/runners";
import {
  buildDeletionGraph,
  buildDeletionRequest,
} from "@opencuria/client/types/runners.fixtures";
import { ResourceStore } from "../resources";
import {
  SettingsEnvironmentContext,
  type SettingsEnvironment,
} from "../SettingsContext";
import { mockClient, testOrganization, testUser } from "../testUtils";
import { useDeletionLookup, type DeletionLookup } from "./useDeletion";

function environment(
  client: OpenCuriaClient,
  isAdmin: boolean,
): SettingsEnvironment {
  return {
    client,
    user: testUser,
    organizations: [testOrganization],
    organizationId: testOrganization.id,
    organization: testOrganization,
    isAdmin,
    isInstanceAdmin: false,
    serverUrl: "https://curia.example",
    offline: false,
    resources: new ResourceStore(),
    workspaces: [],
    refreshWorkspaces: jest.fn(() => Promise.resolve()),
    onCatalogChanged: jest.fn(),
    onOpenWorkspace: jest.fn(),
    selectOrganization: jest.fn(),
    createOrganization: jest.fn(() => Promise.resolve()),
    signOut: jest.fn(),
  };
}

function Probe({
  targetId,
  onLookup,
}: {
  targetId: string;
  onLookup: (lookup: DeletionLookup) => void;
}): null {
  onLookup(useDeletionLookup("image", targetId));
  return null;
}

/** Renders the lookup and returns its latest value and a re-render. */
function renderLookup(client: OpenCuriaClient, isAdmin: boolean) {
  let latest: DeletionLookup | null = null;
  const onLookup = (lookup: DeletionLookup) => {
    latest = lookup;
  };
  const tree = (admin: boolean, targetId: string) => (
    <SettingsEnvironmentContext.Provider value={environment(client, admin)}>
      <Probe targetId={targetId} onLookup={onLookup} />
    </SettingsEnvironmentContext.Provider>
  );
  const view = render(tree(isAdmin, "image-1"));
  return {
    lookup(): DeletionLookup {
      if (!latest) throw new Error("The lookup did not render.");
      return latest;
    },
    rerender(admin: boolean, targetId = "image-1") {
      view.rerender(tree(admin, targetId));
    },
  };
}

function deferred<T>() {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

it("looks up again with loading and nothing approved when the role changes", async () => {
  const graph = buildDeletionGraph({ fingerprint: "after-promotion" });
  const preview = jest.fn(() => Promise.resolve(graph));
  const client = mockClient({
    deletions: { list: jest.fn(() => Promise.resolve([])), preview },
  });
  const view = renderLookup(client, false);
  await waitFor(() => {
    expect(view.lookup().loading).toBe(false);
  });
  expect(preview).not.toHaveBeenCalled();
  act(() => {
    view.lookup().setApproved(true);
  });
  expect(view.lookup().approved).toBe(true);

  view.rerender(true);
  expect(view.lookup()).toMatchObject({ loading: true, approved: false });
  await waitFor(() => {
    expect(view.lookup().loading).toBe(false);
  });
  expect(view.lookup().graph).toBe(graph);
  expect(preview).toHaveBeenCalledWith({
    target_type: "image",
    target_id: "image-1",
  });
});

it("drops the result of a lookup for the previous target", async () => {
  const first = deferred<DeletionRequest[]>();
  const second = deferred<DeletionRequest[]>();
  const list = jest
    .fn<Promise<DeletionRequest[]>, []>()
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  const preview = jest.fn<Promise<DeletionGraph>, []>();
  const view = renderLookup(
    mockClient({ deletions: { list, preview } }),
    false,
  );

  view.rerender(false, "image-2");
  const current = buildDeletionRequest({ id: "new", target_id: "image-2" });
  await act(async () => {
    second.resolve([current]);
    await second.promise;
  });
  expect(view.lookup()).toMatchObject({ loading: false, request: current });

  await act(async () => {
    first.resolve([buildDeletionRequest({ id: "old", target_id: "image-1" })]);
    await first.promise;
  });
  expect(view.lookup().request).toBe(current);
});
