/** Starts a shell for this page's connection. */
import {
  requestTerminal as request,
  type TerminalGrid,
  type TerminalStart,
} from '@opencuria/client/terminalStart'
import { closeTerminal, getConnectionId, onEvent } from './socket'
import { startTerminal } from './workspaces.api'

export function requestTerminal(workspaceId: string, grid: TerminalGrid): TerminalStart {
  return request(
    {
      terminal: {
        start: (id, cols, rows) => startTerminal(id, cols, rows, getConnectionId()),
        close: closeTerminal,
      },
      realtime: { on: onEvent },
    },
    workspaceId,
    grid,
  )
}
