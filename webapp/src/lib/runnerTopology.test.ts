import { describe, expect, it } from 'vitest'
import { buildRunnerTopology, projectRunnerTopology } from './runnerTopology'
import type {
  RunnerStorageGeneration,
  RunnerStorageResource,
  RunnerStorageRuntime,
  RunnerStorageWorkspace,
} from '@opencuria/client/types/runners'
const ws = (id: string): RunnerStorageWorkspace => ({
  id,
  name: `Workspace ${id}`,
  owner_id: 'owner',
  owner_label: 'Owner',
  status: 'ready',
  observed_state: 'unknown',
  base_image_instance_id: 'image',
  pending_base_image_instance_id: null,
  allocated_bytes: null,
  last_activity_at: '2026-10-01',
})
const resource = (
  physical_id: string,
  overrides: Partial<RunnerStorageResource> = {},
): RunnerStorageResource => ({
  physical_id,
  kind: 'disk',
  managed: true,
  state: 'unknown',
  allocated_bytes: 1024,
  logical_bytes: null,
  virtual_bytes: null,
  shared_bytes: null,
  reclaimable_bytes: null,
  aliases: [],
  dependencies: [],
  image_id: null,
  workspace: null,
  provenance: '',
  filesystem_id: null,
  file_identity: null,
  ...overrides,
})
const runtime = (resources: RunnerStorageResource[]): RunnerStorageRuntime => ({
  resources,
  fresh: true,
  snapshot_id: 1,
  collected_at: null,
  received_at: null,
  filesystems: [],
  diagnostics: null,
})
const generation = (overrides: Partial<RunnerStorageGeneration> = {}): RunnerStorageGeneration => ({
  id: 'image',
  name: 'Base image',
  owner_label: 'Owner',

  definition_id: null,
  definition_name: null,
  build_job_id: null,
  generation: 1,
  status: 'ready',
  assignment_status: null,
  runner_ref: 'base-alias',
  size_bytes: null,
  size_source: 'unknown',
  origin_type: 'definition_build',
  revision_id: null,
  is_current: true,
  is_pending: false,
  observed_state: 'unknown',
  dependencies: [ws('a')],
  ...overrides,
})

describe('runner topology', () => {
  it('resolves recursive aliases once, shares dependencies, preserves cycles and dangling evidence', () => {
    const graph = buildRunnerTopology(
      [
        runtime([
          resource('a', { kind: 'workspace', workspace: ws('a'), dependencies: ['overlay'] }),
          resource('b', { kind: 'container', workspace: ws('b'), dependencies: ['overlay'] }),
          resource('overlay', { dependencies: ['base-alias', 'missing'] }),
          resource('/images/base', {
            aliases: ['base-alias'],
            image_id: 'image',
            dependencies: ['overlay'],
            kind: 'image',
          }),
          resource('loose'),
        ]),
      ],
      [generation()],
    )
    expect(graph.nodes).toHaveLength(6)
    expect(graph.edges).toHaveLength(5)
    expect(graph.edges.every((e) => e.kind === 'physical')).toBe(true)
    const base = graph.nodes.find((n) => n.generation)!
    expect(base.label).toBe('Base image')
    expect(graph.nodes.find((n) => n.unresolved)?.unassigned).toBe(false)
    expect(graph.nodes.find((n) => n.label === 'loose')?.unassigned).toBe(true)
    expect(base.generation?.observed_state).toBe('unknown')
  })
})
it('never lets a tombstone take an active physical reference or create domain edges', () => {
  const graph = buildRunnerTopology(
    [runtime([resource('base-alias', { kind: 'image' })])],
    [generation({ id: 'deleted', status: 'deleted', name: 'Deleted image' }), generation()],
  )
  expect(graph.nodes.find((node) => node.resource)?.generation?.id).toBe('image')
  const tombstone = graph.nodes.find((node) => node.generation?.id === 'deleted')!
  expect(tombstone.resource).toBeUndefined()
  expect(graph.edges.some((edge) => edge.from === tombstone.key || edge.to === tombstone.key)).toBe(
    false,
  )
})

describe('collapsed runner topology', () => {
  const key = (kind: string, id: string, type = 'qemu') => JSON.stringify([type, kind, id])
  it('collapses disk, boot seed and orphan owned files without inflating image or capacity', () => {
    const graph = buildRunnerTopology(
      [
        runtime([
          resource('vm', {
            kind: 'workspace',
            workspace: ws('a'),
            state: 'running',
            dependencies: ['disk', 'seed.iso', 'data.qcow2'],
          }),
          resource('disk', {
            allocated_bytes: 10,
            logical_bytes: 20,
            virtual_bytes: 100,
            dependencies: ['base'],
          }),
          resource('seed.iso', {
            kind: 'file',
            allocated_bytes: 2,
            logical_bytes: 50,
            virtual_bytes: 50,
          }),
          resource('data.qcow2', {
            kind: 'disk',
            allocated_bytes: 5,
            logical_bytes: 7,
            virtual_bytes: 30,
          }),
          resource('orphan', { kind: 'file', workspace: ws('a'), allocated_bytes: 3 }),
          resource('base', { kind: 'image', image_id: 'image', allocated_bytes: 500 }),
        ]),
      ],
      [generation()],
    )
    const before = JSON.stringify(graph)
    const projected = projectRunnerTopology(graph)
    expect(JSON.stringify(graph)).toBe(before)
    expect(projected.nodes).toHaveLength(2)
    const workspace = projected.nodes.find((node) => node.workspace)!
    expect(workspace).toMatchObject({
      key: key('workspace', 'a'),
      label: 'Workspace a',
      column: 0,
      resource: { physical_id: 'vm', state: 'running', kind: 'workspace' },
      storage: { allocatedBytes: 20, logicalBytes: 27, virtualBytes: 130, unknownCount: 0 },
    })
    expect(workspace.storage?.resources).toHaveLength(4)
    expect(workspace.resource).toBe(
      graph.nodes.find((node) => node.resource?.physical_id === 'vm')?.resource,
    )
    expect(projected.nodes.find((node) => node.generation)?.resource?.allocated_bytes).toBe(500)
    expect(projected.edges).toEqual([
      { from: key('workspace', 'a'), to: key('generation', 'image'), kind: 'physical' },
    ])
    expect(projected.physicalToPresentation?.get(key('physical', 'disk'))).toBe(workspace.key)
  })
  it('keeps shared, foreign and contradictory owner evidence inspectable', () => {
    const graph = buildRunnerTopology(
      [
        runtime([
          resource('a', {
            kind: 'workspace',
            workspace: ws('a'),
            dependencies: ['shared', 'conflict', 'foreign-shared'],
          }),
          resource('b', { kind: 'workspace', workspace: ws('b'), dependencies: ['shared'] }),
          resource('foreign', {
            kind: 'workspace',
            managed: false,
            dependencies: ['foreign-shared'],
          }),
          resource('shared', { workspace: ws('a'), dependencies: ['child'] }),
          resource('child', { workspace: ws('a') }),
          resource('conflict', { workspace: ws('b') }),
          resource('foreign-shared', { workspace: ws('a') }),
          resource('image-owned', { workspace: ws('a'), image_id: 'other' }),
        ]),
      ],
      [],
    )
    const projected = projectRunnerTopology(graph)
    for (const id of ['shared', 'child', 'conflict', 'foreign-shared', 'image-owned', 'foreign'])
      expect(
        projected.nodes.find((node) => node.key === key('physical', id))?.resource?.physical_id,
      ).toBe(id)
    expect(
      projected.nodes
        .filter((node) => node.storage)
        .every((node) => node.storage?.resources.length === 0),
    ).toBe(true)
  })
  it('never treats disk state as VM state and discloses partial allocated totals', () => {
    const projected = projectRunnerTopology(
      buildRunnerTopology(
        [
          runtime([
            resource('disk', {
              workspace: ws('a'),
              state: 'running',
              allocated_bytes: 10,
              logical_bytes: 20,
              virtual_bytes: 100,
            }),
            resource('unknown', {
              workspace: ws('a'),
              allocated_bytes: null,
              logical_bytes: null,
              virtual_bytes: null,
            }),
          ]),
        ],
        [],
      ),
    )
    expect(projected.nodes[0]).toMatchObject({
      storage: { allocatedBytes: 10, logicalBytes: null, virtualBytes: null, unknownCount: 1 },
    })
    expect(projected.nodes[0]?.resource).toBeUndefined()
    expect(projected.nodes[0]?.workspace?.observed_state).toBe('unknown')
    const empty = projectRunnerTopology(buildRunnerTopology([], [generation()])).nodes.find(
      (node) => node.workspace,
    )
    expect(empty?.storage).toEqual({
      resources: [],
      allocatedBytes: null,
      logicalBytes: null,
      virtualBytes: null,
      unknownCount: 0,
    })
  })
})

it('deduplicates allocated hardlinks while retaining all members and runtime/filesystem scope', () => {
  const projected = projectRunnerTopology(
    buildRunnerTopology(
      [
        runtime([
          resource('one', {
            workspace: ws('a'),
            filesystem_id: 'fs',
            file_identity: 'inode',
            allocated_bytes: null,
          }),
          resource('two', {
            workspace: ws('a'),
            filesystem_id: 'fs',
            file_identity: 'inode',
            allocated_bytes: 10,
          }),
          resource('other-fs', {
            workspace: ws('a'),
            filesystem_id: 'fs2',
            file_identity: 'inode',
            allocated_bytes: 20,
          }),
          resource('no-identity', { workspace: ws('a'), allocated_bytes: 5 }),
          resource('unknown', { workspace: ws('a'), allocated_bytes: null }),
        ]),

      ],
      [],
    ),
  )
  expect(projected.nodes[0]?.storage).toMatchObject({
    allocatedBytes: 35,
    unknownCount: 1,
  })
  expect(projected.nodes[0]?.storage?.resources).toHaveLength(
    5,
  )

})

it('counts same-owner hardlink capacity and file size once, excluding boot ISO capacity', () => {
  const disk = resource('one', {
    workspace: ws('a'),
    filesystem_id: 'fs',
    file_identity: 'inode',
    allocated_bytes: 10,
    logical_bytes: 20,
    virtual_bytes: 100,
  })
  const projected = projectRunnerTopology(
    buildRunnerTopology(
      [
        runtime([
          disk,
          { ...disk, physical_id: 'two' },
          resource('boot.iso', {
            workspace: ws('a'),
            allocated_bytes: 2,
            logical_bytes: 900,
            virtual_bytes: 900,
          }),
        ]),
      ],
      [],
    ),
  )
  expect(projected.nodes[0]?.storage).toMatchObject({
    allocatedBytes: 12,
    logicalBytes: 20,
    virtualBytes: 100,
    unknownCount: 0,
  })
  expect(projected.nodes[0]?.storage?.resources).toHaveLength(3)
})
