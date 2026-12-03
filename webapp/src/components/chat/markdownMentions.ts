/**
 * Mention badges in rendered markdown (sent user prompts only). Tokens come
 * from `@opencuria/chat-core/composerTokens` and badge icons from
 * `fileIconAssets`, so history badges match the composer chips. Badges
 * replace text nodes after marked and DOMPurify rendered the HTML; code,
 * links and existing badges are skipped.
 */
import type { ComposerFileToken, ComposerToken } from '@opencuria/chat-core/composerTokens'
import { classifyWorkspaceFile } from '@opencuria/chat-core/workspaceFileRefs'
import { workspaceFileIconUrl } from '@/lib/fileIconAssets'

interface TokenMatch {
  index: number
  token: ComposerToken
}

const BADGE_CLASS =
  'mention-badge inline-flex h-5 max-w-[min(100%,12rem)] items-center gap-1 rounded-md border px-1.5 align-middle text-[11px] leading-none font-medium whitespace-nowrap'

const ON_PRIMARY_TONE =
  ' bg-primary-foreground/15 text-primary-foreground border-primary-foreground/30'

const TONES: Record<'primary' | 'default', Record<ComposerToken['kind'], string>> = {
  primary: { file: ON_PRIMARY_TONE, agent: `${ON_PRIMARY_TONE} font-semibold` },
  default: {
    file: ' bg-muted text-foreground border-border',
    agent: ' bg-primary/10 text-primary border-primary/20',
  },
}

/** Elements whose text never turns into badges. */
const SKIPPED_TAGS = new Set(['CODE', 'PRE', 'A', 'SCRIPT', 'STYLE', 'TEXTAREA'])

/** Badge classes; `onPrimary` badges sit on the primary-coloured prompt bubble. */
function badgeClass(kind: ComposerToken['kind'], onPrimary: boolean): string {
  return BADGE_CLASS + TONES[onPrimary ? 'primary' : 'default'][kind]
}

/** The decorative file icon; the badge text still renders without it. */
function fileIcon(path: string): HTMLImageElement | null {
  let url: string
  try {
    url = workspaceFileIconUrl(path)
  } catch {
    return null
  }
  if (!url) return null
  const img = document.createElement('img')
  img.setAttribute('src', url)
  img.setAttribute('alt', '')
  img.setAttribute('aria-hidden', 'true')
  img.setAttribute('draggable', 'false')
  img.setAttribute('data-testid', 'mention-badge-icon')
  img.className = 'shrink-0 object-contain'
  img.style.width = '12px'
  img.style.height = '12px'
  return img
}

function createMentionBadge(token: ComposerToken, onPrimary: boolean): HTMLElement {
  const span = document.createElement('span')
  span.setAttribute('data-mention-badge', token.kind)
  span.className = badgeClass(token.kind, onPrimary)
  if (token.kind === 'agent') {
    span.setAttribute('data-testid', 'mention-badge-agent')
    span.setAttribute('data-agent', token.name)
    span.setAttribute('title', `@agent:${token.name}`)
    span.textContent = `@agent:${token.name}`
    return span
  }
  span.setAttribute('data-testid', 'mention-badge-file')
  span.setAttribute('data-path', token.path)
  span.setAttribute('title', token.path)
  const icon = fileIcon(token.path)
  if (icon) span.appendChild(icon)
  // Badge label is the filename only; the full path stays in `title`.
  const label = document.createElement('span')
  label.textContent = token.name
  label.className = 'min-w-0 truncate'
  span.appendChild(label)
  return span
}

function isSkippedMentionAncestor(node: Node): boolean {
  for (let el = node.parentElement; el; el = el.parentElement) {
    if (SKIPPED_TAGS.has(el.tagName) || el.hasAttribute('data-mention-badge')) return true
    if (el.hasAttribute('data-md-html')) return false
  }
  return false
}

function startsToken(before: string): boolean {
  return !before || /\s/.test(before) || before === '(' || before === '['
}

function endsToken(after: string): boolean {
  return !after || /\s/.test(after) || /[.,;:!?)\]]/.test(after)
}

/**
 * Whole-word occurrences of the tokens in `text`, left to right and without
 * overlaps (the longer token wins at the same position).
 * @internal Exported for its tests.
 */
export function findTokenMatches(text: string, tokens: ComposerToken[]): TokenMatch[] {
  const matches: TokenMatch[] = []
  for (const token of tokens) {
    const raw = token.raw
    if (!raw) continue
    for (let idx = text.indexOf(raw); idx >= 0; idx = text.indexOf(raw, idx + raw.length)) {
      const before = text[idx - 1] ?? ''
      const after = text[idx + raw.length] ?? ''
      if (startsToken(before) && endsToken(after)) matches.push({ index: idx, token })
    }
  }
  matches.sort((a, b) => a.index - b.index || b.token.raw.length - a.token.raw.length)
  let lastEnd = -1
  return matches.filter((match) => {
    if (match.index < lastEnd) return false
    lastEnd = match.index + match.token.raw.length
    return true
  })
}

function replaceTokensInTextNode(
  textNode: Text,
  tokens: ComposerToken[],
  onPrimary: boolean,
): void {
  const text = textNode.nodeValue ?? ''
  const matches = findTokenMatches(text, tokens)
  if (matches.length === 0) return
  const fragment = document.createDocumentFragment()
  let cursor = 0
  for (const { index, token } of matches) {
    if (index > cursor) fragment.appendChild(document.createTextNode(text.slice(cursor, index)))
    fragment.appendChild(createMentionBadge(token, onPrimary))
    cursor = index + token.raw.length
  }
  if (cursor < text.length) fragment.appendChild(document.createTextNode(text.slice(cursor)))
  textNode.parentNode?.replaceChild(fragment, textNode)
}

/** Text nodes with an `@` inside `container`, outside code, links and badges. */
function mentionTextNodes(container: Node): Text[] {
  const found: Text[] = []
  const visit = (node: Node): void => {
    if (node instanceof Text) {
      if (node.nodeValue?.includes('@') && !isSkippedMentionAncestor(node)) found.push(node)
      return
    }
    for (const child of Array.from(node.childNodes)) visit(child)
  }
  visit(container)
  return found
}

/**
 * Turn the tokens in the rendered markdown under `root` into badges and
 * return the image tokens that became badges (mentions inside code or links
 * must not fetch a preview).
 */
export function renderMentionBadges(
  root: HTMLElement,
  tokens: ComposerToken[],
  onPrimary: boolean,
): ComposerFileToken[] {
  for (const container of Array.from(root.querySelectorAll('[data-md-html]'))) {
    for (const textNode of mentionTextNodes(container)) {
      replaceTokensInTextNode(textNode, tokens, onPrimary)
    }
  }
  const renderedPaths = new Set(
    Array.from(root.querySelectorAll('[data-mention-badge="file"]')).map((badge) =>
      badge.getAttribute('data-path'),
    ),
  )
  return tokens.filter(
    (token): token is ComposerFileToken =>
      token.kind === 'file' &&
      classifyWorkspaceFile(token.path) === 'image' &&
      renderedPaths.has(token.path),
  )
}

export function refreshMentionBadgeTones(root: HTMLElement, onPrimary: boolean): void {
  for (const badge of Array.from(root.querySelectorAll('[data-mention-badge]'))) {
    const kind = badge.getAttribute('data-mention-badge') === 'agent' ? 'agent' : 'file'
    badge.className = badgeClass(kind, onPrimary)
  }
}
