import { act, fireEvent, screen, waitFor } from "@testing-library/react-native";
import type {
  CapturedImage,
  ImageDefinition,
} from "@opencuria/client/types/images";
import type { Runner, RunnerStorage } from "@opencuria/client/types/runners";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { ResourceStore } from "../../resources";
import { mockClient, pushedChoice, renderSettingsPage } from "../../testUtils";
import { CapturedImagePage } from "./CapturedImagePage";
import { CapturedImagesPage } from "./CapturedImagesPage";
import { ImageDefinitionEditorPage } from "./ImageDefinitionEditorPage";
import { ImageDefinitionPage } from "./ImageDefinitionPage";
import { NewRunnerPage, RunnerTokenPage } from "./NewRunnerPage";
import { RunnerPage } from "./RunnerPage";
import { RunnersPage } from "./RunnersPage";
import {
  buildCapturedImage,
  buildImageDefinition,
  buildImageInstance,
  buildListedRunnerBuild,
  buildRunnerBuild,
} from "@opencuria/client/types/images.fixtures";
import {
  buildDeletionRequest,
  buildRunner,
  buildRunnerStorage,
  buildRunnerSystemMetrics,
  buildStorageGeneration,
} from "@opencuria/client/types/runners.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";

type Fixtures = typeof import("../../../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest
    .requireActual<Fixtures>("../../../ui/testing.fixtures")
    .lucideIconsHidden(),
);
jest.mock("react-native-safe-area-context", () =>
  jest
    .requireActual<Fixtures>("../../../ui/testing.fixtures")
    .noSafeAreaInsets(),
);
jest.mock("expo-clipboard", () =>
  jest.requireActual<Fixtures>("../../../ui/testing.fixtures").expoClipboard(),
);

const runner: Runner = buildRunner({
  id: "r1",
  name: "Office",
  qemu_min_disk_size_gb: 20,
  qemu_default_disk_size_gb: 50,
  qemu_max_active_disk_size_gb: 500,
  connected_at: new Date().toISOString(),
});

const image: CapturedImage = buildCapturedImage({
  id: "img",
  name: "node-dev",
  runner_id: "r1",
  latest_id: "v2",
  latest_version: 2,
  workspace_count: 1,
  total_size_bytes: 3 * 1024 ** 3,
  versions: [
    buildImageInstance({
      id: "v2",
      name: "node-dev",
      status: "ready",
      version: 2,
      is_latest: true,
      retention: "latest",
      message: "Installed Playwright",
      created_at: "2026-11-01T00:00:00Z",
      source_runner_id: "r1",
    }),
    buildImageInstance({
      id: "v1",
      name: "node-dev",
      status: "ready",
      version: 1,
      retention: "expires_when_unused",
      created_at: "2026-10-01T00:00:00Z",
      workspace_count: 1,
    }),
  ],
});

function workspace(overrides: Partial<Workspace>): Workspace {
  return buildWorkspace({
    id: "w1",
    name: "api",
    runner_id: "r1",
    created_at: "",
    updated_at: "",
    ...overrides,
  });
}

describe("captured images", () => {
  it("captures a capturable workspace in the existing sheet", async () => {
    const { navigation } = renderSettingsPage(<CapturedImagesPage />, {
      client: mockClient({
        images: { listCaptured: jest.fn(() => Promise.resolve([image])) },
      }),
      environment: {
        workspaces: [
          workspace({}),
          workspace({
            id: "w2",
            name: "busy",
            active_operation: "capturing_image",
          }),
        ],
      },
    });
    expect(
      await screen.findByRole("button", {
        name: "node-dev, v2 · 2 versions · 3.0 GiB · used by 1 workspace",
      }),
    ).toBeTruthy();
    fireEvent.press(screen.getByTestId("capture-image"));
    const choice = pushedChoice(navigation);
    expect(choice.groups[0]?.options.map((option) => option.label)).toEqual([
      "api",
    ]);
    act(() => {
      choice.onSelect("w1");
    });
    expect(navigation.present).toHaveBeenCalledTimes(1);
  });

  it("deletes older versions and the image through the deletion page", async () => {
    const { navigation } = renderSettingsPage(
      <CapturedImagePage imageId="img" />,
      {
        client: mockClient({
          images: { listCaptured: jest.fn(() => Promise.resolve([image])) },
        }),
      },
    );
    expect(await screen.findByText("v2 · Latest")).toBeTruthy();
    // Usage is a count; which workspaces use a version stays private.
    expect(screen.getByText(/Used by 1 workspace/)).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Actions for v2 · Latest" }),
    ).toBeNull();
    fireEvent.press(
      screen.getByRole("button", {
        name: "Actions for v1 · Removed when unused",
      }),
    );
    fireEvent.press(screen.getByRole("button", { name: "Delete v1" }));
    expect(navigation.push).toHaveBeenCalledWith(
      "deletion:image:v1:node-dev%20%C2%B7%20v1",
    );
    fireEvent.press(screen.getByRole("button", { name: "Delete image" }));
    expect(navigation.push).toHaveBeenLastCalledWith(
      "deletion:captured_image:img:node-dev",
    );
    fireEvent.press(screen.getByRole("button", { name: "New workspace" }));
    expect(navigation.present).toHaveBeenCalled();
  });
});

describe("image definitions", () => {
  const definition: ImageDefinition = buildImageDefinition({
    id: "d1",
    name: "Python",
    base_distro: "ubuntu:22.04",
    packages: ["python3"],
    env_vars: { LANG: "C.UTF-8" },
  });
  const listedBuild = buildListedRunnerBuild({
    id: "b1",
    image_definition_id: "d1",
    runner_id: "r1",
    status: "active",
    current_generation_id: "g2",
    versions: [],
  });
  const build = buildRunnerBuild({
    id: "b1",
    image_definition_id: "d1",
    runner_id: "r1",
    status: "active",
    current_generation_id: "g2",
  });

  function definitionClient(
    overrides: Partial<
      Pick<
        OpenCuriaClient["images"],
        "updateRunnerBuild" | "createRunnerBuild" | "duplicateDefinition"
      >
    > = {},
  ) {
    return mockClient({
      images: {
        listDefinitions: jest.fn(() => Promise.resolve([definition])),
        listRunnerBuilds: jest.fn(() => Promise.resolve([listedBuild])),
        updateRunnerBuild:
          overrides.updateRunnerBuild ?? jest.fn(() => Promise.resolve(build)),
        createRunnerBuild:
          overrides.createRunnerBuild ?? jest.fn(() => Promise.resolve(build)),
        duplicateDefinition:
          overrides.duplicateDefinition ??
          jest.fn(() => Promise.resolve({ ...definition, id: "d2" })),
      },
      runners: {
        list: jest.fn(() =>
          Promise.resolve([
            runner,
            buildRunner({
              ...runner,
              id: "r2",
              name: "Lab",
              status: "offline",
            }),
          ]),
        ),
      },
    });
  }

  it("offers lifecycle actions per runner to admins", async () => {
    const updateRunnerBuild = jest.fn(() => Promise.resolve(build));
    const createRunnerBuild = jest.fn(() => Promise.resolve(build));
    const { navigation } = renderSettingsPage(
      <ImageDefinitionPage definitionId="d1" />,
      {
        client: definitionClient({ updateRunnerBuild, createRunnerBuild }),
      },
    );
    fireEvent.press(await screen.findByTestId("r1-deactivate"));
    await waitFor(() => {
      expect(updateRunnerBuild).toHaveBeenCalledWith("d1", "r1", {
        action: "deactivate",
      });
    });
    fireEvent.press(screen.getByTestId("r1-rebuild"));
    expect(navigation.push).toHaveBeenCalledWith(
      "image-definition-rebuild:d1:r1",
    );
    fireEvent.press(screen.getByTestId("r2-build"));
    await waitFor(() => {
      expect(createRunnerBuild).toHaveBeenCalledWith("d1", {
        runner_id: "r2",
        activate: true,
      });
    });
    fireEvent.press(screen.getByTestId("r1-remove"));
    expect(navigation.push).toHaveBeenLastCalledWith(
      "deletion:assignment:b1:Python%20on%20Office",
    );
    fireEvent.press(screen.getByRole("button", { name: "Delete definition" }));
    expect(navigation.push).toHaveBeenLastCalledWith(
      "deletion:definition:d1:Python",
    );
  });

  it("hides definition mutations from members", async () => {
    renderSettingsPage(<ImageDefinitionPage definitionId="d1" />, {
      admin: false,
      client: definitionClient(),
    });
    expect(await screen.findByText("Status: Ready")).toBeTruthy();
    expect(screen.queryByTestId("r1-deactivate")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "More for Python" }),
    ).toBeNull();
    expect(screen.queryByTestId("delete-image-definition")).toBeNull();
  });

  it("validates environment lines and creates a definition", async () => {
    const createDefinition = jest.fn(() =>
      Promise.resolve({ ...definition, id: "d3" }),
    );
    const { navigation } = renderSettingsPage(
      <ImageDefinitionEditorPage definitionId={null} />,
      {
        client: mockClient({
          images: {
            listDefinitions: jest.fn(() => Promise.resolve([])),
            createDefinition,
          },
        }),
      },
    );
    fireEvent.changeText(screen.getByLabelText("Name"), "Node");
    fireEvent.changeText(
      screen.getByLabelText("Baked environment variables"),
      "=broken",
    );
    expect(
      screen.getByText("Each environment line needs a KEY before its “=”."),
    ).toBeTruthy();
    expect(screen.getByTestId("save-image-definition")).toBeDisabled();
    fireEvent.changeText(
      screen.getByLabelText("Baked environment variables"),
      "NODE_ENV=production",
    );
    fireEvent.changeText(
      screen.getByLabelText("Pre-installed packages"),
      "nodejs, , git",
    );
    fireEvent.press(screen.getByTestId("save-image-definition"));
    await waitFor(() => {
      expect(createDefinition).toHaveBeenCalledWith({
        name: "Node",
        description: "",
        base_distro: "ubuntu:22.04",
        packages: ["nodejs", "git"],
        env_vars: { NODE_ENV: "production" },
        custom_init_script: "",
      });
    });
    expect(navigation.replace).toHaveBeenCalledWith("image-definition:d3");
  });
});

describe("runners", () => {
  const storage: RunnerStorage = buildRunnerStorage({
    runner_id: "r1",
    latest_snapshot_id: 3,
    generations: [
      buildStorageGeneration({
        id: "g2",
        name: "Python",
        definition_id: "d1",
        definition_name: "Python",
        build_job_id: "b1",
        generation: 2,
        status: "ready",
        assignment_status: "active",
        size_bytes: 1024 ** 3,
        size_source: "measured",
        is_current: true,
      }),
    ],
    activities: [
      {
        id: "del-1",
        kind: "deletion",
        title: "Deletion waiting",
        target_name: "node-dev v1",
        state: "attention",
        outcome: "",
        summary: "Waiting for 1 workspace",
        diagnostic: "",
        operation_ids: ["op-1"],
        created_at: new Date().toISOString(),
      },
    ],
  });

  it("lists runners with their connection and opens one", async () => {
    const offline = {
      ...runner,
      id: "r2",
      name: "Lab",
      status: "offline" as const,
      connected_at: null,
      disconnected_at: null,
    };
    const { navigation } = renderSettingsPage(<RunnersPage />, {
      client: mockClient({
        runners: {
          list: jest.fn(() => Promise.resolve([runner, offline])),
          latestMetrics: jest.fn(() => Promise.resolve(null)),
        },
      }),
    });
    fireEvent.press(
      await screen.findByRole("button", { name: /^Office, Online · / }),
    );
    expect(navigation.push).toHaveBeenCalledWith("runner:r1");
    expect(
      screen.getByRole("button", { name: "Lab, Never connected" }),
    ).toBeTruthy();
  });

  it("rebuilds the current generation and cancels a pending deletion", async () => {
    const updateRunnerBuild = jest.fn(() =>
      Promise.resolve(buildRunnerBuild()),
    );
    const cancel = jest.fn(() => Promise.resolve(buildDeletionRequest()));
    const { navigation } = renderSettingsPage(<RunnerPage runnerId="r1" />, {
      client: mockClient({
        runners: {
          list: jest.fn(() => Promise.resolve([runner])),
          latestMetrics: jest.fn(() =>
            Promise.resolve(
              buildRunnerSystemMetrics({
                runner_id: "r1",
                timestamp: new Date().toISOString(),
                cpu_usage_percent: 95,
                ram_used_bytes: 1,
                ram_total_bytes: 4,
                disk_used_bytes: 1,
                disk_total_bytes: 2,
              }),
            ),
          ),
          storage: jest.fn(() => Promise.resolve(storage)),
        },
        images: { updateRunnerBuild },
        deletions: { cancel },
      }),
    });
    fireEvent.press(
      await screen.findByRole("button", {
        name: "Actions for Python · v2",
      }),
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Build new generation" }),
    );
    await waitFor(() => {
      expect(updateRunnerBuild).toHaveBeenCalledWith("d1", "r1", {
        action: "rebuild",
      });
    });
    fireEvent.press(
      screen.getByRole("button", {
        name: "Actions for node-dev v1 · Deletion waiting",
      }),
    );
    fireEvent.press(screen.getByRole("button", { name: "Cancel request" }));
    await waitFor(() => {
      expect(cancel).toHaveBeenCalledWith("del-1");
    });
    fireEvent.press(
      screen.getByRole("button", {
        name: "Actions for node-dev v1 · Deletion waiting",
      }),
    );
    fireEvent.press(screen.getByRole("button", { name: "Check status" }));
    expect(navigation.push).toHaveBeenCalledWith("runner-operation:op-1");
  });

  it("registers a runner and shows its token once", async () => {
    const resources = new ResourceStore();
    const create = jest.fn(() =>
      Promise.resolve({
        id: "r9",
        name: "lab",
        api_token: "tok_123",
        control_plane_version: "1.0.0",
      }),
    );
    const client = mockClient({
      runners: { list: jest.fn(() => Promise.resolve([])), create },
    });
    const { navigation, unmount } = renderSettingsPage(<NewRunnerPage />, {
      client,
      environment: { resources },
    });
    fireEvent.changeText(screen.getByLabelText("Name (optional)"), "lab");
    fireEvent.press(screen.getByTestId("create-runner"));
    await waitFor(() => {
      expect(create).toHaveBeenCalledWith({ name: "lab" });
    });
    expect(navigation.replace).toHaveBeenCalledWith("runner-token:r9");
    unmount();
    renderSettingsPage(<RunnerTokenPage runnerId="r9" />, {
      client,
      environment: { resources },
    });
    expect(screen.getByText("API token: tok_123")).toBeTruthy();
  });
});
