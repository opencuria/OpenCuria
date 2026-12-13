<script setup lang="ts">
import {
  computed,
  defineComponent,
  h,
  inject,
  nextTick,
  onMounted,
  onUnmounted,
  ref,
  watch,
} from 'vue'
import type { PropType, VNodeChild } from 'vue'
import { marked } from 'marked'
import ImageLightbox from './ImageLightbox.vue'
import HarnessCodeBlock from './HarnessCodeBlock.vue'
import WorkspaceMedia from './WorkspaceMedia.vue'
import {
  classifyWorkspaceFile,
  resolveWorkspaceLinkPath,
} from '@opencuria/chat-core/workspaceFileRefs'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { sanitizeMarkdownHtml } from '@/lib/markdownHtml'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import {
  parseComposerSegments,
  type ComposerFileToken,
  type ComposerToken,
} from '@opencuria/chat-core/composerTokens'
import { refreshMentionBadgeTones, renderMentionBadges } from './markdownMentions'

const emit = defineEmits<{ 'mention-images': [tokens: ComposerFileToken[]] }>()

const props = withDefaults(
  defineProps<{
    text: string
    /** Resolve local file links and images relative to this workspace directory. */
    baseDirectory?: string | undefined
    compact?: boolean
    /** White text for dark primary backgrounds (user prompt bubble). */
    onPrimary?: boolean
    /**
     * Render `@file:` / `@agent:` mention tokens as inline badges plus
     * image tokens reported to the message view. Only the user history bubble sets
     * this; assistant responses keep plain markdown (`false`).
     */
    mentions?: boolean
    /** Suppress fenced-code copy controls while an assistant turn streams. */
    streaming?: boolean
  }>(),
  {
    baseDirectory: undefined,
    compact: false,
    onPrimary: false,
    mentions: false,
    streaming: false,
  },
)

const rootClass = computed(() => {
  const classes = [
    'prose-output prose prose-sm max-w-3xl break-words [&>:last-child>:last-child]:mb-0',
    'prose-pre:p-2 prose-pre:rounded-md',
  ]
  if (props.compact) {
    classes.push('text-[13px] [&_p]:my-0 prose-p:leading-snug')
  } else {
    classes.push('prose-p:leading-relaxed')
  }
  if (props.onPrimary) {
    classes.push(
      'prose-on-primary',
      'prose-pre:bg-primary-foreground/15 prose-pre:text-primary-foreground',
      'prose-headings:text-primary-foreground',
      'prose-p:text-primary-foreground',
      'prose-strong:text-primary-foreground',
      'prose-ul:text-primary-foreground',
      'prose-ol:text-primary-foreground',
      'prose-li:text-primary-foreground',
      'prose-a:text-primary-foreground prose-a:underline',
      'prose-code:text-primary-foreground',
      'prose-blockquote:text-primary-foreground/80 prose-blockquote:border-l-primary-foreground',
    )
    return classes
  }
  classes.push(
    'prose-pre:bg-muted prose-pre:text-muted-foreground',
    'dark:prose-invert',
    'prose-headings:text-foreground',
    'prose-p:text-foreground',
    'prose-strong:text-foreground',
    'prose-ul:text-foreground',
    'prose-ol:text-foreground',
    'prose-li:text-foreground',
    'prose-a:text-primary',
    'prose-code:text-foreground',
    'prose-blockquote:text-muted-foreground prose-blockquote:border-l-primary',
  )
  return classes
})

const workspaceIdRef = inject(harnessWorkspaceIdKey, ref(''))
const workspaceId = computed(() => workspaceIdRef.value)

/** `href`/`src` are URLs already parsed by marked or the HTML parser: decode once. */
function localLinkPath(href: string): string | null {
  return resolveWorkspaceLinkPath(href, props.baseDirectory)
}

interface MarkdownSegment {
  kind: 'html'
  html: string
  nodes?: Node[]
}

/** Workspace links open in the file viewer; every other link in a new tab. */
function markLinks(root: HTMLElement): void {
  for (const link of Array.from(root.querySelectorAll('a[href]'))) {
    if (workspaceId.value && localLinkPath(link.getAttribute('href') ?? '')) {
      link.removeAttribute('target')
    } else {
      link.setAttribute('target', '_blank')
    }
    link.setAttribute('rel', 'noopener noreferrer')
  }
}

/** Standalone images open the lightbox by click or keyboard. */
function markPreviewImages(root: HTMLElement): void {
  for (const image of Array.from(root.querySelectorAll('img[src]'))) {
    if (image.closest('a, button') || image.getAttribute('aria-hidden') === 'true') continue
    const alt = image.getAttribute('alt') ?? ''
    image.setAttribute('role', 'button')
    image.setAttribute('tabindex', '0')
    image.setAttribute('aria-haspopup', 'dialog')
    image.setAttribute('aria-label', `Open image preview ${alt || 'Image'}`)
    image.classList.add(
      'cursor-zoom-in',
      'focus-visible:outline-none',
      'focus-visible:ring-2',
      'focus-visible:ring-ring',
    )
  }
}

/** Parse and sanitize the complete document so reference links remain in scope. */
function parseMarkdownRoot(text: string): { html: string; root: HTMLElement | null } {
  if (!text) return { html: '', root: null }
  const sanitized = sanitizeMarkdownHtml(marked.parse(text, { async: false }))
  if (typeof DOMParser === 'undefined') return { html: sanitized, root: null }

  const parser = new DOMParser()
  const doc = parser.parseFromString(`<div id="md-root">${sanitized}</div>`, 'text/html')
  const root = doc.getElementById('md-root')
  if (!root) return { html: sanitized, root: null }
  markLinks(root)
  markPreviewImages(root)
  return { html: root.innerHTML, root }
}

/** Render harness markdown as sanitized HTML. */
function renderMarkdown(text: string): string {
  return parseMarkdownRoot(text).html
}

const HtmlSegmentRenderer = defineComponent({
  name: 'HarnessMarkdownHtml',
  props: {
    nodes: { type: Array as PropType<Node[]>, required: true },
    streaming: { type: Boolean, default: false },
  },
  setup(segmentProps) {
    return () =>
      h(
        'div',
        { 'data-md-html': '' },
        segmentProps.nodes.map((node) => renderMarkdownNode(node, segmentProps.streaming)),
      )
  },
})

function languageFromClass(codeClass: string): string {
  const languageClass = codeClass.split(/\s+/).find((name) => name.startsWith('language-'))
  return languageClass?.slice('language-'.length) ?? ''
}

/** A fenced code block with copy controls (disabled while streaming). */
function renderCodeBlock(element: Element, isStreaming: boolean): VNodeChild | null {
  const code = element.querySelector('code')
  if (!code) return null
  const codeClass = code.getAttribute('class') ?? ''
  return h(HarnessCodeBlock, {
    code: code.textContent,
    language: languageFromClass(codeClass),
    preClass: element.getAttribute('class') ?? '',
    codeClass,
    disabled: isStreaming,
  })
}

/** Workspace images and videos load through the files API. */
function renderWorkspaceMedia(element: Element): VNodeChild | null {
  if (element.closest('button')) return null
  const path = localLinkPath(element.getAttribute('src') ?? '')
  if (!path) return null
  const kind = classifyWorkspaceFile(path)
  if (kind !== 'image' && kind !== 'video') return null
  const label = (element.getAttribute('alt') ?? '').trim() || path
  return h(
    WorkspaceMedia,
    { workspaceId: workspaceId.value, path, kind, alt: label, zoomable: !element.closest('a') },
    {
      fallback: () =>
        h(
          'span',
          { class: 'text-muted-foreground', 'data-testid': 'harness-markdown-media-fallback' },
          label,
        ),
    },
  )
}

/** Attributes of a sanitized element without event handlers. */
function safeAttributes(element: Element): Record<string, string> {
  const attrs: Record<string, string> = {}
  for (const attribute of Array.from(element.attributes)) {
    if (!attribute.name.toLowerCase().startsWith('on')) attrs[attribute.name] = attribute.value
  }
  return attrs
}

function renderMarkdownNode(node: Node, isStreaming: boolean): VNodeChild {
  if (node instanceof Text) return node.data
  if (!(node instanceof Element)) return null
  const tag = node.localName
  const special =
    (tag === 'pre' ? renderCodeBlock(node, isStreaming) : null) ??
    (tag === 'img' ? renderWorkspaceMedia(node) : null)
  if (special) return special
  const children = Array.from(node.childNodes).map((child) =>
    renderMarkdownNode(child, isStreaming),
  )
  return h(tag, safeAttributes(node), children)
}

function buildSegments(text: string): MarkdownSegment[] {
  const parsed = parseMarkdownRoot(text)
  if (!parsed.root) return [{ kind: 'html', html: parsed.html }]
  return [{ kind: 'html', html: parsed.html, nodes: Array.from(parsed.root.childNodes) }]
}

const streaming = computed(() => props.streaming)
const renderedText = ref(props.text)
const segments = computed(() => buildSegments(renderedText.value))
const markdownRevision = ref(0)
const STREAM_RENDER_INTERVAL_MS = 50
let renderTimer: ReturnType<typeof setTimeout> | undefined

function clearRenderTimer(): void {
  if (renderTimer === undefined) return
  clearTimeout(renderTimer)
  renderTimer = undefined
}

function flushRenderedText(): void {
  clearRenderTimer()
  renderedText.value = props.text
}

watch(
  () => [props.text, streaming.value] as const,
  ([text, isStreaming], [previousText, wasStreaming]) => {
    if (!isStreaming) {
      // Complete/non-streaming markdown stays immediate, and the latest
      // stream delta is flushed as soon as the turn ends.
      if (text !== renderedText.value || wasStreaming) flushRenderedText()
    } else if (text !== previousText && text !== renderedText.value && renderTimer === undefined) {
      // Fixed-window coalescing bounds full-document markdown parsing while
      // streaming without attempting unsafe incremental markdown parsing.
      renderTimer = setTimeout(() => {
        renderTimer = undefined
        renderedText.value = props.text
      }, STREAM_RENDER_INTERVAL_MS)
    }
  },
  { flush: 'sync' },
)

watch(
  () => [renderedText.value, props.mentions] as const,
  ([, mentions], [, previousMentions]) => {
    if (mentions || previousMentions) markdownRevision.value += 1
  },
  { flush: 'sync' },
)

// Remote and inline HTML images; workspace media opens its own lightbox.
const lightbox = ref<{ src: string; alt: string } | null>(null)

function isPlainLeftClick(event: MouseEvent): boolean {
  const modified = event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
  return !event.defaultPrevented && event.button === 0 && !modified
}

/** Workspace path of a plain left click on a rendered markdown link. */
function clickedWorkspaceLink(event: MouseEvent): string | null {
  if (!workspaceId.value || !isPlainLeftClick(event)) return null
  const link = event.target instanceof Element ? event.target.closest('a[href]') : null
  if (!link?.closest('[data-md-html]') || !rootEl.value?.contains(link)) return null
  return localLinkPath(link.getAttribute('href') ?? '')
}

/** Route local file links to the existing viewer; leave browser links alone. */
function onHtmlClick(event: MouseEvent): void {
  onHtmlImageActivate(event)
  const path = clickedWorkspaceLink(event)
  if (!path) return
  event.preventDefault()
  void useFileExplorerStore().openPath(workspaceId.value, path, { revealInExplorer: false })
}

/** Activate only sanitized HTML images, never decorative mention icons or links. */
function onHtmlImageActivate(event: MouseEvent | KeyboardEvent): void {
  if (event instanceof KeyboardEvent && event.key !== 'Enter' && event.key !== ' ') return
  const image = event.target
  if (!(image instanceof HTMLImageElement) || image.getAttribute('role') !== 'button') return
  if (!image.closest('[data-md-html]') || image.closest('a, button, [data-mention-badge]')) return
  event.preventDefault()
  image.focus()
  lightbox.value = { src: image.currentSrc || image.src, alt: image.alt || 'Image' }
}

// Mention badges (sent-user history only, `mentions === true`): the
// `data-md-html` containers re-render from `segments` whenever the text
// changes, so one badge pass per render never goes stale.
// Derive previews from badges actually rendered in prose, not raw prompt text:
// a mention inside inline/fenced code or a link must not fetch an image.
const imageTokens = ref<ComposerFileToken[]>([])
watch(imageTokens, (tokens) => {
  emit('mention-images', tokens)
})
watch(
  () => props.mentions,
  (mentions) => {
    if (!mentions) imageTokens.value = []
  },
)

const rootEl = ref<HTMLElement | null>(null)

function enhanceMentionBadges(): void {
  imageTokens.value = []
  const root = rootEl.value
  if (!props.mentions || !root || typeof document === 'undefined') return
  let tokens: ComposerToken[]
  try {
    tokens = parseComposerSegments(renderedText.value).filter(
      (segment): segment is ComposerToken => segment.kind !== 'text',
    )
  } catch {
    return
  }
  if (tokens.length > 0) imageTokens.value = renderMentionBadges(root, tokens, props.onPrimary)
}

function scheduleMentionEnhance(): void {
  if (!props.mentions || typeof document === 'undefined') return
  void nextTick(() => {
    try {
      enhanceMentionBadges()
    } catch {
      // Badge enhancement is cosmetic; never break markdown rendering.
    }
  })
}

// The `segments` computed re-renders the `data-md-html` containers on text
// changes, so one post-render pass is enough (no retry timers).
watch(
  () => [renderedText.value, props.mentions, segments.value] as const,
  () => {
    scheduleMentionEnhance()
  },
)

watch(
  () => props.onPrimary,
  () => {
    void nextTick(() => {
      if (rootEl.value) refreshMentionBadgeTones(rootEl.value, props.onPrimary)
    })
  },
)

onMounted(() => {
  scheduleMentionEnhance()
})

onUnmounted(clearRenderTimer)

defineExpose({ renderMarkdown })
</script>

<template>
  <div ref="rootEl" :class="rootClass" @click="onHtmlClick" @keydown="onHtmlImageActivate">
    <template v-for="(segment, index) in segments" :key="index">
      <component
        :is="HtmlSegmentRenderer"
        v-if="segment.nodes"
        :key="`${index}-${markdownRevision}`"
        :nodes="segment.nodes"
        :streaming="streaming"
      />
      <div v-else data-md-html v-html="segment.html" />
    </template>
  </div>
  <ImageLightbox v-if="lightbox" :src="lightbox.src" :alt="lightbox.alt" @close="lightbox = null" />
</template>
