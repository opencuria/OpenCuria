/**
 * Keys and identities of rendered harness blocks. Keys keep one DOM node per
 * block across streaming updates; identities tell the pager whether the
 * block list was replaced (page reset) or only grew.
 */
import type { MessageRenderBlock, RenderBlock } from '@opencuria/chat-core/harnessBlocks'

function firstPartId(block: RenderBlock | undefined): string {
  if (!block) return ''
  return block.kind === 'group' ? (block.parts[0]?.id ?? '') : block.part.id
}

function lastPartId(block: RenderBlock | undefined): string {
  if (!block) return ''
  return block.kind === 'group' ? (block.parts[block.parts.length - 1]?.id ?? '') : block.part.id
}

export function renderBlockKey(block: RenderBlock, index: number): string {
  if (block.kind === 'group') return `group-${block.parts[0]?.id ?? String(index)}`
  return `${block.kind}-${block.part.id}`
}

/**
 * A finished "worked for" card follows the message turn plus its span: one
 * stable node across streaming→idle, no collisions between slices, and
 * trailing text never steals the card's key.
 */
export function messageBlockKey(
  messageId: string,
  block: MessageRenderBlock,
  index: number,
): string {
  if (block.kind !== 'workedFor') return renderBlockKey(block, index)
  const last = block.blocks[block.blocks.length - 1]
  const lastId = !last || last.kind === 'group' ? '' : last.part.id
  return `workedFor-${messageId}-${firstPartId(block.blocks[0])}-${lastId || String(index)}`
}

/** Work rows (groups and tool calls) share one identity namespace. */
export function renderBlockIdentity(block: RenderBlock): string {
  if (block.kind === 'group') return `work:${firstPartId(block)}`
  if (block.kind === 'single' && block.part.type === 'tool') return `work:${block.part.id}`
  return `${block.kind}:${block.part.id}`
}

export function messageBlockIdentity(block: MessageRenderBlock): string {
  if (block.kind !== 'workedFor') return renderBlockIdentity(block)
  const first = firstPartId(block.blocks[0])
  return `workedFor:${first}:${lastPartId(block.blocks[block.blocks.length - 1])}`
}
