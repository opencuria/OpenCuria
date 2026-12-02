import type { HarnessSession } from '@opencuria/chat-core/harness'

/** Stand-in for the composer: records props and turns setPrompt into a `prefill` event. */
export const HarnessChatInputStub = {
  name: 'HarnessChatInput',
  template: '<div data-testid="harness-chat-input"><div data-testid="composer-card" /></div>',
  props: [
    'disabled',
    'workspaceId',
    'sessionId',
    'uploadDrag',
    'stoppable',
    'stopping',
    'stopOnly',
    'harnessId',
    'engineLocked',
    'sessionModel',
    'mode',
    'model',
    'effort',
    'busyMessage',
    'contextUsed',
    'contextLimit',
  ],
  emits: ['prefill', 'send', 'schedule', 'stop', 'update:harnessId', 'update:mode'],
  methods: {
    setPrompt(prompt: string, options?: { append?: boolean; focus?: boolean }) {
      ;(this as unknown as { $emit: (event: string, ...args: unknown[]) => void }).$emit(
        'prefill',
        prompt,
        ...(options ? [options] : []),
      )
    },
    uploadChatFiles(_files: File[] | FileList) {
      return Promise.resolve()
    },
  },
}

export const stubs = {
  HarnessChatContainer: true,
  HarnessChatInput: HarnessChatInputStub,
  HarnessSheetStack: true,
}

export function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return {
    summary: '',
    reasoning_effort: '',
    skill_ids: [],
    unread: false,
    manual_unread: false,
    needs_attention: false,
    attention_kind: '',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    id: 'session-root',
    workspace_id: 'ws-1',
    harness_id: 'native',
    parent_id: null,
    title: 'root',
    mode: 'build',
    agent_name: 'build',
    model: 'm',
    status: 'idle',
    cost: 0,
    tokens: {},
    ...overrides,
  }
}
