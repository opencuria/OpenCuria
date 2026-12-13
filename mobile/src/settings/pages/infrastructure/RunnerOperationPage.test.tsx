import { fireEvent, screen, waitFor } from "@testing-library/react-native";
import type { OperationInspection } from "@opencuria/client/types/runners";
import { confirmAlert, mockClient, renderSettingsPage } from "../../testUtils";
import { RunnerOperationPage } from "./RunnerOperationPage";

const mockToasts: unknown[] = [];
jest.mock("../../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

function inspection(
  overrides: Partial<OperationInspection> = {},
): OperationInspection {
  return {
    attempt: 2,
    diagnostic: "qemu exited during snapshot",
    evidence: { disk: "present" },
    intervention_required: true,
    operation_id: "op-1",
    permitted_actions: ["reconcile", "retry", "acknowledge_interrupted"],
    phase: "snapshot_capture",
    review_message: "The snapshot exists on the runner.",
    runner_id: "r1",
    status: "needs_review",
    target: "workspace",
    task_type: "capture",
    ...overrides,
  };
}

function operationPage(
  data: OperationInspection,
  disposeOperation: jest.Mock = jest.fn(() =>
    Promise.resolve({ operation_id: "op-1", reconciled: true }),
  ),
) {
  const inspectOperation = jest.fn(() => Promise.resolve(data));
  const view = renderSettingsPage(<RunnerOperationPage operationId="op-1" />, {
    client: mockClient({ runners: { inspectOperation, disposeOperation } }),
  });
  return { ...view, disposeOperation, inspectOperation };
}

beforeEach(() => {
  mockToasts.length = 0;
});

describe("RunnerOperationPage", () => {
  it("shows the verified state, its evidence and the permitted resolutions", async () => {
    operationPage(inspection());
    expect(await screen.findByText("Status: needs review")).toBeTruthy();
    expect(screen.getByText("Phase: snapshot capture")).toBeTruthy();
    expect(screen.getByText("The snapshot exists on the runner.")).toBeTruthy();
    expect(
      screen.getByText("Diagnostic: qemu exited during snapshot"),
    ).toBeTruthy();
    expect(
      screen.getByText('Evidence: {\n  "disk": "present"\n}', {
        normalizer: (text) => text,
      }),
    ).toBeTruthy();
    for (const title of [
      "Apply confirmed result",
      "Retry",
      "Close interrupted operation",
    ])
      expect(screen.getByRole("button", { name: title })).toBeTruthy();
  });

  it("explains an unverified state without a diagnostic", async () => {
    operationPage(
      inspection({
        review_message: "",
        diagnostic: "",
        permitted_actions: ["retry"],
      }),
    );
    expect(
      await screen.findByText(
        "Status could not be verified. Check the runner connection and see Details.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/Diagnostic:/)).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Close interrupted operation" }),
    ).toBeNull();
  });

  it("resolves the operation, refreshes storage and goes back", async () => {
    const { disposeOperation, navigation, environment } =
      operationPage(inspection());
    const invalidate = jest.spyOn(environment.resources, "invalidate");
    fireEvent.press(
      await screen.findByRole("button", { name: "Apply confirmed result" }),
    );
    await waitFor(() => {
      expect(navigation.pop).toHaveBeenCalled();
    });
    expect(disposeOperation).toHaveBeenCalledWith("op-1", "reconcile");
    expect(invalidate).toHaveBeenCalled();
    expect(mockToasts).toEqual([
      { title: "Apply confirmed result", tone: "success" },
    ]);
  });

  it("asks before closing an interrupted operation", async () => {
    const { disposeOperation } = operationPage(inspection());
    const alert = confirmAlert("Close operation");
    fireEvent.press(
      await screen.findByRole("button", {
        name: "Close interrupted operation",
      }),
    );
    expect(disposeOperation).not.toHaveBeenCalled();
    await alert.press();
    expect(disposeOperation).toHaveBeenCalledWith(
      "op-1",
      "acknowledge_interrupted",
    );
  });

  it("stays when the resolution fails", async () => {
    const { navigation } = operationPage(
      inspection(),
      jest.fn(() => Promise.reject(new Error("Runner offline"))),
    );
    fireEvent.press(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(mockToasts).toEqual([
        {
          title: "The operation could not be resolved",
          message: "Runner offline",
          tone: "error",
        },
      ]);
    });
    expect(navigation.pop).not.toHaveBeenCalled();
  });

  it("offers a retry when the operation could not load", async () => {
    const inspectOperation = jest.fn(() => Promise.reject(new Error("Gone")));
    renderSettingsPage(<RunnerOperationPage operationId="op-1" />, {
      client: mockClient({ runners: { inspectOperation } }),
    });
    expect(await screen.findByText("Couldn’t load operation")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(inspectOperation).toHaveBeenCalledTimes(2);
    });
  });
});
