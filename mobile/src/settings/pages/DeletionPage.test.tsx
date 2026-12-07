import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import type {
  DeletionGraph,
  DeletionRequest,
} from "@opencuria/client/types/runners";
import {
  buildDeletionGraph,
  buildDeletionRequest,
} from "@opencuria/client/types/runners.fixtures";
import { confirmAlert, mockClient, renderSettingsPage } from "../testUtils";
import {
  DeletionPage,
  deletionRoute,
  parseDeletionRoute,
} from "./DeletionPage";

const mockToasts: unknown[] = [];
jest.mock("../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

const target = { target_type: "image" as const, target_id: "image-1" };
const graph = buildDeletionGraph({
  fingerprint: "fp-1",
  counts: { images: 1, workspaces: 1 },
  images: [
    {
      id: "image-1",
      name: "Python 3",
      owner_id: "u1",
      owner_label: "",
      runner_id: "r1",
    },
  ],
  workspaces: [
    {
      id: "w1",
      name: "",
      owner_id: null,
      owner_label: "Grace",
      runner_id: "r1",
    },
  ],
});

function deletionPage({
  requests = [],
  preview = graph,
  admin = true,
  request = jest.fn((_target: unknown, mode: string) =>
    Promise.resolve(
      buildDeletionRequest({
        mode: mode === "force" ? "force" : "deferred",
        phase: "waiting_dependency",
      }),
    ),
  ),
  cancel = jest.fn(() =>
    Promise.resolve(buildDeletionRequest({ phase: "cancelled" })),
  ),
}: {
  requests?: DeletionRequest[];
  preview?: DeletionGraph;
  admin?: boolean;
  request?: jest.Mock;
  cancel?: jest.Mock;
} = {}) {
  const deletions = {
    list: jest.fn(() => Promise.resolve(requests)),
    preview: jest.fn(() => Promise.resolve(preview)),
    request,
    cancel,
  };
  const view = renderSettingsPage(
    <DeletionPage target={target} name="Python 3" />,
    { client: mockClient({ deletions }), admin },
  );
  return { ...view, deletions };
}

beforeEach(() => {
  mockToasts.length = 0;
});

describe("deletion routes", () => {
  it("round-trips a target and a name with colons", () => {
    const route = deletionRoute(target, "Python: 3.12");
    expect(parseDeletionRoute(route.slice("deletion:".length))).toEqual({
      target,
      name: "Python: 3.12",
    });
    expect(parseDeletionRoute("image:img-2")).toEqual({
      target: { target_type: "image", target_id: "img-2" },
      name: "",
    });
  });

  it("keeps names that are no valid URI component text", () => {
    const route = deletionRoute(target, "100% done");
    expect(parseDeletionRoute(route.slice("deletion:".length))?.name).toBe(
      "100% done",
    );
  });

  it("rejects unknown kinds and missing ids", () => {
    expect(parseDeletionRoute("workspace:w1")).toBeNull();
    expect(parseDeletionRoute("image")).toBeNull();
    expect(parseDeletionRoute("")).toBeNull();
  });
});

describe("DeletionPage", () => {
  it("requests an ordinary deletion and shows it pending", async () => {
    const { deletions, environment } = deletionPage();
    const invalidate = jest.spyOn(environment.resources, "invalidate");
    expect(screen.getByText("Python 3: image version")).toBeTruthy();
    const requestButton = await screen.findByRole("button", {
      name: "Request",
    });
    await waitFor(() => {
      expect(requestButton).not.toBeDisabled();
    });
    fireEvent.press(requestButton);
    expect(
      await screen.findByText("Deletion: Waiting until unused"),
    ).toBeTruthy();
    expect(deletions.request).toHaveBeenCalledWith(target, "deferred");
    expect(invalidate).toHaveBeenCalledWith("");
    expect(mockToasts).toEqual([
      { title: "Deletion requested", tone: "success" },
    ]);
    // A request is underway: nothing to request again.
    expect(screen.queryByRole("button", { name: "Request" })).toBeNull();
  });

  it("cancels a pending request", async () => {
    const { deletions } = deletionPage({
      requests: [
        buildDeletionRequest({
          phase: "waiting_dependency",
          diagnostic: "Used by 2 workspaces.",
        }),
      ],
    });
    expect(await screen.findByText("Used by 2 workspaces.")).toBeTruthy();
    fireEvent.press(
      screen.getByRole("button", { name: "Cancel pending request" }),
    );
    await waitFor(() => {
      expect(mockToasts).toEqual([
        { title: "Deletion request cancelled", tone: "success" },
      ]);
    });
    expect(deletions.cancel).toHaveBeenCalledWith("deletion-1");
    expect(screen.queryByText("Pending request")).toBeNull();
  });

  it("offers no cancel for a request that can no longer be cancelled", async () => {
    deletionPage({
      requests: [
        buildDeletionRequest({ phase: "executing", can_cancel: false }),
      ],
    });
    expect(await screen.findByText("Deletion: Deleting…")).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Cancel pending request" }),
    ).toBeNull();
  });

  it("cannot request before it knows whether a request is pending", async () => {
    const view = renderSettingsPage(
      <DeletionPage target={target} name="Python 3" />,
      {
        client: mockClient({
          deletions: {
            list: jest.fn(() => Promise.reject(new Error("Offline"))),
            preview: jest.fn(() => Promise.resolve(graph)),
          },
        }),
      },
    );
    expect(await view.findByText("Offline")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Request" })).toBeDisabled();
  });

  it("lets admins delete exactly the approved preview permanently", async () => {
    const { deletions } = deletionPage();
    expect(
      await screen.findByText("Removes: 1 images · 1 workspaces"),
    ).toBeTruthy();
    expect(screen.getByText("Python 3: Image · u1")).toBeTruthy();
    expect(screen.getByText("Workspace: Workspace · Grace")).toBeTruthy();
    const deleteButton = screen.getByRole("button", {
      name: "Delete permanently",
    });
    expect(deleteButton).toBeDisabled();
    fireEvent.press(
      screen.getByRole("switch", {
        name: "Approve permanent deletion of exactly this preview",
      }),
    );
    const alert = confirmAlert("Delete permanently");
    fireEvent.press(screen.getByRole("button", { name: "Delete permanently" }));
    await alert.press();
    expect(deletions.request).toHaveBeenCalledWith(target, "force", "fp-1");
  });

  it("blocks a forced deletion the preview cannot do", async () => {
    deletionPage({
      preview: buildDeletionGraph({ blockers: ["A runner is offline."] }),
    });
    expect(await screen.findByText("A runner is offline.")).toBeTruthy();
    expect(
      screen.getByRole("switch", {
        name: "Approve permanent deletion of exactly this preview",
      }),
    ).toBeDisabled();
  });

  it("shows members no forced deletion", async () => {
    const { deletions } = deletionPage({ admin: false });
    await screen.findByRole("button", { name: "Request" });
    expect(screen.queryByText("Force deletion")).toBeNull();
    expect(deletions.preview).not.toHaveBeenCalled();
  });

  it("explains a failed request and offers a retry", async () => {
    const { deletions } = deletionPage({
      request: jest.fn(() => Promise.reject(new Error(""))),
    });
    const requestButton = await screen.findByRole("button", {
      name: "Request",
    });
    await waitFor(() => {
      expect(requestButton).not.toBeDisabled();
    });
    fireEvent.press(requestButton);
    expect(
      await screen.findByText("The deletion request failed."),
    ).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(deletions.list).toHaveBeenCalledTimes(2);
    });
  });
});
