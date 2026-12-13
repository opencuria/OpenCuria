import { sharedWorkspaceLabel } from '@opencuria/chat-core/imageVersions'
import type {
  RunnerStorageGeneration,
  RunnerStorageResource,
  RunnerStorageRuntime,
  RunnerStorageWorkspace,
} from '@opencuria/client/types/runners'

interface TopologyStorage {
  resources: RunnerStorageResource[]
  allocatedBytes: number | null
  logicalBytes: number | null
  virtualBytes: number | null
  unknownCount: number
}

export interface RunnerTopologyNode {
  key: string
  label: string
  column: number
  storage?: TopologyStorage
  resource?: RunnerStorageResource
  generation?: RunnerStorageGeneration
  workspace?: RunnerStorageWorkspace | undefined
  unresolved?: boolean
  unassigned?: boolean
}
export interface RunnerTopologyEdge {
  from: string
  to: string
  kind: 'physical' | 'usage'
}
export interface RunnerTopology {
  physicalToPresentation?: Map<string, string>
  nodes: RunnerTopologyNode[]
  edges: RunnerTopologyEdge[]
}

type NonEmpty<T> = [T, ...T[]]
type ResourceNode = RunnerTopologyNode & { resource: RunnerStorageResource }
type WorkspaceNode = RunnerTopologyNode & { storage: TopologyStorage }
type StorageMetric = 'allocated_bytes' | 'logical_bytes' | 'virtual_bytes'

const UUID_PATTERN = /([0-9a-f]{8}-[0-9a-f-]{27})(?:\.|$)/i
const DISK_PATTERN = /\.(qcow2|img|raw|vhdx?|iso)$/i
const BOOT_SEED_PATTERN = /(?:cloud[-_]?init|seed).*\.iso$/i
const ISO_PATTERN = /\.iso$/i
/** Workspace-exclusive resources that collapse into their workspace node. */
const COLLAPSIBLE_KINDS = new Set(['workspace', 'disk', 'file'])
const CAPACITY_KINDS = new Set(['disk', 'volume'])

const keyFor = (kind: string, id: string) => JSON.stringify(['qemu', kind, id])

/** The part after the last `/` (empty for a trailing slash). */
function lastSegment(path: string): string {
  return path.slice(path.lastIndexOf('/') + 1)
}

function shortLabel(ref: string): string {
  const basename = lastSegment(ref.replace(/\/$/, '')) || ref
  const uuid = UUID_PATTERN.exec(basename)?.[1]
  if (!uuid) return basename.slice(0, 48)
  return DISK_PATTERN.test(basename)
    ? `Disk ${uuid.slice(0, 8)}`
    : `Unlinked workspace ${uuid.slice(0, 8)}`
}

function isNumber(value: number | null | undefined): value is number {
  return value != null
}

function appendTo<V>(map: Map<string, V[]>, key: string, values: V[]): void {
  map.set(key, [...(map.get(key) ?? []), ...values])
}

function byLabelThenKey(a: RunnerTopologyNode, b: RunnerTopologyNode): number {
  return a.label.localeCompare(b.label) || a.key.localeCompare(b.key)
}

/** Every key reachable from `seeds` through `next`, seeds included. */
export function walk(
  seeds: Iterable<string>,
  next: (key: string) => Iterable<string>,
): Set<string> {
  const visited = new Set(seeds)
  const pending = [...visited]
  for (let key = pending.pop(); key !== undefined; key = pending.pop()) {
    for (const following of next(key)) {
      if (visited.has(following)) continue
      visited.add(following)
      pending.push(following)
    }
  }
  return visited
}

/** Edges without duplicates (same ends and kind), in insertion order. */
class EdgeList {
  readonly edges: RunnerTopologyEdge[] = []
  private readonly keys = new Set<string>()

  connect(from: string, to: string, kind: RunnerTopologyEdge['kind']): void {
    const key = JSON.stringify([from, to, kind])
    if (this.keys.has(key)) return
    this.keys.add(key)
    this.edges.push({ from, to, kind })
  }
}

/** Traverse each direction separately: siblings sharing an image are not a selected path. */
export function topologyPath(keys: Iterable<string>, edges: RunnerTopologyEdge[]): Set<string> {
  const seeds = [...keys]
  const downstream = walk(seeds, (key) =>
    edges.filter((edge) => edge.from === key).map((edge) => edge.to),
  )
  const upstream = walk(seeds, (key) =>
    edges.filter((edge) => edge.to === key).map((edge) => edge.from),
  )
  return new Set([...downstream, ...upstream])
}

/** Every node linked to a workspace or generation is assigned. */
function markUnassigned(nodes: RunnerTopologyNode[], edges: RunnerTopologyEdge[]): void {
  const linked = topologyPath(
    nodes
      .filter((node) => node.workspace !== undefined || node.generation !== undefined)
      .map((node) => node.key),
    edges,
  )
  for (const node of nodes) node.unassigned = !linked.has(node.key)
}

// -- evidence graph -------------------------------------------------------------

function hasResource(node: RunnerTopologyNode): node is ResourceNode {
  return node.resource !== undefined
}

function resourceColumn(resource: RunnerStorageResource): number {
  if (resource.kind === 'workspace') return 0
  if (resource.kind === 'image') return 2
  return resource.image_id && !resource.workspace && !resource.dependencies.length ? 2 : 1
}

function workspaceFileLabel(resource: RunnerStorageResource): string {
  if (BOOT_SEED_PATTERN.test(lastSegment(resource.physical_id))) return 'Boot seed'
  return resource.kind === 'file' ? 'Workspace file' : 'Workspace disk'
}

function resourceLabel(resource: RunnerStorageResource, column: number): string {
  if (!resource.workspace) return shortLabel(resource.physical_id)
  const owner = sharedWorkspaceLabel(resource.workspace)
  return column === 1 ? `${owner} · ${workspaceFileLabel(resource)}` : owner
}

function resourceNode(resource: RunnerStorageResource): ResourceNode {
  const column = resourceColumn(resource)
  return {
    key: keyFor('physical', resource.physical_id),
    label: resourceLabel(resource, column),
    column,
    resource,
    workspace: resource.workspace ?? undefined,
  }
}

/** One node per physical resource of a runtime, looked up by physical ID. */
function addResourceNodes(
  resources: RunnerStorageResource[],
  nodes: RunnerTopologyNode[],
): Map<string, RunnerTopologyNode> {
  const lookup = new Map<string, RunnerTopologyNode>()
  for (const resource of resources) {
    if (lookup.has(resource.physical_id)) continue
    const node = resourceNode(resource)
    nodes.push(node)
    lookup.set(resource.physical_id, node)
  }
  return lookup
}

/** Exact physical IDs win over aliases; ambiguous aliases are not evidence of a join. */
function addAliases(lookup: Map<string, RunnerTopologyNode>): void {
  const aliases = new Map<string, RunnerTopologyNode | null>()
  for (const node of lookup.values()) {
    for (const alias of node.resource?.aliases ?? []) {
      aliases.set(alias, aliases.has(alias) && aliases.get(alias) !== node ? null : node)
    }
  }
  for (const [alias, node] of aliases) if (node && !lookup.has(alias)) lookup.set(alias, node)
}

function unresolvedNode(
  dependency: string,
  nodes: RunnerTopologyNode[],
  lookup: Map<string, RunnerTopologyNode>,
): RunnerTopologyNode {
  const node = {
    key: keyFor('physical', dependency),
    label: `Unresolved · ${shortLabel(dependency)}`,
    column: 1,
    unresolved: true,
  }
  lookup.set(dependency, node)
  nodes.push(node)
  return node
}

function connectDependencies(
  nodes: RunnerTopologyNode[],
  lookup: Map<string, RunnerTopologyNode>,
  edges: EdgeList,
): void {
  for (const node of nodes.filter(hasResource)) {
    for (const dependency of node.resource.dependencies) {
      const target = lookup.get(dependency) ?? unresolvedNode(dependency, nodes, lookup)
      edges.connect(node.key, target.key, 'physical')
    }
  }
}

function isImageOf(
  resource: RunnerStorageResource | undefined,
  generation: RunnerStorageGeneration,
): boolean {
  return resource?.kind === 'image' && (!resource.image_id || resource.image_id === generation.id)
}

/** The node a generation stands for: its image file, else its runner reference. */
function generationTarget(
  nodes: RunnerTopologyNode[],
  lookup: Map<string, RunnerTopologyNode>,
  generation: RunnerStorageGeneration,
): RunnerTopologyNode | undefined {
  const image = nodes.find(
    (node) =>
      hasResource(node) &&
      node.resource.kind !== 'workspace' &&
      node.resource.image_id === generation.id,
  )
  if (image) return image
  const reference = lookup.get(generation.runner_ref)
  return isImageOf(reference?.resource, generation) ? reference : undefined
}

function attachGenerations(
  nodes: RunnerTopologyNode[],
  lookup: Map<string, RunnerTopologyNode>,
  generations: RunnerStorageGeneration[],
): void {
  for (const generation of generations) {
    if (generation.status === 'deleted') continue
    const target = generationTarget(nodes, lookup, generation)
    if (!target || target.generation) continue
    target.generation = generation
    target.label = generation.name
    target.column = 2
  }
}

function generationNodes(
  nodes: RunnerTopologyNode[],
  generation: RunnerStorageGeneration,
): NonEmpty<RunnerTopologyNode> {
  const [first, ...rest] = nodes.filter((node) => node.generation?.id === generation.id)
  if (first) return [first, ...rest]
  const node = {
    key: keyFor('generation', generation.id),
    label: generation.name,
    column: 2,
    generation,
  }
  nodes.push(node)
  return [node]
}

function workspaceConsumers(
  nodes: RunnerTopologyNode[],
  workspace: RunnerStorageWorkspace,
): NonEmpty<RunnerTopologyNode> {
  const [first, ...rest] = nodes.filter((node) => node.workspace?.id === workspace.id)
  if (first) return [first, ...rest]
  const node = {
    key: keyFor('workspace', workspace.id),
    label: sharedWorkspaceLabel(workspace),
    column: 0,
    workspace,
  }
  nodes.push(node)
  return [node]
}

export function physicalTargets(edges: RunnerTopologyEdge[], from: string): string[] {
  return edges
    .filter((edge) => edge.kind === 'physical' && edge.from === from)
    .map((edge) => edge.to)
}

/** Domain usage becomes an edge only where no physical path already shows it. */
function connectUsage(
  nodes: RunnerTopologyNode[],
  edges: EdgeList,
  generation: RunnerStorageGeneration,
): void {
  const targets = generationNodes(nodes, generation)
  // Tombstones are isolated historical records, never evidence of current dependencies.
  if (generation.status === 'deleted') return
  for (const workspace of generation.dependencies) {
    const consumers = workspaceConsumers(nodes, workspace)
    // Reachability is outgoing only and physical only. A sibling is not a path.
    const confirmed = walk(
      consumers.map((node) => node.key),
      (from) => physicalTargets(edges.edges, from),
    )
    if (!targets.some((node) => confirmed.has(node.key)))
      edges.connect(consumers[0].key, targets[0].key, 'usage')
  }
}

/** Build an evidence graph; domain usage never masquerades as physical inventory. */
export function buildRunnerTopology(
  runtimes: RunnerStorageRuntime[],
  generations: RunnerStorageGeneration[],
): RunnerTopology {
  const nodes: RunnerTopologyNode[] = []
  const edges = new EdgeList()
  for (const runtime of runtimes) {
    const lookup = addResourceNodes(runtime.resources, nodes)
    addAliases(lookup)
    connectDependencies(nodes, lookup, edges)
    attachGenerations(nodes, lookup, generations)
  }
  // Missing snapshots are not absent generations.
  for (const generation of generations) connectUsage(nodes, edges, generation)
  markUnassigned(nodes, edges.edges)
  return { nodes: orderTopologyNodes(nodes, edges.edges), edges: edges.edges }
}

// -- presentation ---------------------------------------------------------------

function isDomain(node: RunnerTopologyNode): boolean {
  return node.resource?.kind === 'workspace'
}

function isImage(node: RunnerTopologyNode): boolean {
  if (node.generation || node.resource?.kind === 'image') return true
  return !isDomain(node) && !!node.resource?.image_id
}

/** Hardlinks share a filesystem identity; other resources are their own identity. */
function identity(key: string, resource: RunnerStorageResource | undefined): string {
  return resource?.file_identity && resource.filesystem_id
    ? JSON.stringify([resource.filesystem_id, resource.file_identity])
    : key
}

/** Physical consumers of each node, between nodes of the graph. */
function physicalIncoming(graph: RunnerTopology): Map<string, string[]> {
  const keys = new Set(graph.nodes.map((node) => node.key))
  const incoming = new Map<string, string[]>()
  for (const edge of graph.edges) {
    if (edge.kind === 'physical' && keys.has(edge.from) && keys.has(edge.to))
      appendTo(incoming, edge.to, [edge.from])
  }
  return incoming
}

/** Node keys per storage identity (workspace domains excluded). */
function identityPeers(nodes: RunnerTopologyNode[]): Map<string, string[]> {
  const identities = new Map<string, string[]>()
  for (const node of nodes) {
    if (!node.resource || isDomain(node)) continue
    appendTo(identities, identity(node.key, node.resource), [node.key])
  }
  return identities
}

/** Hardlink aliases share ownership evidence even without physical dependency edges. */
function addPeers(incoming: Map<string, string[]>, identities: Map<string, string[]>): void {
  for (const peers of identities.values()) {
    for (const key of peers)
      appendTo(
        incoming,
        key,
        peers.filter((peer) => peer !== key),
      )
  }
}

/** Workspaces owning each node, and the nodes that also serve something else. */
class Ownership {
  readonly foreign = new Set<string>()
  private readonly owners = new Map<string, Set<string>>()

  /** Starts a node's owners over (a later node with the same key wins). */
  seed(key: string, owners: string[]): void {
    this.owners.set(key, new Set(owners))
  }

  ownersOf(key: string): Set<string> {
    let owners = this.owners.get(key)
    if (!owners) {
      owners = new Set()
      this.owners.set(key, owners)
    }
    return owners
  }

  /** Takes over the owners and foreignness of `sources`; true when anything changed. */
  absorb(key: string, sources: string[]): boolean {
    const own = this.ownersOf(key)
    let changed = false
    for (const source of sources) {
      for (const owner of this.ownersOf(source)) {
        if (own.has(owner)) continue
        own.add(owner)
        changed = true
      }
      if (this.foreign.has(source) && !this.foreign.has(key)) {
        this.foreign.add(key)
        changed = true
      }
    }
    return changed
  }
}

/** Images, unresolved and foreign references, and roots without a consumer. */
function startsForeign(node: RunnerTopologyNode, incoming: Map<string, string[]>): boolean {
  if (isImage(node) || node.unresolved === true) return true
  if (node.resource?.kind === 'foreign_reference') return true
  return !node.workspace && (isDomain(node) || !incoming.get(node.key)?.length)
}

function seedOwnership(nodes: RunnerTopologyNode[], incoming: Map<string, string[]>): Ownership {
  const ownership = new Ownership()
  for (const node of nodes) {
    // Images are boundaries, not workspace storage.
    ownership.seed(node.key, node.workspace && !isImage(node) ? [node.workspace.id] : [])
    if (startsForeign(node, incoming)) ownership.foreign.add(node.key)
  }
  return ownership
}

/** Propagate to a fixed point so aliases and cycles cannot pick an arbitrary first consumer. */
function propagateOwnership(
  nodes: RunnerTopologyNode[],
  incoming: Map<string, string[]>,
  ownership: Ownership,
): void {
  let changed = true
  while (changed) {
    changed = false
    for (const node of nodes) {
      if (isImage(node)) continue
      if (ownership.absorb(node.key, incoming.get(node.key) ?? [])) changed = true
    }
  }
}

function workspaceRank(node: RunnerTopologyNode): number {
  if (isDomain(node)) return 2
  return node.resource ? 0 : 1
}

function emptyWorkspaceNode(key: string, workspace: RunnerStorageWorkspace): WorkspaceNode {
  return {
    key,
    label: sharedWorkspaceLabel(workspace),
    column: 0,
    workspace,
    storage: {
      resources: [],
      allocatedBytes: null,
      logicalBytes: null,
      virtualBytes: null,
      unknownCount: 0,
    },
  }
}

/** One presentation node per workspace, named by its best evidence (domain first). */
function workspaceNodes(nodes: RunnerTopologyNode[]): Map<string, WorkspaceNode> {
  const workspaces = new Map<string, WorkspaceNode>()
  const ranks = new Map<string, number>()
  for (const node of nodes) {
    if (!node.workspace) continue
    const key = keyFor('workspace', node.workspace.id)
    const rank = workspaceRank(node)
    const existing = workspaces.get(key)
    if (!existing) workspaces.set(key, emptyWorkspaceNode(key, node.workspace))
    else if (rank > (ranks.get(key) ?? -1)) {
      existing.workspace = node.workspace
      existing.label = sharedWorkspaceLabel(node.workspace)
    }
    ranks.set(key, Math.max(ranks.get(key) ?? -1, rank))
  }
  return workspaces
}

/** The workspace a node belongs to alone, if it collapses into that workspace. */
function exclusiveWorkspace(
  node: RunnerTopologyNode,
  ownership: Ownership,
  workspaces: Map<string, WorkspaceNode>,
): WorkspaceNode | undefined {
  const owners = ownership.ownersOf(node.key)
  const [owner] = owners
  if (owners.size !== 1 || ownership.foreign.has(node.key) || isImage(node) || !owner)
    return undefined
  if (node.resource && !COLLAPSIBLE_KINDS.has(node.resource.kind)) return undefined
  return workspaces.get(keyFor('workspace', owner))
}

/** The domain names the workspace node; disks and files become its storage. */
function absorbInto(workspace: WorkspaceNode, node: RunnerTopologyNode): void {
  if (!node.resource) return
  if (!isDomain(node)) {
    workspace.storage.resources.push(node.resource)
    return
  }
  if (workspace.resource) return
  workspace.resource = node.resource
  workspace.workspace = node.workspace
  if (node.workspace) workspace.label = sharedWorkspaceLabel(node.workspace)
}

interface Presentation {
  ownership: Ownership
  workspaces: Map<string, WorkspaceNode>
  nodes: RunnerTopologyNode[]
}

/** Adds the node's presentation and returns the presentation key it maps to. */
function present(node: RunnerTopologyNode, presentation: Presentation): string {
  if (node.generation) {
    const key = keyFor('generation', node.generation.id)
    presentation.nodes.push({ ...node, key })
    return key
  }
  const workspace = exclusiveWorkspace(node, presentation.ownership, presentation.workspaces)
  if (!workspace) {
    presentation.nodes.push({ ...node })
    return node.key
  }
  absorbInto(workspace, node)
  return workspace.key
}

function measured(
  resources: RunnerStorageResource[],
  metric: StorageMetric,
  requireComplete: boolean,
): number | null {
  const values = resources.map((resource) => resource[metric])
  if (requireComplete && !values.every(isNumber)) return null
  const known = new Set(values.filter(isNumber))
  const [only = null] = known
  return known.size === 1 ? only : null
}

function sumOrNull(values: number[]): number | null {
  return values.length ? values.reduce((sum, value) => sum + value, 0) : null
}

/** Capacity needs every member of every identity known and consistent. */
function completeSum(groups: RunnerStorageResource[][], metric: StorageMetric): number | null {
  const values = groups.map((resources) => measured(resources, metric, true))
  return values.every(isNumber) ? sumOrNull(values) : null
}

function identityGroups(resources: RunnerStorageResource[]): RunnerStorageResource[][] {
  const members = new Map<string, RunnerStorageResource[]>()
  for (const resource of resources) {
    appendTo(members, identity(keyFor('physical', resource.physical_id), resource), [resource])
  }
  return [...members.values()]
}

/** Disks and volumes count as capacity; files (boot ISOs included) do not. */
function capacityMembers(resources: RunnerStorageResource[]): RunnerStorageResource[] {
  return resources.filter(
    (resource) => CAPACITY_KINDS.has(resource.kind) && !ISO_PATTERN.test(resource.physical_id),
  )
}

function measureStorage(storage: TopologyStorage): void {
  const members = identityGroups(storage.resources)
  const allocations = members.map((resources) => measured(resources, 'allocated_bytes', false))
  const known = allocations.filter(isNumber)
  storage.allocatedBytes = sumOrNull(known)
  storage.unknownCount = allocations.length - known.length
  const capacity = members.map(capacityMembers).filter((resources) => resources.length)
  storage.logicalBytes = completeSum(capacity, 'logical_bytes')
  storage.virtualBytes = completeSum(capacity, 'virtual_bytes')
}

const pairKey = (edge: RunnerTopologyEdge) => JSON.stringify([edge.from, edge.to])

/** Edges between presentation nodes; usage hides behind a physical edge of the same pair. */
function presentationEdges(
  edges: RunnerTopologyEdge[],
  physicalToPresentation: Map<string, string>,
): RunnerTopologyEdge[] {
  const presented = new EdgeList()
  for (const edge of edges) {
    const from = physicalToPresentation.get(edge.from) ?? edge.from
    const to = physicalToPresentation.get(edge.to) ?? edge.to
    if (from !== to) presented.connect(from, to, edge.kind)
  }
  const physicalPairs = new Set(
    presented.edges.filter((edge) => edge.kind === 'physical').map(pairKey),
  )
  return presented.edges.filter(
    (edge) => edge.kind === 'physical' || !physicalPairs.has(pairKey(edge)),
  )
}

/**
 * Collapse only exclusive workspace storage, without rewriting physical evidence.
 * Allocated bytes are the known subtotal (null when none are known); unknownCount
 * counts unique storage identities without an allocated size. Logical/virtual
 * capacity requires all disk/volume members to be known and consistent within
 * each identity. Conflicting allocations count as unknown identities. Files (including boot ISOs) are not capacity.
 * Allocated totals deduplicate filesystem/file identities; all member records
 * remain inspectable. Resource objects remain the original inventory/state authority.
 */
export function projectRunnerTopology(graph: RunnerTopology): RunnerTopology {
  const incoming = physicalIncoming(graph)
  // Seed uncertain roots from actual physical consumers before adding identity
  // peers: a hardlink alone is not evidence that an unowned alias belongs to a VM.
  const ownership = seedOwnership(graph.nodes, incoming)
  addPeers(incoming, identityPeers(graph.nodes))
  propagateOwnership(graph.nodes, incoming, ownership)
  const presentation: Presentation = {
    ownership,
    workspaces: workspaceNodes(graph.nodes),
    nodes: [],
  }
  const physicalToPresentation = new Map<string, string>()
  for (const node of graph.nodes) physicalToPresentation.set(node.key, present(node, presentation))
  const { nodes } = presentation
  for (const workspace of presentation.workspaces.values()) {
    measureStorage(workspace.storage)
    nodes.push(workspace)
  }
  const edges = presentationEdges(graph.edges, physicalToPresentation)
  markUnassigned(nodes, edges)
  return { nodes: orderTopologyNodes(nodes, edges), edges, physicalToPresentation }
}

/** Mean rank of the column-0 consumers upstream of a node (or none: last). */
function upstreamAnchor(
  key: string,
  incoming: Map<string, string[]>,
  ranks: Map<string, number>,
): number {
  const upstream = [...walk([key], (next) => incoming.get(next) ?? [])]
    .map((next) => ranks.get(next))
    .filter(isNumber)
  return upstream.length
    ? upstream.reduce((sum, rank) => sum + rank, 0) / upstream.length
    : Number.MAX_SAFE_INTEGER
}

/** Align dependencies with their upstream consumers without changing graph evidence. */
function orderTopologyNodes(
  nodes: RunnerTopologyNode[],
  edges: RunnerTopologyEdge[],
): RunnerTopologyNode[] {
  const consumers = nodes.filter((node) => node.column === 0).sort(byLabelThenKey)
  const ranks = new Map(consumers.map((node, index) => [node.key, index]))
  const incoming = new Map<string, string[]>()
  for (const edge of edges) appendTo(incoming, edge.to, [edge.from])
  const anchors = new Map(
    nodes.map((node) => [node.key, upstreamAnchor(node.key, incoming, ranks)]),
  )
  const anchorOf = (node: RunnerTopologyNode) => anchors.get(node.key) ?? Number.MAX_SAFE_INTEGER
  return [...nodes].sort(
    (a, b) => a.column - b.column || anchorOf(a) - anchorOf(b) || byLabelThenKey(a, b),
  )
}
