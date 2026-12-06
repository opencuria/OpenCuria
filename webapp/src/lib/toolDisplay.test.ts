import { describe, expect, it } from 'vitest'
import { FileText, Lightbulb, Monitor, Search, Terminal, Wrench } from '@lucide/vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'

import { toolDisplayIcon } from './toolDisplay'

function part(overrides: Partial<HarnessPart>): HarnessPart {
  return {
    id: 'p',
    session_id: 's',
    type: 'tool',
    state: 'completed',
    title: '',
    output: '',
    ...overrides,
  }
}

describe('toolDisplayIcon', () => {
  it('picks the icon of the tool, case-insensitively', () => {
    expect(toolDisplayIcon(part({ tool: 'bash' }))).toBe(Terminal)
    expect(toolDisplayIcon(part({ tool: 'Read' }))).toBe(FileText)
    expect(toolDisplayIcon(part({ tool: 'grep' }))).toBe(Search)
    // Reloaded parts name their tool in the input only.
    expect(toolDisplayIcon(part({ input: { tool: 'websearch' } }))).toBe(Search)
  })

  it('shows Computer Use, reasoning and unknown tools distinctly', () => {
    expect(toolDisplayIcon(part({ tool: 'mcp_computer-use_cua_repl_js' }))).toBe(Monitor)
    expect(toolDisplayIcon(part({ type: 'reasoning' }))).toBe(Lightbulb)
    expect(toolDisplayIcon(part({ tool: 'mcp_github_create_issue' }))).toBe(Wrench)
    expect(toolDisplayIcon(part({}))).toBe(Wrench)
  })
})
