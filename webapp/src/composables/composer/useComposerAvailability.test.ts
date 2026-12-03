import { describe, expect, it } from 'vitest'
import { computed, ref } from 'vue'
import type { HarnessId } from '@opencuria/chat-core/harness'
import { useComposerAvailability } from './useComposerAvailability'
import type { ComposerRunState } from './useComposerAvailability'

function setup(initial: ComposerRunState = {}) {
  const run = ref<ComposerRunState>(initial)
  const text = ref('Fix the build')
  const scheduled = ref(false)
  const voiceBusy = ref(false)
  const sessionId = ref<string | null>(null)
  const harnessId = ref<HarnessId>('native')
  const model = ref('openrouter/model-big')
  const availability = useComposerAvailability({
    run: () => run.value,
    isScheduledTask: computed(() => scheduled.value),
    hasText: computed(() => text.value.trim().length > 0),
    voiceBusy,
    sessionId: () => sessionId.value,
    harnessId,
    model,
  })
  return { run, text, scheduled, voiceBusy, sessionId, model, availability }
}

describe('useComposerAvailability', () => {
  it('sends typed text and blocks sending while busy, dictating or without a model', () => {
    const { run, voiceBusy, model, availability } = setup()
    expect(availability.canSend.value).toBe(true)
    expect(availability.sendTitle.value).toBe('Send')

    voiceBusy.value = true
    expect(availability.canSend.value).toBe(false)
    voiceBusy.value = false
    run.value = { sending: true }
    expect(availability.canSend.value).toBe(false)
    run.value = {}
    model.value = ''
    expect(availability.canSend.value).toBe(false)
    expect(availability.sendTitle.value).toBe('Choose a model first')
  })

  it('steers a running chat: Stop when empty, pickers locked', () => {
    const { run, text, availability } = setup({ stoppable: true })
    expect(availability.steering.value).toBe(true)
    expect(availability.canStop.value).toBe(true)
    expect(availability.pickersLocked.value).toBe(true)
    expect(availability.sendTitle.value).toBe('Steer the agent')
    expect(availability.placeholder.value).toBe('Steer the agent…')
    expect(availability.primaryIsStop.value).toBe(false)
    text.value = ''
    expect(availability.primaryIsStop.value).toBe(true)
    run.value = { stoppable: true, stopping: true }
    expect(availability.canStop.value).toBe(false)
  })

  it('never steers in the scheduled task editor', () => {
    const { scheduled, availability } = setup({ stoppable: true })
    scheduled.value = true
    expect(availability.steering.value).toBe(false)
    expect(availability.placeholder.value).toBe(
      'Describe the work… Use / for skills and @ for context',
    )
  })
})
