import { describe, expect, it } from 'vitest'

import type { HarnessMessage, HarnessPart } from '@opencuria/chat-core/harness'
import { resolveMessageContextTokens, resolveSessionUsedTokens } from './sessionContextUsage'

function makePart(overrides: Partial<HarnessPart> = {}): HarnessPart {
  return {
    id: 'part-1',
    session_id: 'session-1',
    type: 'step-finish',
    state: 'completed',
    title: '',
    output: '',
    ...overrides,
  }
}

function makeMessage(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'msg-1',
    session_id: 'session-1',
    role: 'assistant',
    content: 'done',
    parts: [],
    ...overrides,
  }
}

describe('resolveMessageContextTokens', () => {
  it('prefers the last step-finish part over message totals', () => {
    const tokens = resolveMessageContextTokens(
      makeMessage({
        tokens: { prompt: 900, completion: 100 },
        parts: [
          makePart({
            id: 's1',
            meta: { tokens: { prompt_tokens: 40, completion_tokens: 10 } },
          }),
          makePart({
            id: 's2',
            meta: { tokens: { prompt: 30, completion: 5 } },
          }),
        ],
      }),
    )
    expect(tokens).toEqual({ prompt: 30, completion: 5, used: 35 })
  })

  it('uses the last compact timeline step, not accumulated message totals', () => {
    const usage = resolveSessionUsedTokens([
      makeMessage({
        model: 'chatgpt/gpt-6.1-sol',
        tokens: { prompt: 300_000, completion: 15_000, total: 315_000 },
        parts: [
          makePart({
            id: 's1',
            meta: {},
            display: { step: 1, tokens: { prompt_tokens: 120_000, completion_tokens: 6_000 } },
          }),
          makePart({
            id: 's2',
            meta: {},
            display: {
              step: 2,
              tokens: { prompt_tokens: 180_000, completion_tokens: 9_000, total_tokens: 189_000 },
            },
          }),
        ],
      }),
    ])
    expect(usage).toEqual({
      used: 189_000,
      promptTokens: 180_000,
      completionTokens: 9_000,
    })
  })

  it('ignores malformed or non-finite timeline usage without using accumulated totals', () => {
    for (const tokens of [
      undefined,
      'invalid',
      { prompt_tokens: NaN, completion_tokens: Infinity },
    ]) {
      const usage = resolveMessageContextTokens(
        makeMessage({
          tokens: { prompt: 900, completion: 100 },
          parts: [makePart({ display: { tokens } })],
        }),
      )
      expect(usage).toEqual({ prompt: 0, completion: 0, used: 0 })
    }
  })
})

describe('runtime context', () => {
  it.each(['meta', 'display'] as const)(
    'uses Codex runtime context from %s instead of cumulative tokens',
    (source) => {
      const usage = resolveSessionUsedTokens([
        makeMessage({
          tokens: { prompt: 300_000, completion: 15_000, total: 315_000 },
          parts: [
            makePart({
              [source]: {
                tokens: { prompt_tokens: 300_000, completion_tokens: 15_000 },
                context: {
                  prompt_tokens: 50_000,
                  completion_tokens: 1500,
                  total_tokens: 51_500,
                  context_length: 258_400,
                },
              },
            }),
          ],
        }),
      ])
      expect(usage).toEqual({
        used: 51_500,
        limit: 258_400,
        promptTokens: 50_000,
        completionTokens: 1500,
      })
    },
  )

  it('uses live context on the running step before an answer completes', () => {
    expect(
      resolveSessionUsedTokens([
        makeMessage({
          parts: [
            makePart({
              type: 'step-start',
              state: 'running',
              meta: {
                context: {
                  prompt_tokens: 50_000,
                  completion_tokens: 1500,
                  context_length: 258_400,
                },
              },
            }),
          ],
        }),
      ]),
    ).toEqual({
      used: 51_500,
      promptTokens: 50_000,
      completionTokens: 1500,
      limit: 258_400,
    })
  })

  it.each([null, 'invalid', { total_tokens: Infinity, context_length: NaN }])(
    'keeps the existing token fallback for malformed context: %s',
    (context) => {
      expect(
        resolveMessageContextTokens(
          makeMessage({
            parts: [
              makePart({
                meta: {
                  context,
                  tokens: { prompt_tokens: 40, completion_tokens: 10 },
                },
              }),
            ],
          }),
        ),
      ).toEqual({ prompt: 40, completion: 10, used: 50 })
    },
  )
})
