import { Alert, type AlertButton } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { buildCredential } from "@opencuria/client/types/credentials.fixtures";
import { showToast } from "../ui/toast";
import { ThemeProvider } from "../ui/theme";
import { present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";
import {
  WorkspaceDetailSheet,
  type WorkspaceDetailSheetProps,
} from "./WorkspaceDetailSheet";
import {
  confirmRecreateWorkspace,
  confirmRemoveWorkspace,
  startWorkspace,
  stopWorkspace,
} from "./workspaceOperations";
import {
  api,
  asClient,
  docs,
  mockClient,
  workspace,
  workspaceCatalog,
} from "./workspaces.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("../ui/toast", () => ({
  ...jest.requireActual<typeof import("../ui/toast")>("../ui/toast"),
  showToast: jest.fn(),
}));
jest.mock("./workspaceOperations", () => ({
  ...jest.requireActual<typeof import("./workspaceOperations")>(
    "./workspaceOperations",
  ),
  startWorkspace: jest.fn(() => Promise.resolve(true)),
  stopWorkspace: jest.fn(() => Promise.resolve(false)),
  confirmRecreateWorkspace: jest.fn(() => Promise.resolve(true)),
  confirmRemoveWorkspace: jest.fn(() => Promise.resolve(true)),
}));

const toast = jest.mocked(showToast);

function renderDetail(
  target: Workspace | null,
  {
    client = mockClient(),
    ...props
  }: Partial<Omit<WorkspaceDetailSheetProps, "client">> & {
    client?: ReturnType<typeof mockClient>;
  } = {},
) {
  const handlers = {
    onClose: jest.fn(),
    onOpenChat: jest.fn(),
    onChanged: jest.fn(() => Promise.resolve()),
  };
  const element = (current: Workspace | null) => (
    <ThemeProvider>
      <WorkspaceDetailSheet
        workspace={current}
        client={asClient(client)}
        catalog={workspaceCatalog()}
        organizationId="org"
        canOpenChat
        {...handlers}
        {...props}
      />
    </ThemeProvider>
  );
  const tree = render(element(target));
  return {
    client,
    tree,
    ...handlers,
    rerender: (next: Workspace) => {
      tree.rerender(element(next));
    },
  };
}

const save = () => screen.getByTestId("workspace-save");
const quick = (id: string) => screen.getByTestId(`workspace-header-${id}`);
const settled = () => actAsync(() => undefined);

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
});
afterEach(() => {
  jest.restoreAllMocks();
});

describe("WorkspaceDetailSheet", () => {
  it("renders nothing without a workspace", () => {
    expect(renderDetail(null).tree.toJSON()).toBeNull();
  });

  it("saves a rename, closes and reloads the list", async () => {
    const { client, onClose, onChanged } = renderDetail(api);
    expect(save()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Name"), "api-renamed");
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(client.workspaces.update).toHaveBeenCalledWith(
      api.id,
      expect.objectContaining({ name: "api-renamed" }),
    );
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(toast).toHaveBeenCalledWith({
      title: "Workspace saved",
      tone: "success",
      message: undefined,
    });
  });

  it("names a pending credential sync and a restart", async () => {
    const client = mockClient();
    client.workspaces.update
      .mockResolvedValueOnce({
        name: "api",
        credential_sync_status: "failed",
        credential_sync_detail: null,
        active_operation: null,
      })
      .mockResolvedValueOnce({
        name: "api",
        credential_sync_status: "not_required",
        active_operation: "restarting",
      });
    renderDetail(api, { client });
    fireEvent.changeText(screen.getByLabelText("Name"), "api-2");
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(toast).toHaveBeenLastCalledWith({
      title: "Workspace saved",
      message: "Credentials are applied once the runner synchronizes them.",
      tone: "warning",
    });
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(toast).toHaveBeenLastCalledWith({
      title: "Workspace restarting",
      message: "api restarts to apply the new resources.",
    });
  });

  it("says new credentials of a stopped workspace apply at its next start", async () => {
    const stopped = workspace({
      id: "ws-stopped",
      name: "stopped",
      status: "stopped",
    });
    const credential = buildCredential({ id: "cred-new", name: "Deploy key" });
    renderDetail(stopped, {
      catalog: workspaceCatalog({ credentials: [credential] }),
    });
    fireEvent.press(screen.getByTestId("access-link"));
    fireEvent.press(screen.getByRole("switch", { name: "Deploy key" }));
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(toast).toHaveBeenLastCalledWith({
      title: "Workspace saved",
      tone: "success",
      message: "Credentials apply the next time it starts.",
    });
  });

  it("applies new credentials of a running workspace right away", async () => {
    const credential = buildCredential({ id: "cred-new", name: "Deploy key" });
    renderDetail(api, {
      catalog: workspaceCatalog({ credentials: [credential] }),
    });
    fireEvent.press(screen.getByTestId("access-link"));
    fireEvent.press(screen.getByRole("switch", { name: "Deploy key" }));
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(toast).toHaveBeenLastCalledWith({
      title: "Workspace saved",
      tone: "success",
      message: undefined,
    });
  });

  it("reports a refused save and keeps the edits", async () => {
    const client = mockClient();
    client.workspaces.update.mockRejectedValueOnce(new Error("Name taken"));
    const { onClose, onChanged } = renderDetail(api, { client });
    fireEvent.changeText(screen.getByLabelText("Name"), "docs");
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(onClose).not.toHaveBeenCalled();
    expect(onChanged).not.toHaveBeenCalled();
    expect(toast).toHaveBeenLastCalledWith({
      title: "Could not save workspace",
      message: "Name taken",
      tone: "error",
    });
    expect(save()).toBeEnabled();
  });

  it("needs a name and an editable workspace to save", () => {
    renderDetail(api);
    fireEvent.changeText(screen.getByLabelText("Name"), "  ");
    expect(save()).toBeDisabled();
    const { rerender } = renderDetail(workspace({ status: "creating" }));
    rerender(workspace({ status: "creating", name: "renamed" }));
    expect(screen.getAllByTestId("workspace-save").at(-1)).toBeDisabled();
  });

  it("follows server changes until edited", () => {
    const { rerender } = renderDetail(api);
    rerender({ ...api, name: "api-server" });
    expect(screen.getByLabelText("Name").props).toMatchObject({
      value: "api-server",
    });
    fireEvent.changeText(screen.getByLabelText("Name"), "mine");
    rerender({ ...api, name: "api-again" });
    expect(screen.getByLabelText("Name").props).toMatchObject({
      value: "mine",
    });
  });

  it("asks before discarding edits", () => {
    const { onClose } = renderDetail(api);
    fireEvent.press(screen.getByRole("button", { name: "Close settings" }));
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.changeText(screen.getByLabelText("Name"), "api-2");
    fireEvent.press(screen.getByRole("button", { name: "Close settings" }));
    const call = present(jest.mocked(Alert.alert).mock.calls.at(-1));
    expect(call.slice(0, 2)).toEqual([
      "Discard changes?",
      "Your changes to this workspace are not saved.",
    ]);
    const discard: AlertButton = present(
      call[2]?.find((button) => button.text === "Discard"),
    );
    discard.onPress?.();
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("runs the quick actions and reloads after the accepted ones", async () => {
    const { client, onChanged, onOpenChat } = renderDetail(docs);
    fireEvent.press(quick("open"));
    expect(onOpenChat).toHaveBeenCalledWith(docs);
    fireEvent.press(quick("start"));
    await settled();
    expect(startWorkspace).toHaveBeenCalledWith(asClient(client), docs);
    expect(onChanged).toHaveBeenCalledTimes(1);

    const running = renderDetail(api, { client });
    fireEvent.press(
      present(screen.getAllByTestId("workspace-header-stop").at(-1)),
    );
    await settled();
    expect(stopWorkspace).toHaveBeenCalledWith(asClient(client), api);
    expect(running.onChanged).not.toHaveBeenCalled();
    fireEvent.press(
      present(screen.getAllByTestId("workspace-header-reset").at(-1)),
    );
    await settled();
    expect(confirmRecreateWorkspace).toHaveBeenCalledWith(
      asClient(client),
      api,
    );
    expect(running.onChanged).toHaveBeenCalledTimes(1);
  });

  it("opens the capture sheet above itself", () => {
    renderDetail(api);
    // The capture sheet lies beside the detail view, which is modal for
    // accessibility, so the queries include hidden elements.
    const hidden = { includeHiddenElements: true };
    expect(screen.queryByLabelText("What changed?", hidden)).toBeNull();
    fireEvent.press(quick("capture"));
    expect(screen.getByLabelText("What changed?", hidden)).toBeTruthy();
  });

  it("removes the workspace after confirmation and reloads", async () => {
    const { client, onClose, onChanged } = renderDetail(api);
    fireEvent.press(screen.getByTestId("remove"));
    await settled();
    expect(confirmRemoveWorkspace).toHaveBeenCalledWith(
      asClient(client),
      api,
      onClose,
    );
    expect(onChanged).toHaveBeenCalledTimes(1);
    jest.mocked(confirmRemoveWorkspace).mockResolvedValueOnce(false);
    fireEvent.press(screen.getByTestId("remove"));
    await settled();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("pushes the plugins and credentials page", () => {
    renderDetail(api);
    fireEvent.press(screen.getByTestId("access-link"));
    expect(screen.getByTestId("workspace-access-page")).toBeTruthy();
  });

  it("pushes the test logins page and loads them there", async () => {
    const { client } = renderDetail(api);
    expect(client.logins.workspace).not.toHaveBeenCalled();
    fireEvent.press(screen.getByTestId("test-logins-link"));
    await settled();
    expect(screen.getByTestId("workspace-test-logins-page")).toBeTruthy();
    expect(client.logins.workspace).toHaveBeenCalledWith(api.id);
    expect(screen.getByText("No test logins")).toBeTruthy();
  });

  it("lets the owner change the sharing and sends only that change", async () => {
    const { client } = renderDetail(api);
    expect(screen.getByText("Only you can see it.")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Chats and tools" }));
    expect(
      screen.getByText(
        "Members can also use its chats, Git, desktop, terminal and files. They work with its credentials and plugins.",
      ),
    ).toBeTruthy();
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(client.workspaces.update).toHaveBeenCalledWith(api.id, {
      name: "api",
      credential_ids: [],
      plugin_ids: [],
      sharing: "use",
    });
  });

  it("lets a member who manages it rename it, but not share or equip it", async () => {
    const managed = {
      ...api,
      access: "manage" as const,
      sharing: "manage" as const,
    };
    const { client } = renderDetail(managed);
    expect(screen.queryByTestId("sharing-level")).toBeNull();
    expect(screen.queryByTestId("access-link")).toBeNull();
    expect(screen.queryByTestId("workspace-header-capture")).toBeNull();
    expect(screen.getByText("Running · Shared by Ada Lovelace")).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText("Name"), "api-shared");
    await actAsync(() => {
      fireEvent.press(save());
    });
    expect(client.workspaces.update).toHaveBeenCalledWith(api.id, {
      name: "api-shared",
    });
  });

  it("shows a member who uses it its status and chat, without settings", () => {
    const { onOpenChat } = renderDetail({
      ...api,
      access: "use",
      sharing: "use",
    });
    expect(screen.queryByTestId("workspace-save")).toBeNull();
    expect(screen.queryByLabelText("Name")).toBeNull();
    expect(screen.queryByTestId("remove")).toBeNull();
    expect(screen.queryByTestId("workspace-header-stop")).toBeNull();
    expect(screen.getByTestId("test-logins-link")).toBeTruthy();
    fireEvent.press(quick("open"));
    expect(onOpenChat).toHaveBeenCalledTimes(1);
  });
});
