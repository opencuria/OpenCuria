/** Steers queued into a running turn and messages scheduled for later. */

import type { HarnessScheduledMessage, HarnessSteer } from '@opencuria/chat-core/harness'
import { hasDeliveredSteer } from '@opencuria/chat-core/harnessReducer'
import { ApiRequestError } from '@opencuria/client/api'
import {
  rescheduleHarnessMessage,
  scheduleHarnessMessage,
  sendHarnessScheduledMessage,
  steerHarnessSession,
  withdrawHarnessScheduledMessage,
  withdrawHarnessSteer,
} from '@/services/harness.api'
import { useNotificationStore } from '../notifications'
import type { HarnessActions, HarnessState, SendOptions } from './state'

export function createQueues(state: HarnessState, harness: HarnessActions) {
  const {
    sessions,
    messagesBySession,
    queuedSteers,
    scheduledMessages,
    steerRevisions,
    scheduledRevisions,
  } = state

  /** Replace a session's steer queue (idempotent snapshot semantics). */
  function setQueuedSteers(sessionId: string, steers: HarnessSteer[]): void {
    steerRevisions.set(sessionId, (steerRevisions.get(sessionId) ?? 0) + 1)
    if (steers.length === 0) delete queuedSteers.value[sessionId]
    else queuedSteers.value[sessionId] = steers.map((steer) => ({ ...steer }))
  }

  /**
   * Send a message into the running turn. It is queued server-side and flows
   * into the run at the next step boundary. Resolves `true` when the message
   * was accepted (queued, or sent as a normal prompt because the run had just
   * ended) and `false` when it failed so the composer can keep the text.
   */
  async function steerSession(
    sessionId: string,
    prompt: string,
    fallback: SendOptions = {},
  ): Promise<boolean> {
    if (harness.sessionTransitioning(sessionId)) return false
    const notifications = useNotificationStore()
    const revision = steerRevisions.get(sessionId) ?? 0
    try {
      const steer = await steerHarnessSession(sessionId, prompt)
      const queue = queuedSteers.value[sessionId] ?? []
      // The socket snapshot normally lands first; only fill the gap. A newer
      // snapshot (delivery, discard, abort) or an already delivered steer
      // must never be resurrected by this late response.
      if (
        revision === (steerRevisions.get(sessionId) ?? 0) &&
        sessions.value.some((item) => item.id === sessionId) &&
        !queue.some((item) => item.id === steer.id) &&
        !hasDeliveredSteer(messagesBySession.value[sessionId] ?? [], steer.id)
      ) {
        setQueuedSteers(sessionId, [...queue, steer])
      }
      return true
    } catch (e: unknown) {
      // The run ended between the click and the request: send a regular turn.
      if (e instanceof ApiRequestError && e.status === 409 && e.code === 'no_active_run') {
        return harness.sendMessage(sessionId, prompt, fallback)
      }
      notifications.error('Steer failed', e instanceof Error ? e.message : 'Unknown error')
      return false
    }
  }

  /**
   * Withdraw a queued steer. Resolves with its text to put back into the
   * composer, or `null` when it was already delivered (or the call failed).
   */
  async function withdrawSteer(sessionId: string, steerId: string): Promise<string | null> {
    if (harness.sessionTransitioning(sessionId)) return null
    const notifications = useNotificationStore()
    const dropLocal = (): void => {
      const queue = queuedSteers.value[sessionId] ?? []
      if (queue.some((item) => item.id === steerId)) {
        setQueuedSteers(
          sessionId,
          queue.filter((item) => item.id !== steerId),
        )
      }
    }
    try {
      const steer = await withdrawHarnessSteer(sessionId, steerId)
      dropLocal()
      return steer.content
    } catch (e: unknown) {
      if (e instanceof ApiRequestError && e.status === 404) {
        // Delivered in the meantime: it is part of the run now, not queued.
        dropLocal()
        return null
      }
      notifications.error('Withdraw failed', e instanceof Error ? e.message : 'Unknown error')
      return null
    }
  }

  /** Replace a session's scheduled messages (idempotent snapshot semantics). */
  function setScheduledMessages(sessionId: string, messages: HarnessScheduledMessage[]): void {
    scheduledRevisions.set(sessionId, (scheduledRevisions.get(sessionId) ?? 0) + 1)
    if (messages.length === 0) delete scheduledMessages.value[sessionId]
    else scheduledMessages.value[sessionId] = messages.map((message) => ({ ...message }))
  }

  /** Forget a scheduled message the server no longer holds. */
  function dropScheduledMessage(sessionId: string, messageId: string): void {
    const messages = scheduledMessages.value[sessionId] ?? []
    if (messages.some((item) => item.id === messageId)) {
      setScheduledMessages(
        sessionId,
        messages.filter((item) => item.id !== messageId),
      )
    }
  }

  /**
   * Schedule a message for `sendAt`. The server then sends it like a typed
   * message: it steers a running turn or starts one with `options`. Resolves
   * `false` when it failed so the composer can keep the text.
   */
  async function scheduleMessage(
    sessionId: string,
    prompt: string,
    sendAt: Date,
    options: SendOptions = {},
  ): Promise<boolean> {
    if (harness.sessionTransitioning(sessionId)) return false
    const notifications = useNotificationStore()
    const revision = scheduledRevisions.get(sessionId) ?? 0
    try {
      const message = await scheduleHarnessMessage(sessionId, {
        prompt,
        send_at: sendAt.toISOString(),
        mode: options.mode,
        model: options.model,
        reasoning_effort: options.reasoningEffort,
        skill_ids: options.skillIds,
      })
      const messages = scheduledMessages.value[sessionId] ?? []
      // The socket snapshot normally lands first; only fill the gap. A newer
      // snapshot (sent, withdrawn) must never be overwritten by this response.
      if (
        revision === (scheduledRevisions.get(sessionId) ?? 0) &&
        sessions.value.some((item) => item.id === sessionId) &&
        !messages.some((item) => item.id === message.id)
      ) {
        setScheduledMessages(sessionId, [...messages, message])
      }
      return true
    } catch (e: unknown) {
      notifications.error('Scheduling failed', e instanceof Error ? e.message : 'Unknown error')
      return false
    }
  }

  /** Move a scheduled message to `sendAt`; a failed one becomes pending again. */
  async function rescheduleMessage(
    sessionId: string,
    messageId: string,
    sendAt: Date,
  ): Promise<boolean> {
    if (harness.sessionTransitioning(sessionId)) return false
    const notifications = useNotificationStore()
    const revision = scheduledRevisions.get(sessionId) ?? 0
    try {
      const updated = await rescheduleHarnessMessage(sessionId, messageId, sendAt.toISOString())
      const messages = scheduledMessages.value[sessionId] ?? []
      if (
        revision === (scheduledRevisions.get(sessionId) ?? 0) &&
        messages.some((item) => item.id === messageId)
      ) {
        setScheduledMessages(
          sessionId,
          messages.map((item) => (item.id === messageId ? updated : item)),
        )
      }
      return true
    } catch (e: unknown) {
      if (e instanceof ApiRequestError && e.status === 404) {
        // Sent or withdrawn in the meantime.
        dropScheduledMessage(sessionId, messageId)
        notifications.error('Rescheduling failed', 'The message is no longer scheduled.')
        return false
      }
      notifications.error('Rescheduling failed', e instanceof Error ? e.message : 'Unknown error')
      return false
    }
  }

  /**
   * Withdraw a scheduled message. Resolves with its text and skills to put
   * back into the composer, or `null` when it is gone (or the call failed).
   */
  async function withdrawScheduledMessage(
    sessionId: string,
    messageId: string,
  ): Promise<{ content: string; skillIds: string[] } | null> {
    if (harness.sessionTransitioning(sessionId)) return null
    const notifications = useNotificationStore()
    try {
      const message = await withdrawHarnessScheduledMessage(sessionId, messageId)
      dropScheduledMessage(sessionId, messageId)
      return { content: message.content, skillIds: message.skill_ids ?? [] }
    } catch (e: unknown) {
      if (e instanceof ApiRequestError && e.status === 404) {
        // Sent in the meantime: it is part of the chat now, not scheduled.
        dropScheduledMessage(sessionId, messageId)
        return null
      }
      notifications.error('Withdraw failed', e instanceof Error ? e.message : 'Unknown error')
      return null
    }
  }

  /**
   * Send a scheduled message now, exactly as at its time. A refused delivery
   * keeps the message with its reason (the server publishes it).
   */
  function sendScheduledMessageNow(sessionId: string, messageId: string): Promise<boolean> {
    return harness.trackUserTurn(sessionId, async () => {
      if (harness.sessionTransitioning(sessionId)) return false
      const notifications = useNotificationStore()
      try {
        const session = await sendHarnessScheduledMessage(sessionId, messageId)
        harness.upsertSession(session)
        dropScheduledMessage(sessionId, messageId)
        await harness.fetchParts(sessionId)
        return true
      } catch (e: unknown) {
        if (e instanceof ApiRequestError && e.status === 404) {
          // Sent or withdrawn in the meantime: nothing left to send.
          dropScheduledMessage(sessionId, messageId)
          return false
        }
        // Already on its way (its own time or a second click): not a failure.
        if (e instanceof ApiRequestError && e.code === 'scheduled_message_sending') return false
        notifications.error('Sending failed', e instanceof Error ? e.message : 'Unknown error')
        return false
      }
    })
  }

  return {
    setQueuedSteers,
    steerSession,
    withdrawSteer,
    setScheduledMessages,
    dropScheduledMessage,
    scheduleMessage,
    rescheduleMessage,
    withdrawScheduledMessage,
    sendScheduledMessageNow,
  }
}
