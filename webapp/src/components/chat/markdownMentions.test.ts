import { describe, expect, it } from 'vitest'
import type { ComposerToken } from '@opencuria/chat-core/composerTokens'
import { findTokenMatches, refreshMentionBadgeTones, renderMentionBadges } from './markdownMentions'

const image: ComposerToken = {
  kind: 'file',
  raw: '@file:/workspace/a.png',
  path: '/workspace/a.png',
  name: 'a.png',
  start: 0,
  end: 22,
}
const agent: ComposerToken = { kind: 'agent', raw: '@agent:plan', name: 'plan', start: 0, end: 11 }

function rendered(html: string): HTMLElement {
  const root = document.createElement('div')
  root.innerHTML = `<div data-md-html>${html}</div>`
  return root
}

describe('markdown mentions', () => {
  it('matches whole tokens only, left to right', () => {
    const text = `see ${image.raw}, (${agent.raw}) and x${agent.raw}`
    expect(findTokenMatches(text, [agent, image]).map((match) => match.token.kind)).toEqual([
      'file',
      'agent',
    ])
  })

  it('prefers the longer token where two start at the same place', () => {
    const short: ComposerToken = { ...agent, raw: '@agent:pl', name: 'pl' }
    expect(findTokenMatches(`${agent.raw} `, [short, agent])).toEqual([{ index: 0, token: agent }])
  })

  it('renders badges in prose, skips code, and reports rendered images', () => {
    const root = rendered(`<p>Look ${image.raw}</p><code>${agent.raw}</code>`)
    expect(renderMentionBadges(root, [image, agent], false)).toEqual([image])
    const badge = root.querySelector('[data-mention-badge="file"]')
    expect(badge?.getAttribute('title')).toBe('/workspace/a.png')
    expect(badge?.textContent).toBe('a.png')
    expect(root.querySelector('code')?.textContent).toBe(agent.raw)
  })

  it('switches badge tones for the primary prompt bubble', () => {
    const root = rendered(`<p>${agent.raw}</p>`)
    renderMentionBadges(root, [agent], false)
    refreshMentionBadgeTones(root, true)
    expect(root.querySelector('[data-mention-badge]')?.className).toContain('font-semibold')
  })
})
