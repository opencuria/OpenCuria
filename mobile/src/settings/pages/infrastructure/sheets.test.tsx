import { mockClient, renderSettingsPage } from "../../testUtils";
import { workspace } from "./infrastructure.fixtures";
import { CaptureOverlay, CreateWorkspaceOverlay } from "./sheets";

const mockSheets: { name: string; props: Record<string, unknown> }[] = [];
const mockCatalogs: unknown[][] = [];
jest.mock("../../../workspaces/useWorkspaceCatalog", () => ({
  useWorkspaceCatalog: (...args: unknown[]) => {
    mockCatalogs.push(args);
    return { catalog: "fresh" };
  },
}));
jest.mock("../../../workspaces/CaptureImageSheet", () => ({
  CaptureImageSheet: (props: Record<string, unknown>) => {
    mockSheets.push({ name: "capture", props });
    return null;
  },
}));
jest.mock("../../../workspaces/CreateWorkspaceSheet", () => ({
  CreateWorkspaceSheet: (props: Record<string, unknown>) => {
    mockSheets.push({ name: "create", props });
    return null;
  },
}));

const client = mockClient({});

beforeEach(() => {
  mockSheets.length = 0;
  mockCatalogs.length = 0;
});

describe("settings overlays", () => {
  it("captures a workspace with a freshly loaded catalog", () => {
    const shown = workspace({ id: "w1" });
    const onClose = jest.fn();
    const onCaptured = jest.fn(() => Promise.resolve());
    renderSettingsPage(
      <CaptureOverlay
        workspace={shown}
        onClose={onClose}
        onCaptured={onCaptured}
      />,
      { client },
    );
    expect(mockCatalogs.at(-1)).toEqual([client, true]);
    expect(mockSheets.at(-1)).toEqual({
      name: "capture",
      props: {
        workspace: shown,
        client,
        catalog: { catalog: "fresh" },
        onClose,
        onCaptured,
      },
    });
  });

  it("creates a workspace in the organization from the chosen image", () => {
    const onClose = jest.fn();
    const onCreated = jest.fn(() => Promise.resolve());
    renderSettingsPage(
      <CreateWorkspaceOverlay
        imageValue="captured:v3"
        onClose={onClose}
        onCreated={onCreated}
      />,
      { client },
    );
    expect(mockSheets.at(-1)).toEqual({
      name: "create",
      props: {
        visible: true,
        client,
        catalog: { catalog: "fresh" },
        organizationId: "org-1",
        initialImageValue: "captured:v3",
        onClose,
        onCreated,
      },
    });
  });
});
