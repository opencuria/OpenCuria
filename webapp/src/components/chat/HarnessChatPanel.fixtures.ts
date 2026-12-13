import { defineComponent } from 'vue'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

/** Stand-in for the composer: records props and turns setPrompt into a `prefill` event. */
export const HarnessChatInputStub = defineComponent({
  name: 'HarnessChatInput',
  props: {
    session: { type: Object, default: undefined },
    selection: { type: Object, default: undefined },
    run: { type: Object, default: undefined },
    uploadDrag: { type: Object, default: undefined },
    context: { type: Object, default: undefined },
  },
  emits: ['prefill', 'send', 'schedule', 'stop', 'update:harnessId', 'update:mode'],
  methods: {
    setPrompt(prompt: string, options?: { append?: boolean; focus?: boolean }): void {
      this.$emit('prefill', prompt, ...(options ? [options] : []))
    },
    uploadChatFiles(): Promise<void> {
      return Promise.resolve()
    },
  },
  template: '<div data-testid="harness-chat-input"><div data-testid="composer-card" /></div>',
})

export const stubs = {
  HarnessChatContainer: true,
  HarnessChatInput: HarnessChatInputStub,
  HarnessSheetStack: true,
}

export function makeSession(overrides: Partial<HarnessSession> = {}): HarnessSession {
  return buildHarnessSession({
    id: 'session-root',
    workspace_id: 'ws-1',
    title: 'root',
    model: 'm',
    ...overrides,
  })
}
