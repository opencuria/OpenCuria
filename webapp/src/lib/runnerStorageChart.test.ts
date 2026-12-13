import { describe, expect, it } from 'vitest'
import { buildRunnerStorageChart } from './runnerStorageChart'
import { buildRunnerTopology, projectRunnerTopology } from './runnerTopology'
import type {
  RunnerStorageGeneration,
  RunnerStorageResource,
  RunnerStorageRuntime,
  RunnerStorageWorkspace,
} from '@opencuria/client/types/runners'
import {
  buildStorageGeneration,
  buildStorageRuntime,
} from '@opencuria/client/types/runners.fixtures'
import { present } from '@/components/queries.fixtures'

const workspace = (id = 'ws', pin = 'unlisted'): RunnerStorageWorkspace => ({
  id,
  name: id,
  owner_id: 'owner',
  owner_label: 'Owner',
  status: 'ready',
  observed_state: null,
  last_activity_at: '2026-10-01',
  base_image_instance_id: pin,
  pending_base_image_instance_id: null,
  allocated_bytes: null,
})
const file = (
  physical_id: string,
  allocated_bytes = 100,
  overrides: Partial<RunnerStorageResource> = {},
): RunnerStorageResource => ({
  physical_id,
  kind: 'disk',
  managed: true,
  state: 'present',
  allocated_bytes,
  filesystem_id: 'root',
  file_identity: physical_id,
  logical_bytes: 9000,
  virtual_bytes: 20000,
  shared_bytes: null,
  reclaimable_bytes: null,
  aliases: [],
  dependencies: [],
  image_id: null,
  workspace: null,
  provenance: 'inventory',
  ...overrides,
})
const generation = (
  id = 'base',
  overrides: Partial<RunnerStorageGeneration> = {},
): RunnerStorageGeneration =>
  buildStorageGeneration({
    id,
    name: id,
    owner_label: 'Owner',
    generation: 1,
    status: 'ready',
    runner_ref: id,
    size_bytes: 999999,
    size_source: 'logical',
    origin_type: 'definition_build',
    is_current: true,
    ...overrides,
  })
const filesystem = (
  filesystem_id = 'root',
  capacity_bytes = 1000,
  used_bytes = 700,
  available_bytes = 200,
) => ({
  filesystem_id,
  path: '/',
  capacity_bytes,
  used_bytes,
  available_bytes,
})
const runtime = (
  resources: RunnerStorageResource[],
  overrides: Partial<RunnerStorageRuntime> = {},
): RunnerStorageRuntime =>
  buildStorageRuntime({
    snapshot_id: 1,
    filesystems: [filesystem()],
    resources,
    ...overrides,
  })
function fixture() {
  const ws = workspace()
  return runtime([
    file('base', 100, { kind: 'image', image_id: 'base' }),
    file('vm', 0, { kind: 'workspace', workspace: ws, dependencies: ['overlay', 'seed'] }),
    file('overlay', 200, { workspace: ws, dependencies: ['base'] }),
    file('seed', 50, { kind: 'file', workspace: ws }),
  ])
}
function chart(runtimes: RunnerStorageRuntime[], generations = [generation()]) {
  // Use the actual presentation pipeline, retaining the authoritative resource references.
  const topology = projectRunnerTopology(buildRunnerTopology(runtimes, generations))
  return { topology, result: buildRunnerStorageChart(runtimes, topology) }
}

describe('runner storage accounting', () => {
  it('partitions actual image, overlay and boot blocks; reserved space belongs to Other', () => {
    const scan = fixture()
    const { topology, result } = chart([scan])
    expect(result).toMatchObject({
      capacity: 1000,
      free: 200,
      other: 450,
      filesystemCount: 1,
      unknownCount: 0,
      unavailable: null,
    })
    expect(result.groups).toHaveLength(1)
    expect(present(result.groups[0]).bytes).toBe(350)
    expect(present(result.groups[0]).children.map((child) => child.bytes)).toEqual([100, 250])
    const vm = present(topology.nodes.find((node) => node.workspace?.id === 'ws'))
    expect(present(vm.storage).resources).toContain(scan.resources[2])
    expect(present(present(result.groups[0]).children[1]).node).toBe(vm)
    expect(present(present(result.groups[0]).node).resource).toBe(scan.resources[0])
  })
  it('counts same-owner hardlinks once', () => {
    const scan = fixture()
    scan.resources.push(
      file('alias', 200, {
        file_identity: 'overlay',
        workspace: workspace(),
        dependencies: ['base'],
      }),
    )
    expect(present(chart([scan]).result.groups[0]).bytes).toBe(350)
  })
  it.each(['conflicting', 'unowned'])('keeps %s hardlink aliases in Other', (mode) => {
    const scan = fixture()
    scan.resources.push(
      file('alias', 200, {
        file_identity: 'overlay',
        ...(mode === 'conflicting'
          ? { workspace: workspace('other'), dependencies: ['base'] }
          : {}),
      }),
    )
    const { result } = chart([scan])
    expect(result.unavailable).toBeNull()
    expect(present(result.groups[0]).bytes).toBe(150)
    expect(result.other).toBe(650)
  })
  it('deduplicates root filesystem identities, not coincidentally equal counters', () => {
    const scan = fixture()
    scan.filesystems.push({ ...filesystem(), path: '/images' })
    expect(chart([scan]).result.capacity).toBe(1000)
    present(scan.filesystems[1]).filesystem_id = 'second'
    expect(chart([scan]).result).toMatchObject({
      capacity: 2000,
      free: 400,
      filesystemCount: 2,
      other: 1250,
    })
  })
  it('does not replace an unresolved physical backing with a logical base pin', () => {
    const scan = fixture()
    present(scan.resources[1]).workspace = workspace('ws', 'base')
    present(scan.resources[2]).dependencies = ['missing-backing']
    const { topology, result } = chart([scan])
    expect(topology.nodes.some((node) => node.unresolved)).toBe(true)
    expect(result).toMatchObject({ other: 700, unavailable: null })
    expect(present(result.groups[0]).bytes).toBe(100)
    expect(present(result.groups[0]).children.some((child) => child.node?.workspace)).toBe(false)
  })
  it('retains measured zero image and workspace allocations without calling them unknown', () => {
    const scan = fixture()
    for (const resource of scan.resources) resource.allocated_bytes = 0
    const { result } = chart([scan])
    expect(result).toMatchObject({ unknownCount: 0, other: 800, unavailable: null })
    expect(result.groups).toHaveLength(1)
    expect(result.groups[0]).toMatchObject({
      bytes: 0,
      children: [
        { bytes: 0, unknown: false },
        { bytes: 0, unknown: false },
      ],
    })
  })
  it('uses the nearest physical image, not its transitive ancestor', () => {
    const scan = fixture()
    present(scan.resources[0]).dependencies = ['ancestor']
    scan.resources.push(file('ancestor', 70, { kind: 'image', image_id: 'ancestor' }))
    const { result } = chart([scan], [generation(), generation('ancestor')])
    expect(result.groups.map((group) => [group.label, group.bytes])).toEqual([
      ['base', 350],
      ['ancestor', 70],
    ])
  })
  it('uses an explicit logical base pin when physical evidence is absent, not usage edges', () => {
    const scan = fixture()
    present(scan.resources[2]).dependencies = []
    const gen = generation('base', { dependencies: [workspace()] })
    expect(present(chart([scan], [gen]).result.groups[0]).bytes).toBe(100)
    present(scan.resources[1]).workspace = workspace('ws', 'base')
    expect(present(chart([scan], [gen]).result.groups[0]).bytes).toBe(350)
  })
  it('terminates cyclic storage paths and leaves shared workspace files unassigned', () => {
    const scan = fixture()
    present(scan.resources[2]).dependencies.push('cycle')
    scan.resources.push(file('cycle', 20, { dependencies: ['overlay'], workspace: workspace() }))
    expect(present(chart([scan]).result.groups[0]).bytes).toBe(370)
    scan.resources.push(
      file('other-vm', 0, {
        kind: 'workspace',
        workspace: workspace('other'),
        dependencies: ['overlay'],
      }),
    )
    expect(present(chart([scan]).result.groups[0]).bytes).toBe(150)
  })
  it('reports partial unknown allocations without inventing image sizes or attributing orphans', () => {
    const scan = fixture()
    present(scan.resources[0]).allocated_bytes = null
    scan.resources.push(file('orphan', 40), file('unknown', 0, { allocated_bytes: null }))
    const { result } = chart([scan])
    expect(result).toMatchObject({ unknownCount: 2, other: 550, unavailable: null })
    expect(present(result.groups[0]).bytes).toBe(250)
    const absent = chart([runtime([])], [generation()]).result
    expect(absent).toMatchObject({ unknownCount: 1, other: 800, unavailable: null })
    expect(absent.groups).toHaveLength(1)
    expect(absent.groups[0]).toMatchObject({ bytes: 0, children: [{ bytes: 0, unknown: true }] })
  })
  it.each(['filesystem', 'file_identity', 'filesystem_id'] as const)(
    'requires %s identity rather than guessing from paths',
    (field) => {
      const scan = fixture()
      if (field === 'filesystem') scan.filesystems = [{ ...filesystem(), filesystem_id: null }]
      else
        scan.resources = scan.resources.map((resource, index) =>
          index ? resource : { ...resource, [field]: null },
        )
      expect(chart([scan]).result.unavailable).toMatch(/Refresh inventory/)
    },
  )
  it('requires filesystem measurements and rejects unknown filesystem references', () => {
    const scan = fixture()
    scan.filesystems = []
    expect(chart([scan]).result.unavailable).toMatch(/Filesystem measurements unavailable/)
    scan.filesystems = [filesystem()]
    present(scan.resources[0]).filesystem_id = 'missing'
    expect(chart([scan]).result.unavailable).toMatch(/filesystem is missing/)
  })
})
