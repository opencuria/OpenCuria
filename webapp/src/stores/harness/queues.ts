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
import { errorMessage } from '@/lib/utils'
import { omitKeys } from '@/lib/records'
import { useNotificationStore } from '../notifications'
import type { HarnessActions, HarnessState, SendOptions } from './state'
import { harnessMessageIn } from '@opencuria/chat-core/harness'

/** The message or steer is gone from the server (delivered, sent or withdrawn meanwhile). */
function isGone(error: unknown): boolean {
  return error instanceof ApiRequestError && error.status === 404
}

/** The run ended between the click and the steer request. */
function isNoActiveRun(error: unknown): boolean {
  return error instanceof ApiRequestError && error.status === 409 && error.code === 'no_active_run'
}

function bump(revisions: Map<string, number>, sessionId: string): void {
  revisions.set(sessionId, (revisions.get(sessionId) ?? 0) + 1)
}

/** Steers queued into a running turn. */
function createSteers(state: HarnessState, harness: HarnessActions) {
  const { sessions, messagesBySession, queuedSteers, steerRevisions } = state

  /** Replace a session's steer queue (idempotent snapshot semantics). */
  function setQueuedSteers(sessionId: string, steers: HarnessSteer[]): void {
    bump(steerRevisions, sessionId)
    if (steers.length === 0) queuedSteers.value = omitKeys(queuedSteers.value, sessionId)
    else queuedSteers.value[sessionId] = steers.map((steer) => ({ ...steer }))
  }

  /**
   * The socket snapshot normally lands first; a late response only fills the
   * gap. A newer snapshot (delivery, discard, abort) or an already delivered
   * steer must never be resurrected by it.
   */
  function fillsGap(sessionId: string, revision: number, steer: HarnessSteer): boolean {
    return (
      revision === (steerRevisions.get(sessionId) ?? 0) &&
      sessions.value.some((item) => item.id === sessionId) &&
      !(queuedSteers.value[sessionId] ?? []).some((item) => item.id === steer.id) &&
      !hasDeliveredSteer(messagesBySession.value[sessionId] ?? [], steer.id)
    )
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
    options: SendOptions = {},
  ): Promise<boolean> {
    if (harness.sessionTransitioning(sessionId)) return false
    const notifications = useNotificationStore()
    const revision = steerRevisions.get(sessionId) ?? 0
    try {
      const steer = await steerHarnessSession(sessionId, {
        prompt,
        skill_ids: options.skillIds ?? [],
      })
      if (fillsGap(sessionId, revision, steer)) {
        setQueuedSteers(sessionId, [...(queuedSteers.value[sessionId] ?? []), steer])
      }
      return true
    } catch (e: unknown) {
      // The run ended between the click and the request: send a regular turn.
      if (isNoActiveRun(e)) return harness.sendMessage(sessionId, prompt, options)
      notifications.error('Steer failed', errorMessage(e))
      return false
    }
  }

  function dropLocalSteer(sessionId: string, steerId: string): void {
    const queue = queuedSteers.value[sessionId] ?? []
    if (queue.some((item) => item.id === steerId)) {
      setQueuedSteers(
        sessionId,
        queue.filter((item) => item.id !== steerId),
      )
    }
  }

  /**
   * Withdraw a queued steer. Resolves with it to put back into the composer,
   * or `null` when it was already delivered (or the call failed).
   */
  async function withdrawSteer(sessionId: string, steerId: string): Promise<HarnessSteer | null> {
    if (harness.sessionTransitioning(sessionId)) return null
    const notifications = useNotificationStore()
    try {
      const steer = await withdrawHarnessSteer(sessionId, steerId)
      dropLocalSteer(sessionId, steerId)
      return steer
    } catch (e: unknown) {
      // Delivered in the meantime: it is part of the run now, not queued.
      if (isGone(e)) dropLocalSteer(sessionId, steerId)
      else notifications.error('Withdraw failed', errorMessage(e))
      return null
    }
  }

  return { setQueuedSteers, steerSession, withdrawSteer }
}

/** Messages scheduled for later, as the server lists them. */
function createScheduledMessages(state: HarnessState, harness: HarnessActions) {
  const { sessions, scheduledMessages, scheduledRevisions } = state

  /** Replace a session's scheduled messages (idempotent snapshot semantics). */
  function setScheduledMessages(sessionId: string, messages: HarnessScheduledMessage[]): void {
    bump(scheduledRevisions, sessionId)
    if (messages.length === 0)
      scheduledMessages.value = omitKeys(scheduledMessages.value, sessionId)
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

  /** No newer snapshot landed since `revision` (they are never overwritten by a response). */
  function unchangedSince(sessionId: string, revision: number): boolean {
    return revision === (scheduledRevisions.get(sessionId) ?? 0)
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
        ...harnessMessageIn(prompt, options),
        send_at: sendAt.toISOString(),
      })
      const messages = scheduledMessages.value[sessionId] ?? []
      // The socket snapshot normally lands first; only fill the gap.
      if (
        unchangedSince(sessionId, revision) &&
        sessions.value.some((item) => item.id === sessionId) &&
        !messages.some((item) => item.id === message.id)
      ) {
        setScheduledMessages(sessionId, [...messages, message])
      }
      return true
    } catch (e: unknown) {
      notifications.error('Scheduling failed', errorMessage(e))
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
      if (unchangedSince(sessionId, revision) && messages.some((item) => item.id === messageId)) {
        setScheduledMessages(
          sessionId,
          messages.map((item) => (item.id === messageId ? updated : item)),
        )
      }
      return true
    } catch (e: unknown) {
      // Sent or withdrawn in the meantime.
      if (isGone(e)) dropScheduledMessage(sessionId, messageId)
      const reason = isGone(e) ? 'The message is no longer scheduled.' : errorMessage(e)
      notifications.error('Rescheduling failed', reason)
      return false
    }
  }

  return { setScheduledMessages, dropScheduledMessage, scheduleMessage, rescheduleMessage }
}

/** Taking a scheduled message back into the composer, or sending it right away. */
function createScheduledReleases(
  harness: HarnessActions,
  dropScheduledMessage: (sessionId: string, messageId: string) => void,
) {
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
      return { content: message.content, skillIds: message.skill_ids }
    } catch (e: unknown) {
      // Sent in the meantime: it is part of the chat now, not scheduled.
      if (isGone(e)) dropScheduledMessage(sessionId, messageId)
      else notifications.error('Withdraw failed', errorMessage(e))
      return null
    }
  }

  /** Already on its way (its own time or a second click): not a failure. */
  function isAlreadySending(error: unknown): boolean {
    return error instanceof ApiRequestError && error.code === 'scheduled_message_sending'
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
        // Sent or withdrawn in the meantime: nothing left to send.
        if (isGone(e)) dropScheduledMessage(sessionId, messageId)
        else if (!isAlreadySending(e)) notifications.error('Sending failed', errorMessage(e))
        return false
      }
    })
  }

  return { withdrawScheduledMessage, sendScheduledMessageNow }
}

export function createQueues(state: HarnessState, harness: HarnessActions) {
  const scheduled = createScheduledMessages(state, harness)
  return {
    ...createSteers(state, harness),
    ...scheduled,
    ...createScheduledReleases(harness, scheduled.dropScheduledMessage),
  }
}
