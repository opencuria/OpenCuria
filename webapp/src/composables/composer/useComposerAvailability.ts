/** What the composer offers right now: send, steer, stop and the pickers. */
import { computed } from 'vue'
import type { ComputedRef, Ref } from 'vue'
import type { HarnessId } from '@opencuria/chat-core/harness'
import { isNewChatModelMissing } from '@opencuria/chat-core/harnessModels'

/** Run state around the composer. */
export interface ComposerRunState {
  /** Nothing can be sent or attached now (e.g. workspace not ready for prompts). */
  disabled?: boolean | undefined
  /** Nothing can be written either: it is not known where the text belongs. */
  locked?: boolean | undefined
  /** The chat's last message is on its way: another one waits, Stop does not. */
  sending?: boolean | undefined
  /**
   * A run is active. The composer stays editable and sends steer the running
   * turn; an empty composer shows Stop, typed text shows Send plus a compact
   * Stop. Model/mode pickers lock because they only apply at run start.
   */
  stoppable?: boolean | undefined
  stopping?: boolean | undefined
  /** Reason the composer is unavailable (shown below the card). */
  busyMessage?: string | undefined
}

export interface ComposerAvailabilitySource {
  run: () => ComposerRunState
  isScheduledTask: ComputedRef<boolean>
  hasText: ComputedRef<boolean>
  /** Voice capture blocks sending until it settles. */
  voiceBusy: Ref<boolean>
  sessionId: () => string | null | undefined
  harnessId: Ref<HarnessId>
  model: Ref<string>
}

export function useComposerAvailability(source: ComposerAvailabilitySource) {
  const run = computed(source.run)
  /** A new chat cannot start without a model; the backend would refuse it. */
  const modelMissing = computed(
    () =>
      !source.isScheduledTask.value &&
      !source.sessionId() &&
      !run.value.stoppable &&
      !run.value.stopping &&
      isNewChatModelMissing(source.harnessId.value, source.model.value),
  )
  const canSend = computed(
    () =>
      source.hasText.value &&
      !source.voiceBusy.value &&
      !run.value.disabled &&
      !run.value.sending &&
      !run.value.stopping &&
      !modelMissing.value,
  )
  const canStop = computed(() => Boolean(run.value.stoppable) && !run.value.stopping)
  /** A run is active in a chat composer: sends steer it instead of starting one. */
  const steering = computed(
    () =>
      (Boolean(run.value.stoppable) || Boolean(run.value.stopping)) &&
      !source.isScheduledTask.value,
  )
  /** Empty composer while steering: the primary action is Stop. */
  const primaryIsStop = computed(() => steering.value && !source.hasText.value)
  const sendTitle = computed(() => {
    if (steering.value) return 'Steer the agent'
    return modelMissing.value ? 'Choose a model first' : 'Send'
  })
  const pickersLocked = computed(() => Boolean(run.value.disabled) || steering.value)
  const placeholder = computed(() => {
    if (source.isScheduledTask.value) {
      return 'Describe the work… Use / for skills and @ for context'
    }
    return steering.value ? 'Steer the agent…' : 'Plan or Build, / for skills, @ for context'
  })
  return { canSend, canStop, steering, primaryIsStop, sendTitle, pickersLocked, placeholder }
}
