import { Alert, type AlertButton } from "react-native";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { showToast } from "../ui/toast";
import { present } from "../platform/expectations.fixtures";
import {
  confirmRecreateWorkspace,
  confirmRemoveWorkspace,
  errorText,
  startWorkspace,
  stopWorkspace,
} from "./workspaceOperations";
import {
  api,
  asClient,
  baseImage,
  docs,
  mockClient,
  workspace,
} from "./workspaces.fixtures";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

const toast = jest.mocked(showToast);

/** Captures the next Alert; `button(text)` finds one of its buttons. */
function captureAlert() {
  const alert = jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
  const call = () => present(alert.mock.calls.at(-1));
  return {
    alert,
    title: () => call()[0],
    message: () => call()[1],
    buttons: () => (call()[2] ?? []).map((entry) => entry.text),
    button: (text: string): AlertButton =>
      present(call()[2]?.find((entry) => entry.text === text)),
    dismiss: () => call()[3]?.onDismiss?.(),
  };
}

beforeEach(() => {
  toast.mockClear();
});
afterEach(() => {
  jest.restoreAllMocks();
});

describe("errorText", () => {
  it("uses an error's message, else the fallback", () => {
    expect(errorText(new Error("Busy"), "Try again")).toBe("Busy");
    expect(errorText(new Error(""), "Try again")).toBe("Try again");
    expect(errorText("Busy", "Try again")).toBe("Try again");
  });
});

describe("startWorkspace and stopWorkspace", () => {
  it("start or stop and say so", async () => {
    const client = mockClient();
    await expect(startWorkspace(asClient(client), docs)).resolves.toBe(true);
    await expect(stopWorkspace(asClient(client), api)).resolves.toBe(true);
    expect(client.workspaces.resume).toHaveBeenCalledWith(docs.id);
    expect(client.workspaces.stop).toHaveBeenCalledWith(api.id);
    expect(toast.mock.calls.map(([options]) => options)).toEqual([
      {
        title: "Starting workspace",
        message: "docs is starting…",
        tone: "info",
      },
      {
        title: "Stopping workspace",
        message: "api is stopping…",
        tone: "info",
      },
    ]);
  });

  it("report a failure and resolve to false", async () => {
    const client = mockClient();
    client.workspaces.resume.mockRejectedValueOnce(new Error("No capacity"));
    client.workspaces.stop.mockRejectedValueOnce(new Error(""));
    await expect(startWorkspace(asClient(client), docs)).resolves.toBe(false);
    await expect(stopWorkspace(asClient(client), api)).resolves.toBe(false);
    expect(toast.mock.calls.map(([options]) => options)).toEqual([
      { title: "Start failed", message: "No capacity", tone: "error" },
      { title: "Stop failed", message: "Please try again.", tone: "error" },
    ]);
  });
});

describe("confirmRemoveWorkspace", () => {
  it("asks first, then queues the removal and closes before the toast", async () => {
    const client = mockClient();
    const shown = captureAlert();
    const order: string[] = [];
    toast.mockImplementation(() => order.push("toast"));
    const answer = confirmRemoveWorkspace(asClient(client), api, () =>
      order.push("accepted"),
    );
    expect(shown.title()).toBe("Remove workspace?");
    expect(shown.message()).toBe(
      "“api” and everything stored only inside it will be removed. This cannot be undone.",
    );
    expect(client.workspaces.delete).not.toHaveBeenCalled();
    shown.button("Remove").onPress?.();
    await expect(answer).resolves.toBe(true);
    expect(client.workspaces.delete).toHaveBeenCalledWith(api.id);
    expect(order).toEqual(["accepted", "toast"]);
    expect(toast).toHaveBeenCalledWith({
      title: "Removing workspace",
      message: "api is being removed…",
      tone: "info",
    });
  });

  it("says a removal waits for an offline runner and retries a failed one", async () => {
    const client = mockClient();
    const shown = captureAlert();
    const failed = workspace({
      name: "old",
      status: "delete_failed",
      runner_online: false,
    });
    const answer = confirmRemoveWorkspace(asClient(client), failed);
    expect(shown.title()).toBe("Retry removal?");
    shown.button("Remove").onPress?.();
    await expect(answer).resolves.toBe(true);
    expect(toast).toHaveBeenCalledWith({
      title: "Removal queued",
      message: "Removal continues when the runner reconnects.",
      tone: "info",
    });
  });

  it("resolves false when cancelled, dismissed or refused", async () => {
    const client = mockClient();
    const shown = captureAlert();
    const cancelled = confirmRemoveWorkspace(asClient(client), api);
    shown.button("Cancel").onPress?.();
    await expect(cancelled).resolves.toBe(false);
    const dismissed = confirmRemoveWorkspace(asClient(client), api);
    shown.dismiss();
    await expect(dismissed).resolves.toBe(false);
    expect(client.workspaces.delete).not.toHaveBeenCalled();

    const accepted = jest.fn();
    client.workspaces.delete.mockRejectedValueOnce(new Error("Locked"));
    const refused = confirmRemoveWorkspace(asClient(client), api, accepted);
    shown.button("Remove").onPress?.();
    await expect(refused).resolves.toBe(false);
    expect(accepted).not.toHaveBeenCalled();
    expect(toast).toHaveBeenLastCalledWith({
      title: "Removal failed",
      message: "Locked",
      tone: "error",
    });
  });
});

describe("confirmRecreateWorkspace", () => {
  const current = { ...baseImage, update_available: false, latest_id: null };

  it("offers reset and update with what is lost and recloned", async () => {
    const client = mockClient();
    const shown = captureAlert();
    const answer = confirmRecreateWorkspace(asClient(client), api);
    expect(shown.title()).toBe("Reset or update workspace?");
    expect(shown.message()).toBe(
      "Recreates “api” from node-dev. Files, installed packages, uncommitted changes and running processes are permanently deleted. Chats, settings, credentials and schedules are kept.\n\nCloned again: https://github.com/acme/api",
    );
    expect(shown.buttons()).toEqual(["Cancel", "Reset to v3", "Update to v4"]);
    shown.button("Update to v4").onPress?.();
    await expect(answer).resolves.toBe(true);
    expect(client.workspaces.recreate).toHaveBeenCalledWith(
      api.id,
      "version-4",
    );
    expect(toast).toHaveBeenCalledWith({
      title: "Updating workspace",
      message: "api is being recreated from its image…",
      tone: "info",
    });
  });

  it("resets to the current version without repositories to clone", async () => {
    const client = mockClient();
    const shown = captureAlert();
    const plain: Workspace = workspace({ name: "plain", base_image: current });
    const answer = confirmRecreateWorkspace(asClient(client), plain);
    expect(shown.title()).toBe("Reset workspace?");
    expect(shown.message()).not.toMatch(/Cloned again/);
    shown.button("Reset to v3").onPress?.();
    await expect(answer).resolves.toBe(true);
    expect(client.workspaces.recreate).toHaveBeenCalledWith(
      plain.id,
      "version-3",
    );
    expect(toast.mock.calls[0]?.[0]).toMatchObject({
      title: "Resetting workspace",
    });
  });

  it("explains why a workspace cannot be reset", async () => {
    const client = mockClient();
    const shown = captureAlert();
    const untracked = confirmRecreateWorkspace(asClient(client), docs);
    expect(shown.title()).toBe("Cannot reset workspace");
    expect(shown.message()).toBe(
      "This workspace predates image tracking and cannot be reset.",
    );
    shown.button("OK").onPress?.();
    await expect(untracked).resolves.toBe(false);
    const deleting = workspace({
      base_image: { ...current, status: "deleting" },
    });
    void confirmRecreateWorkspace(asClient(client), deleting);
    expect(shown.message()).toBe(
      "Its image version is being deleted. Delete the workspace instead.",
    );
    expect(client.workspaces.recreate).not.toHaveBeenCalled();
  });

  it("resolves false when cancelled, dismissed or refused", async () => {
    const client = mockClient();
    const shown = captureAlert();
    const cancelled = confirmRecreateWorkspace(asClient(client), api);
    shown.button("Cancel").onPress?.();
    await expect(cancelled).resolves.toBe(false);
    const dismissed = confirmRecreateWorkspace(asClient(client), api);
    shown.dismiss();
    await expect(dismissed).resolves.toBe(false);
    client.workspaces.recreate.mockRejectedValueOnce(new Error(""));
    const refused = confirmRecreateWorkspace(asClient(client), api);
    shown.button("Reset to v3").onPress?.();
    await expect(refused).resolves.toBe(false);
    expect(toast).toHaveBeenLastCalledWith({
      title: "Reset failed",
      message: "Please try again.",
      tone: "error",
    });
  });
});
