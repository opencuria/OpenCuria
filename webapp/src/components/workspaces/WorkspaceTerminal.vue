<script setup lang="ts">
/**
 * WorkspaceTerminal — interactive terminal of the workspace on xterm.js.
 *
 * The component owns exactly one shell (`useTerminalSession`) and closes it
 * with the view; the shell itself outlives interruptions and page reloads.
 */

import { computed, ref, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import type { TerminalGrid } from '@opencuria/client/terminalStart'
import { useTerminalSession } from '@/composables/useTerminalSession'
import { PLAIN_SCREEN } from '@/lib/terminalScreen'
import { isTypingOutside } from '@/lib/typingFocus'
import { Button } from '@/components/ui/button'
import ProgressHint from '@/components/common/ProgressHint.vue'
import { TerminalSquare } from '@lucide/vue'

const props = defineProps<{
  workspaceId: string
}>()

const terminalRef = ref<HTMLDivElement | null>(null)

let terminal: Terminal | null = null
let fitAddon: FitAddon | null = null
let resizeObserver: ResizeObserver | null = null

const NOTE_COLORS = { notice: 33, error: 31 }

const { phase, message, interrupted, open, start, type, resize } = useTerminalSession(
  props.workspaceId,
  {
    measure: async () => {
      await fitTerminal()
      return terminalSize()
    },
    show: (bytes) => terminal?.write(bytes),
    release: () => terminal?.write(PLAIN_SCREEN),
    note: (text, kind) => {
      terminal?.writeln(`\r\n\x1b[${String(NOTE_COLORS[kind])}m[${text}]\x1b[0m`)
    },
    // A shell can take long to start: a message being written stays one.
    focus: () => {
      if (!isTypingOutside(terminalRef.value)) terminal?.focus()
    },
  },
)

const hint = computed(() => {
  if (phase.value === 'starting') return 'Starting terminal…'
  return phase.value === 'restoring' || interrupted.value ? 'Reconnecting…' : ''
})

/** The terminal's grid, or the classic 80×24 before it is measured. */
function terminalSize(): TerminalGrid {
  return { cols: terminal?.cols ?? 80, rows: terminal?.rows ?? 24 }
}

async function fitTerminal(): Promise<void> {
  await nextTick()
  await new Promise<void>((resolve) =>
    requestAnimationFrame(() => {
      resolve()
    }),
  )
  // Hidden behind another tab it has no size: its program keeps the one it had.
  if (terminalRef.value?.clientWidth) fitAddon?.fit()
}

function cssVar(name: string, fallback: string): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return value || fallback
}

function initTerminal(): void {
  if (!terminalRef.value) return

  // Match the surrounding panel: background/foreground/cursor follow the
  // active design tokens instead of a bespoke terminal palette.
  const background = cssVar('--card', '#1c1c1f')
  const foreground = cssVar('--card-foreground', '#fafafa')
  const cursor = cssVar('--primary', '#ff6d22')

  terminal = new Terminal({
    cursorBlink: true,
    fontSize: 13,
    fontFamily: "'JetBrains Mono', 'Fira Code', 'Cascadia Code', Menlo, monospace",
    theme: {
      background,
      foreground,
      cursor,
      selectionBackground: 'rgba(255, 109, 34, 0.3)',
      black: cssVar('--muted', '#27272a'),
      red: '#ef4444',
      green: '#22c55e',
      yellow: '#f59e0b',
      blue: '#3b82f6',
      magenta: '#a855f7',
      cyan: '#06b6d4',
      white: foreground,
      brightBlack: '#5c6b73',
      brightRed: '#f87171',
      brightGreen: '#4ade80',
      brightYellow: '#fbbf24',
      brightBlue: '#60a5fa',
      brightMagenta: '#c084fc',
      brightCyan: '#22d3ee',
      brightWhite: '#ffffff',
    },
    scrollback: 5000,
    allowProposedApi: true,
  })

  fitAddon = new FitAddon()
  terminal.loadAddon(fitAddon)
  terminal.open(terminalRef.value)

  terminal.onData(type)
  terminal.onResize(resize)

  // Observe container size changes
  resizeObserver = new ResizeObserver(() => {
    void fitTerminal()
  })
  resizeObserver.observe(terminalRef.value)
}

onMounted(() => {
  initTerminal()
  void open()
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  terminal?.dispose()
  terminal = null
  fitAddon = null
})
</script>

<template>
  <div
    class="flex h-full min-w-0 flex-col overflow-hidden bg-card"
    data-testid="workspace-terminal"
  >
    <!-- Nothing lies over the output: what there is to say stands below it. -->
    <div class="min-h-0 min-w-0 flex-1 px-1.5 pt-1.5">
      <!-- Without padding of its own: the emulator would count it as room for a line. -->
      <div ref="terminalRef" class="size-full overflow-hidden" />
    </div>

    <div
      v-if="phase === 'ended' || phase === 'failed'"
      class="m-3 flex shrink-0 items-center gap-3 rounded-lg border border-border bg-popover px-3 py-2"
      role="status"
      data-testid="terminal-over"
    >
      <TerminalSquare :size="16" class="shrink-0 text-muted-foreground" />
      <p class="min-w-0 flex-1 text-sm" :class="{ 'text-destructive': phase === 'failed' }">
        {{ message }}
      </p>
      <Button size="sm" data-testid="terminal-new" @click="start">
        {{ phase === 'ended' ? 'New terminal' : 'Try again' }}
      </Button>
    </div>
    <!-- Its line is always free: a changed size would redraw the running program. -->
    <ProgressHint v-else :text="hint" class="min-h-6" />
  </div>
</template>
