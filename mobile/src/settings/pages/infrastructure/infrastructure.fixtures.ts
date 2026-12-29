/** Runners, images and image definitions shared by the infrastructure page tests. */
import type {
  CapturedImage,
  ImageDefinition,
} from "@opencuria/client/types/images";
import type { Runner, RunnerStorage } from "@opencuria/client/types/runners";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { mockClient } from "../../testUtils";
import {
  buildCapturedImage,
  buildImageDefinition,
  buildImageInstance,
  buildListedRunnerBuild,
  buildRunnerBuild,
} from "@opencuria/client/types/images.fixtures";
import {
  buildRunner,
  buildRunnerStorage,
  buildStorageGeneration,
} from "@opencuria/client/types/runners.fixtures";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";

export const runner: Runner = buildRunner({
  id: "r1",
  name: "Office",
  qemu_min_disk_size_gb: 20,
  qemu_default_disk_size_gb: 50,
  qemu_max_active_disk_size_gb: 500,
  connected_at: new Date().toISOString(),
});

/** The runner as its admins see it: on 1.4 with 1.5 to be had. */
export function updatable(
  update: Partial<NonNullable<Runner["update"]>> = {},
  overrides: Partial<Runner> = {},
): Runner {
  return buildRunner({
    ...runner,
    version: "1.4",
    update: {
      available: "1.5",
      state: "",
      target: null,
      reason: null,
      too_old: false,
      can_update: true,
      auto_update: false,
      ...update,
    },
    ...overrides,
  });
}

/** A runner of no organization: it serves all, instance admins manage it. */
export const instanceRunner: Runner = buildRunner({
  ...runner,
  id: "r3",
  name: "Shared",
  organization_id: null,
});

export const image: CapturedImage = buildCapturedImage({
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

export function workspace(overrides: Partial<Workspace>): Workspace {
  return buildWorkspace({
    id: "w1",
    name: "api",
    runner_id: "r1",
    created_at: "",
    updated_at: "",
    ...overrides,
  });
}

export const definition: ImageDefinition = buildImageDefinition({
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

export const build = buildRunnerBuild({
  id: "b1",
  image_definition_id: "d1",
  runner_id: "r1",
  status: "active",
  current_generation_id: "g2",
});

export function definitionClient(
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
          instanceRunner,
        ]),
      ),
    },
  });
}

export const storage: RunnerStorage = buildRunnerStorage({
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
