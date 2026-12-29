import { computed, onBeforeUnmount, readonly, ref, watch } from 'vue'
import { isUnanswered } from '@opencuria/client/api'
import { errorMessage } from '@opencuria/client/failures'
import { terminalEnd, type TerminalLink } from '@opencuria/client/terminalLink'
import type { StartedTerminal, TerminalGrid, TerminalStart } from '@opencuria/client/terminalStart'
import {
  readStored,
  removeStored,
  STORED_FAMILIES,
  storedFamilyKey,
  writeStored,
} from '@/lib/browserStorage'
import { useInterruptionNotice } from '@/composables/useInterruptionNotice'
import { isConnected, onReconnect, openTerminal, subscribeToWorkspace } from '@/services/socket'
import { requestTerminal } from '@/services/terminalStart'

/** The terminal emulator a shell is shown on. */
export interface TerminalScreen {
  /** Its size once the layout has settled. */
  measure: () => Promise<TerminalGrid>
  show: (bytes: Uint8Array) => void
  /** The shell is gone, maybe out of a full-screen program: back to plain lines. */
  release: () => void
  /** A line of the app between the lines of the shell. */
  note: (text: string, kind: 'notice' | 'error') => void
  focus: () => void
}

/**
 * `restoring`: the shell this tab had before a reload is on its way back.
 * `ended` and `failed` wait for the user and say why in `message`.
 */
export type TerminalPhase = 'starting' | 'restoring' | 'running' | 'ended' | 'failed'

function encode(text: string): string {
  return btoa(Array.from(new TextEncoder().encode(text), (b) => String.fromCharCode(b)).join(''))
}

function decode(data: string): Uint8Array {
  return Uint8Array.from(atob(data), (char) => char.charCodeAt(0))
}

function whenConnected(): Promise<void> {
  if (isConnected.value) return Promise.resolve()
  return new Promise((resolve) => {
    const stop = watch(isConnected, (connected) => {
      if (!connected) return
      stop()
      resolve()
    })
  })
}

/** The shell on `screen`, once there is one. */
function useShell(
  workspaceId: string,
  screen: TerminalScreen,
  on: { running: () => void; ended: (reason: string) => void },
) {
  const interruption = useInterruptionNotice()
  const stored = storedFamilyKey(STORED_FAMILIES.terminal, workspaceId)
  let link: TerminalLink | null = null
  let grid: TerminalGrid | null = null

  function forget(): void {
    link = null
    interruption.setAway(false)
    removeStored(stored)
  }

  function follow(terminalId: string, started?: StartedTerminal): void {
    link = openTerminal({
      workspaceId,
      terminalId,
      ...(started ? { started } : {}),
      decode,
      onOutput: screen.show,
      onSkipped: () => {
        screen.note('Some output is missing here', 'notice')
      },
      onLive: (live) => {
        interruption.setAway(!live)
        if (live) on.running()
      },
      onRefused: (error) => {
        screen.note(error, 'error')
      },
      onClosed: (reason) => {
        forget()
        on.ended(reason)
      },
    })
    if (grid) link.resize(grid.cols, grid.rows)
    writeStored(stored, terminalId)
  }

  return {
    interrupted: interruption.shown,
    /** The shell this tab had open before the page was loaded again. */
    known: () => readStored(stored),
    follow,
    close: () => {
      link?.close()
      forget()
    },
    type: (text: string) => {
      if (link && !link.isStaleAnswer(text)) link.write(encode(text))
    },
    resize: (size: TerminalGrid) => {
      grid = size
      link?.resize(size.cols, size.rows)
    },
  }
}

/**
 * One shell of the user on `screen`. It survives lost connections, server
 * restarts and a reload of the page; it ends with the view, or when the user
 * or the server ends it.
 */
export function useTerminalSession(workspaceId: string, screen: TerminalScreen) {
  const phase = ref<TerminalPhase>('starting')
  const message = ref('')
  let request: TerminalStart | null = null
  // Each start supersedes the previous one.
  let attempt = 0
  /** A start that got no answer is worth another one on the next connection. */
  let unanswered = false

  const shell = useShell(workspaceId, screen, {
    running: () => {
      phase.value = 'running'
    },
    ended: (reason) => {
      if (phase.value === 'restoring') {
        // Nothing of it was shown on this page.
        void start()
        return
      }
      phase.value = 'ended'
      message.value = terminalEnd(reason)
      screen.release()
    },
  })

  async function measure(): Promise<TerminalGrid> {
    const grid = await screen.measure()
    shell.resize(grid)
    return grid
  }

  function abandon(): void {
    attempt += 1
    request?.abandon()
    request = null
  }

  async function start(): Promise<void> {
    abandon()
    const current = attempt
    // The next shell goes on below the output of this one.
    if (phase.value === 'ended') screen.note(message.value, 'notice')
    phase.value = 'starting'
    unanswered = false
    try {
      // The runner sends the first output to this connection only.
      await whenConnected()
      const grid = await measure()
      if (current !== attempt) return
      request = requestTerminal(workspaceId, grid)
      const started = await request.started
      if (current !== attempt) return
      shell.follow(started.terminalId, started)
      screen.focus()
    } catch (error) {
      if (current !== attempt) return
      unanswered = isUnanswered(error)
      message.value = errorMessage(error)
      phase.value = 'failed'
    }
  }

  /** Come up with the shell this tab had open, or with a new one. */
  async function open(): Promise<void> {
    const known = shell.known()
    if (known === null) return start()
    phase.value = 'restoring'
    const current = attempt
    await measure()
    if (current === attempt) shell.follow(known)
  }

  // Leaving the room lets the server release the shell even if a close is lost.
  const leaveWorkspace = subscribeToWorkspace(workspaceId)
  const offReconnect = onReconnect(() => {
    // What the old connection asked for never arrives on this one.
    if (phase.value === 'starting' || (phase.value === 'failed' && unanswered)) void start()
  })
  onBeforeUnmount(() => {
    abandon()
    shell.close()
    offReconnect()
    leaveWorkspace()
  })

  return {
    phase: readonly(phase),
    /** Why there is no shell (any more). */
    message: readonly(message),
    /** What is typed waits for the connection; the screen stays. */
    interrupted: computed(() => phase.value === 'running' && shell.interrupted.value),
    open,
    start,
    type: shell.type,
    resize: shell.resize,
  }
}
