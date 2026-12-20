/**
 * Workspaces, a runner, images, a plugin with its credential and a client
 * double shared by the workspace sheet tests.
 */
import type { OpenCuriaClient } from "@opencuria/client/client";
import { buildClient } from "@opencuria/client/client.fixtures";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import type { WorkspaceCatalog } from "./useWorkspaceCatalog";

export const runner = {
  id: "runner-1",
  name: "Office runner",
  status: "online",
  qemu_min_vcpus: 1,
  qemu_max_vcpus: 8,
  qemu_default_vcpus: 2,
  qemu_min_memory_mb: 1024,
  qemu_max_memory_mb: 16384,
  qemu_default_memory_mb: 4096,
  qemu_min_disk_size_gb: 20,
  qemu_max_disk_size_gb: 200,
  qemu_default_disk_size_gb: 50,
};

export const baseImage = {
  id: "version-3",
  line_kind: "captured" as const,
  line_id: "image-1",
  name: "node-dev",
  version: 3,
  message: "",
  status: "ready",
  latest_id: "version-4",
  latest_version: 4,
  update_available: true,
};

export function workspace(overrides: Partial<Workspace>): Workspace {
  return buildWorkspace({
    id: "ws",
    name: "ws",
    runner_id: runner.id,
    created_at: "2026-10-01T00:00:00Z",
    updated_at: "2026-10-01T00:00:00Z",
    qemu_disk_size_gb: 50,
    ...overrides,
  });
}

export const api = workspace({
  id: "ws-api",
  name: "api",
  base_image: baseImage,
});
export const docs = workspace({
  id: "ws-docs",
  name: "docs",
  status: "stopped",
});

export const plugin = {
  id: "plugin-github",
  name: "GitHub",
  slug: "github",
  description: "Issues and pull requests",
  available: true,
  organization_id: null,
  credential_requirements: [
    {
      id: "requirement",
      key: "GITHUB_TOKEN",
      description: "",
      required: true,
      service_id: "service-github",
      service_name: "GitHub token",
      service_slug: "github",
      credential_type: "env",
    },
  ],
};
export const token = {
  id: "credential-github",
  name: "Personal GitHub",
  scope: "personal" as const,
  service_id: "service-github",
  service_name: "GitHub token",
  service_slug: "github",
  credential_type: "env",
  created_by_id: 1,
  oauth_connected: false,
};

export function mockClient() {
  return {
    workspaces: {
      create: jest.fn().mockResolvedValue({ workspace_id: "ws-new" }),
      update: jest.fn().mockResolvedValue({
        name: "api-renamed",
        credential_sync_status: "not_required",
        active_operation: null,
      }),
      stop: jest.fn().mockResolvedValue({}),
      resume: jest.fn().mockResolvedValue({}),
      delete: jest.fn().mockResolvedValue({}),
      recreate: jest.fn().mockResolvedValue({}),
      captureImage: jest.fn().mockResolvedValue({}),
    },
    logins: {
      workspace: jest.fn().mockResolvedValue({ origin: null, files: [] }),
    },
    runners: { list: jest.fn().mockResolvedValue([runner]) },
    plugins: { list: jest.fn().mockResolvedValue([plugin]) },
    credentials: { list: jest.fn().mockResolvedValue([token]) },
    images: {
      listCaptured: jest.fn().mockResolvedValue([
        {
          id: "image-1",
          name: "node-dev",
          status: "active",
          runner_id: runner.id,
          runner_online: true,
          latest_id: "version-4",
          latest_version: 4,
          workspace_count: 1,
          versions: [
            {
              id: "version-4",
              status: "ready",
              version: 4,
              source_runner_id: runner.id,
            },
          ],
        },
      ]),
      listDefinitions: jest.fn().mockResolvedValue([
        {
          id: "def-ubuntu",
          name: "Ubuntu",
          is_active: true,
          status: "active",
        },
      ]),
      listRunnerBuilds: jest.fn().mockResolvedValue([
        {
          id: "build",
          image_definition_id: "def-ubuntu",
          runner_id: runner.id,
          image_instance_id: "instance-ubuntu",
          status: "active",
        },
      ]),
      createWorkspace: jest
        .fn()
        .mockResolvedValue({ workspace_id: "ws-clone" }),
    },
  };
}

const builtClients = new WeakMap<
  ReturnType<typeof mockClient>,
  OpenCuriaClient
>();

/**
 * The double where the code under test takes a client; tests keep the mocks.
 * One typed client per mock set, so a test can compare it and a rerender keeps it.
 */
export function asClient(
  client: ReturnType<typeof mockClient>,
): OpenCuriaClient {
  const built = builtClients.get(client) ?? buildClient(client);
  builtClients.set(client, built);
  return built;
}

/** A loaded catalog of the workspace forms; each test sets what it checks. */
export function workspaceCatalog(
  overrides: Partial<WorkspaceCatalog> = {},
): WorkspaceCatalog {
  return {
    runners: [],
    plugins: [],
    credentials: [],
    capturedImages: [],
    definitions: [],
    buildsByDefinition: {},
    ready: true,
    loading: false,
    error: null,
    imageError: null,
    reload: jest.fn(() => Promise.resolve()),
    ...overrides,
  };
}
