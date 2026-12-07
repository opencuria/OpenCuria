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

jest.mock("lucide-react-native", () =>
  jest
    .requireActual<
      typeof import("../ui/testing.fixtures")
    >("../ui/testing.fixtures")
    .lucideIconsHidden(),
);
jest.mock("react-native-safe-area-context", () =>
  jest
    .requireActual<
      typeof import("../ui/testing.fixtures")
    >("../ui/testing.fixtures")
    .noSafeAreaInsets(),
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

  it("creates a workspace from an image with repositories and resources", async () => {
    const { client, onCreated } = renderCreate();
    expect(create()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Name"), " billing ");
    expect(create()).toBeEnabled();
    fireEvent.changeText(
      screen.getByLabelText("Repository URL"),
      "https://github.com/acme/billing.git",
    );
    fireEvent.press(screen.getByRole("button", { name: "Add repository" }));
    expect(screen.getByText("billing")).toBeTruthy();
    // A typed but not yet added repository goes along too.
    fireEvent.changeText(
      screen.getByLabelText("Repository URL"),
      "https://github.com/acme/docs/",
    );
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
      repos: [
        "https://github.com/acme/billing.git",
        "https://github.com/acme/docs/",
      ],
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

  it("adds a repository once and removes it again", () => {
    renderCreate();
    const input = () => screen.getByLabelText("Repository URL");
    expect(
      screen.getByRole("button", { name: "Add repository" }),
    ).toBeDisabled();
    fireEvent.changeText(input(), "https://github.com/acme/api");
    fireEvent(input(), "submitEditing");
    fireEvent.changeText(input(), "https://github.com/acme/api");
    fireEvent(input(), "submitEditing");
    expect(screen.getAllByText("api")).toHaveLength(1);
    expect(input().props).toMatchObject({
      value: "https://github.com/acme/api",
    });
    fireEvent.press(screen.getByRole("button", { name: "Actions for api" }));
    fireEvent.press(screen.getByRole("button", { name: "Remove" }));
    expect(screen.queryByText("https://github.com/acme/api")).toBeNull();
  });

  it("clones a captured image without repositories or resources", async () => {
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
    fireEvent.changeText(screen.getByLabelText("Repository URL"), "x");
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
