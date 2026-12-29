import { Alert, type AlertButton } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import {
  buildCapturedImage,
  buildImageDefinition,
  buildImageInstance,
  buildListedRunnerBuild,
} from "@opencuria/client/types/images.fixtures";
import { buildRunner } from "@opencuria/client/types/runners.fixtures";
import { showToast } from "../ui/toast";
import { ThemeProvider } from "../ui/theme";
import { present } from "../platform/expectations.fixtures";
import { actAsync } from "../ui/testing.fixtures";
import {
  CreateWorkspaceSheet,
  type CreateWorkspaceSheetProps,
} from "./CreateWorkspaceSheet";
import type { WorkspaceCatalog } from "./useWorkspaceCatalog";
import { asClient, mockClient, workspaceCatalog } from "./workspaces.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("../ui/toast", () => ({
  ...jest.requireActual<typeof import("../ui/toast")>("../ui/toast"),
  showToast: jest.fn(),
}));

const toast = jest.mocked(showToast);

const office = buildRunner({ id: "runner-office", name: "Office" });
const lab = buildRunner({
  id: "runner-lab",
  name: "",
  qemu_default_vcpus: 4,
  qemu_max_vcpus: 4,
});
const ubuntu = buildImageDefinition({ id: "def-ubuntu", name: "Ubuntu" });
const builds = {
  "def-ubuntu": [
    buildListedRunnerBuild({
      id: "build-office",
      image_definition_id: ubuntu.id,
      runner_id: office.id,
      image_instance_id: "instance-office",
    }),
  ],
};
const nodeDev = buildCapturedImage({
  id: "image-node",
  name: "node-dev",
  runner_id: office.id,
  latest_id: "version-2",
  latest_version: 2,
  versions: [
    buildImageInstance({
      id: "version-2",
      status: "ready",
      version: 2,
      source_runner_id: office.id,
    }),
  ],
});

function catalog(overrides: Partial<WorkspaceCatalog> = {}) {
  return workspaceCatalog({
    runners: [office],
    definitions: [ubuntu],
    buildsByDefinition: builds,
    capturedImages: [nodeDev],
    ...overrides,
  });
}

function renderCreate(props: Partial<CreateWorkspaceSheetProps> = {}) {
  const client = mockClient();
  const onClose = jest.fn();
  const onCreated = jest.fn(() => Promise.resolve());
  const tree = render(
    <ThemeProvider>
      <CreateWorkspaceSheet
        visible
        client={asClient(client)}
        catalog={catalog()}
        organizationId="org"
        onClose={onClose}
        onCreated={onCreated}
        {...props}
      />
    </ThemeProvider>,
  );
  return { client, tree, onClose, onCreated };
}

const create = () => screen.getByTestId("workspace-create");

beforeEach(() => {
  toast.mockClear();
  jest.spyOn(Alert, "alert").mockImplementation(() => undefined);
});
afterEach(() => {
  jest.restoreAllMocks();
});

describe("CreateWorkspaceSheet", () => {
  it("renders nothing while hidden", () => {
    expect(renderCreate({ visible: false }).tree.toJSON()).toBeNull();
  });

  it("creates a workspace from an image with its resources and no repositories", async () => {
    const { client, onCreated } = renderCreate();
    expect(create()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Name"), " billing ");
    expect(create()).toBeEnabled();
    // Users clone repositories themselves once the workspace runs.
    expect(screen.queryByLabelText("Repository URL")).toBeNull();
    fireEvent.press(screen.getByRole("button", { name: "Increase CPU" }));
    expect(screen.getByText("Runner: Office")).toBeTruthy();
    await actAsync(() => {
      fireEvent.press(create());
    });
    expect(client.workspaces.create).toHaveBeenCalledWith({
      name: "billing",
      credential_ids: [],
      plugin_ids: [],
      image_id: "instance-office",
      runner_id: office.id,
      qemu_vcpus: 3,
      qemu_memory_mb: 4096,
      qemu_disk_size_gb: 20,
    });
    expect(onCreated).toHaveBeenCalledWith("ws-new");
    expect(toast).toHaveBeenCalledWith({
      title: "Creating workspace",
      message: "Provisioning started. This can take a moment.",
    });
  });

  it("clones a captured image without resources", async () => {
    const { client, onCreated } = renderCreate({
      initialImageValue: "captured:version-2",
    });
    expect(
      screen.getByText(
        "Clones of a captured image keep its runner and resources.",
      ),
    ).toBeTruthy();
    expect(screen.queryByLabelText("Repository URL")).toBeNull();
    expect(screen.queryByText(/^Runner:/)).toBeNull();
    fireEvent.changeText(screen.getByLabelText("Name"), "node-copy");
    await actAsync(() => {
      fireEvent.press(create());
    });
    expect(client.images.createWorkspace).toHaveBeenCalledWith("image-node", {
      name: "node-copy",
      credential_ids: [],
      plugin_ids: [],
    });
    expect(onCreated).toHaveBeenCalledWith("ws-clone");
  });

  it("switches from an organization image to a captured one", async () => {
    const { client } = renderCreate();
    expect(screen.getByText("Runner: Office")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "node-dev · v2" }));
    expect(
      screen.getByText(
        "Clones of a captured image keep its runner and resources.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/^Runner:/)).toBeNull();
    // Choosing the selected image again changes nothing.
    fireEvent.press(screen.getByRole("button", { name: "node-dev · v2" }));
    fireEvent.changeText(screen.getByLabelText("Name"), "node-copy");
    await actAsync(() => {
      fireEvent.press(create());
    });
    expect(client.images.createWorkspace).toHaveBeenCalledWith("image-node", {
      name: "node-copy",
      credential_ids: [],
      plugin_ids: [],
    });
    expect(client.workspaces.create).not.toHaveBeenCalled();
  });

  it("offers a runner picker when several runners have the image", () => {
    renderCreate({
      catalog: catalog({
        runners: [office, lab],
        buildsByDefinition: {
          "def-ubuntu": [
            ...builds["def-ubuntu"],
            buildListedRunnerBuild({
              id: "build-lab",
              image_definition_id: ubuntu.id,
              runner_id: lab.id,
              image_instance_id: "instance-lab",
            }),
          ],
        },
      }),
    });
    fireEvent.press(screen.getByRole("button", { name: "runner-l" }));
    expect(screen.getByText("CPU: 4 vCPUs")).toBeTruthy();
  });

  it("explains missing images and retries a failed load", () => {
    const reload = jest.fn(() => Promise.resolve());
    const { tree } = renderCreate({
      catalog: catalog({
        definitions: [],
        capturedImages: [],
        imageError: "Runners unreachable",
        reload,
      }),
    });
    expect(screen.getByText("Runners unreachable")).toBeTruthy();
    fireEvent.press(screen.getByRole("button", { name: "Retry" }));
    expect(reload).toHaveBeenCalledTimes(1);
    tree.rerender(
      <ThemeProvider>
        <CreateWorkspaceSheet
          visible
          client={asClient(mockClient())}
          catalog={catalog({ definitions: [], capturedImages: [] })}
          organizationId="org"
          onClose={jest.fn()}
          onCreated={jest.fn(() => Promise.resolve())}
        />
      </ThemeProvider>,
    );
    expect(
      screen.getByText(
        "No organization or captured images are available on an online runner.",
      ),
    ).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText("Name"), "x");
    expect(create()).toBeDisabled();
  });

  it("reports a refused creation and stays open", async () => {
    const { client, onCreated } = renderCreate();
    client.workspaces.create.mockRejectedValueOnce(new Error("Quota reached"));
    fireEvent.changeText(screen.getByLabelText("Name"), "billing");
    await actAsync(() => {
      fireEvent.press(create());
    });
    expect(onCreated).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith({
      title: "Could not create workspace",
      message: "Quota reached",
      tone: "error",
    });
    expect(create()).toBeEnabled();
  });

  it("asks before discarding entries and closes an untouched sheet", () => {
    const { onClose } = renderCreate();
    const close = () =>
      present(screen.getAllByRole("button", { name: "Close" }).at(-1));
    fireEvent.press(close());
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(Alert.alert).not.toHaveBeenCalled();
    fireEvent.changeText(screen.getByLabelText("Name"), "x");
    fireEvent.press(close());
    const call = present(jest.mocked(Alert.alert).mock.calls.at(-1));
    expect(call.slice(0, 2)).toEqual([
      "Discard changes?",
      "This workspace is not created yet.",
    ]);
    const discard: AlertButton = present(
      call[2]?.find((button) => button.text === "Discard"),
    );
    discard.onPress?.();
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
