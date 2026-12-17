import { act, fireEvent, screen, within } from "@testing-library/react-native";
import type {
  OrganizationDetail,
  WorkspacePolicyInput,
} from "@opencuria/client/types/account";
import { mockClient, renderSettingsPage } from "../testUtils";
import { WorkspacePolicyPage } from "./WorkspacePolicyPage";

const mockToasts: unknown[] = [];
jest.mock("../../ui/toast", () => ({
  showToast: (toast: unknown) => mockToasts.push(toast),
}));

function policy(
  overrides: Partial<OrganizationDetail> = {},
): OrganizationDetail {
  return {
    id: "org-1",
    name: "Acme",
    slug: "acme",
    role: "admin",
    created_at: "2026-01-01T00:00:00Z",
    image_versions_to_keep: 3,
    workspace_auto_stop_timeout_minutes: 240,
    ...overrides,
  };
}

function policyPage(
  stored: OrganizationDetail,
  organizationId: string | null = "org-1",
) {
  const get = jest.fn(() => Promise.resolve(stored));
  const updateWorkspacePolicy = jest.fn(
    (_id: string, input: WorkspacePolicyInput) =>
      Promise.resolve({
        ...stored,
        image_versions_to_keep:
          input.image_versions_to_keep ?? stored.image_versions_to_keep,
        workspace_auto_stop_timeout_minutes:
          input.workspace_auto_stop_timeout_minutes ?? null,
      }),
  );
  renderSettingsPage(<WorkspacePolicyPage />, {
    client: mockClient({ organizations: { get, updateWorkspacePolicy } }),
    environment: { organizationId },
  });
  return { get, updateWorkspacePolicy };
}
const picker = () => within(screen.getByTestId("timeout"));
/** Lets the autosave's 500 ms debounce run and its save settle. */
async function autosave() {
  await act(async () => {
    jest.advanceTimersByTime(600);
    await Promise.resolve();
  });
}

beforeEach(() => {
  jest.useFakeTimers();
});
afterEach(() => {
  jest.useRealTimers();
});

describe("WorkspacePolicyPage", () => {
  it("shows the stored auto-stop and image retention", async () => {
    policyPage(policy());
    await act(() => Promise.resolve());
    expect(
      screen.getByRole("switch", { name: "Stop inactive workspaces" }),
    ).toBeChecked();
    expect(screen.getByText("Inactive workspaces stop after 4h.")).toBeTruthy();
    expect(picker().getByRole("button", { name: "4h" })).toBeSelected();
    expect(screen.getByText("Versions to keep: 3")).toBeTruthy();
    expect(
      screen.getByText(/^Applies to all workspaces in Acme\./),
    ).toBeTruthy();
  });

  it("saves a preset timeout automatically", async () => {
    const { updateWorkspacePolicy } = policyPage(policy());
    await act(() => Promise.resolve());
    fireEvent.press(picker().getByRole("button", { name: "1d" }));
    await autosave();
    expect(updateWorkspacePolicy).toHaveBeenCalledWith("org-1", {
      workspace_auto_stop_timeout_minutes: 1440,
      image_versions_to_keep: 3,
    });
  });

  it("takes custom minutes and refuses invalid ones", async () => {
    const { updateWorkspacePolicy } = policyPage(policy());
    await act(() => Promise.resolve());
    fireEvent.press(picker().getByRole("button", { name: "Custom" }));
    const minutes = screen.getByLabelText("Minutes");
    // Custom starts from the minutes chosen before.
    expect(minutes).toHaveProp("value", "240");
    fireEvent.changeText(minutes, "1.5");
    await autosave();
    expect(updateWorkspacePolicy).not.toHaveBeenCalled();
    fireEvent.changeText(minutes, "20000");
    await autosave();
    expect(
      screen.getByText("Enter a whole number of minutes between 1 and 10080."),
    ).toBeTruthy();
    expect(updateWorkspacePolicy).not.toHaveBeenCalled();
    fireEvent.changeText(minutes, " 90 ");
    await autosave();
    expect(
      screen.getByText("Inactive workspaces stop after 1h 30m."),
    ).toBeTruthy();
    expect(updateWorkspacePolicy).toHaveBeenCalledWith(
      "org-1",
      expect.objectContaining({ workspace_auto_stop_timeout_minutes: 90 }),
    );
  });

  it("saves without auto-stop although its custom minutes are invalid", async () => {
    const { updateWorkspacePolicy } = policyPage(policy());
    await act(() => Promise.resolve());
    fireEvent.press(picker().getByRole("button", { name: "Custom" }));
    fireEvent.changeText(screen.getByLabelText("Minutes"), "soon");
    fireEvent.press(
      screen.getByRole("switch", { name: "Stop inactive workspaces" }),
    );
    await autosave();
    expect(updateWorkspacePolicy).toHaveBeenCalledWith("org-1", {
      workspace_auto_stop_timeout_minutes: null,
      image_versions_to_keep: 3,
    });
  });

  it("opens a stored timeout that is no preset as custom minutes", async () => {
    policyPage(policy({ workspace_auto_stop_timeout_minutes: 45 }));
    await act(() => Promise.resolve());
    expect(picker().getByRole("button", { name: "Custom" })).toBeSelected();
    expect(screen.getByLabelText("Minutes")).toHaveProp("value", "45");
  });

  it("turns auto-stop off and keeps more image versions", async () => {
    const { updateWorkspacePolicy } = policyPage(policy());
    await act(() => Promise.resolve());
    fireEvent.press(
      screen.getByRole("switch", { name: "Stop inactive workspaces" }),
    );
    expect(screen.queryByTestId("timeout")).toBeNull();
    expect(
      screen.getByText(
        "Inactive workspaces keep running until someone stops them.",
      ),
    ).toBeTruthy();
    fireEvent.press(
      screen.getByRole("button", { name: "Increase Versions to keep" }),
    );
    await autosave();
    expect(updateWorkspacePolicy).toHaveBeenCalledWith("org-1", {
      workspace_auto_stop_timeout_minutes: null,
      image_versions_to_keep: 4,
    });
  });

  it("starts a policy without auto-stop at the default when switched on", async () => {
    policyPage(policy({ workspace_auto_stop_timeout_minutes: null }));
    await act(() => Promise.resolve());
    fireEvent.press(
      screen.getByRole("switch", { name: "Stop inactive workspaces" }),
    );
    expect(picker().getByRole("button", { name: "4h" })).toBeSelected();
  });

  it("waits for an organization and explains a failed load", async () => {
    policyPage(policy(), null);
    expect(screen.getByText("Loading")).toBeTruthy();
    const get = jest.fn(() => Promise.reject(new Error("Offline")));
    renderSettingsPage(<WorkspacePolicyPage />, {
      client: mockClient({ organizations: { get } }),
    });
    await act(() => Promise.resolve());
    expect(screen.getByText("Couldn’t load workspace policy")).toBeTruthy();
  });
});

describe("core capabilities", () => {
  it("switches a core capability off for the organization", async () => {
    const listCore = jest.fn(() =>
      Promise.resolve([
        {
          id: "cua",
          name: "Computer Use",
          description: "Desktop.",
          enabled: true,
        },
      ]),
    );
    const setCore = jest.fn((id: string, enabled: boolean) =>
      Promise.resolve({
        id,
        name: "Computer Use",
        description: "Desktop.",
        enabled,
      }),
    );
    renderSettingsPage(<WorkspacePolicyPage />, {
      client: mockClient({
        organizations: { get: jest.fn(() => Promise.resolve(policy())) },
        plugins: { listCore, setCore },
      }),
      environment: { organizationId: "org-1" },
    });
    await act(() => Promise.resolve());

    const toggle = screen.getByRole("switch", { name: "Computer Use" });
    expect(toggle).toBeChecked();
    expect(screen.getByText("Core capabilities")).toBeTruthy();
    await act(async () => {
      fireEvent.press(toggle);
      await Promise.resolve();
    });
    expect(setCore).toHaveBeenCalledWith("cua", false);
    expect(
      screen.getByRole("switch", { name: "Computer Use" }),
    ).not.toBeChecked();
  });

  it("reports a failed switch", async () => {
    renderSettingsPage(<WorkspacePolicyPage />, {
      client: mockClient({
        organizations: { get: jest.fn(() => Promise.resolve(policy())) },
        plugins: {
          listCore: jest.fn(() =>
            Promise.resolve([
              {
                id: "apps",
                name: "Apps",
                description: "Phone.",
                enabled: true,
              },
            ]),
          ),
          setCore: jest.fn(() => Promise.reject(new Error("nope"))),
        },
      }),
      environment: { organizationId: "org-1" },
    });
    await act(() => Promise.resolve());
    await act(async () => {
      fireEvent.press(screen.getByRole("switch", { name: "Apps" }));
      await Promise.resolve();
    });
    expect(mockToasts).toContainEqual(
      expect.objectContaining({
        title: "Failed to update Apps",
        tone: "error",
      }),
    );
  });
});
