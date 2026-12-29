/** Steers queued into a running turn and messages scheduled for later. */

import type { HarnessScheduledMessage, HarnessSteer } from '@opencuria/chat-core/harness'
import { hasDeliveredSteer } from '@opencuria/chat-core/harnessReducer'
import type { QueuedMessage, StopWatch } from '@opencuria/chat-core/withdrawnMessages'
import {
  ApiRequestError,
  isGone,
  isNoActiveRun,
  isRefused,
  unlessSent,
} from '@opencuria/client/api'
import {
  rescheduleHarnessMessage,
  scheduleHarnessMessage,
  sendHarnessScheduledMessage,
  steerHarnessSession,
  withdrawHarnessScheduledMessage,
  withdrawHarnessSteer,
} from '@/services/harness.api'
import { deliveryError, errorMessage } from '@opencuria/client/failures'
import { omitKeys } from '@/lib/records'
import { useNotificationStore } from '../notifications'
import { useUnsentMessageStore } from '../unsentMessages'
import type { HarnessActions, HarnessState, SendOptions } from './state'
import { harnessMessageIn } from '@opencuria/chat-core/harness'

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

  /** Queue the message; null when the chat has it already or it started a run of its own. */
  async function postSteer(
    sessionId: string,
    prompt: string,
    options: SendOptions,
    { id, asTurn, stop }: { id: string; asTurn: () => void; stop: StopWatch },
  ): Promise<HarnessSteer | null> {
    const input = { prompt, client_message_id: id, skill_ids: options.skillIds ?? [] }
    try {
      return await unlessSent(steerHarnessSession(sessionId, input))
    } catch (e: unknown) {
      if (!isNoActiveRun(e) || stop.isStopped()) throw e
    }
    // The run ended between the click and the request: the same message is a
    // regular turn now, which the transcript shows.
    asTurn()
    const session = await harness.trackUserTurn(sessionId, () =>
      harness.postTurn(sessionId, prompt, options, id),
    )
    if (session) harness.upsertSession(session)
    return null
  }

  /**
   * Send a message into the running turn. It is queued server-side and flows
   * into the run at the next step boundary. Resolves `true` when the message
   * was accepted: queued, or sent as a regular turn because the run had just
   * ended. Once the user stops the run, a message that did not join it goes back
   * to the composer like the queued ones.
   */
  async function steerSession(
    sessionId: string,
    prompt: string,
    options: SendOptions = {},
  ): Promise<boolean> {
    const written = { prompt, skillIds: options.skillIds }
    if (harness.handsBack(sessionId, written)) return false
    const unsent = useUnsentMessageStore()
    const revision = steerRevisions.get(sessionId) ?? 0
    const stop = harness.watchStop(sessionId)
    const answered = unsent.showWhileSending(sessionId, written)
    try {
      const steer = await unsent.deliver(sessionId, written, ({ id }) =>
        postSteer(sessionId, prompt, options, { id, asTurn: answered, stop }),
      )
      if (!steer) await harness.fetchParts(sessionId)
      else if (fillsGap(sessionId, revision, steer))
        setQueuedSteers(sessionId, [...(queuedSteers.value[sessionId] ?? []), steer])
      if (steer) stop.queued(steer)
      harness.settleWithdrawn(sessionId)
      return true
    } catch (e: unknown) {
      // Without a run only after a stop: the composer has the text again.
      if (!isNoActiveRun(e)) useNotificationStore().error('Steer failed', deliveryError(e))
      return false
    } finally {
      answered()
    }
  }

  /** Forget a queued steer the server no longer holds. */
  function dropSteer(sessionId: string, steerId: string): void {
    const queue = queuedSteers.value[sessionId] ?? []
    if (queue.some((item) => item.id === steerId)) {
      setQueuedSteers(
        sessionId,
        queue.filter((item) => item.id !== steerId),
      )
    }
  }

  return { setQueuedSteers, steerSession, dropSteer }
}

/** Messages scheduled for later, as the server lists them. */
function createScheduledLists({ sessions, scheduledMessages, scheduledRevisions }: HarnessState) {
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

  /** The server keeps the message: show it, if no socket snapshot landed since `revision`. */
  function showScheduled(
    sessionId: string,
    message: HarnessScheduledMessage,
    revision: number,
  ): void {
    if (!unchangedSince(sessionId, revision)) return
    if (!sessions.value.some((item) => item.id === sessionId)) return
    const others = (scheduledMessages.value[sessionId] ?? []).filter(({ id }) => id !== message.id)
    setScheduledMessages(sessionId, [...others, message])
  }

  return { setScheduledMessages, dropScheduledMessage, unchangedSince, showScheduled }
}

/** Scheduling a message and moving it to another time. */
function createScheduling(
  { scheduledMessages, scheduledRevisions }: HarnessState,
  harness: HarnessActions,
  lists: ReturnType<typeof createScheduledLists>,
) {
  const { setScheduledMessages, dropScheduledMessage, unchangedSince, showScheduled } = lists

  /**
   * Schedule a message for `sendAt`. The server then sends it like a typed
   * message: it steers a running turn or starts one with `options`. Resolves
   * `true` once the server has it.
   */
  async function scheduleMessage(
    sessionId: string,
    prompt: string,
    sendAt: Date,
    options: SendOptions = {},
  ): Promise<boolean> {
    const written = { prompt, skillIds: options.skillIds }
    if (harness.handsBack(sessionId, written)) return false
    const unsent = useUnsentMessageStore()
    const revision = scheduledRevisions.get(sessionId) ?? 0
    const answered = unsent.showWhileSending(sessionId, written)
    try {
      const message = await unsent.deliver(sessionId, written, ({ id }) =>
        unlessSent(
          scheduleHarnessMessage(sessionId, {
            ...harnessMessageIn(prompt, options, id),
            send_at: sendAt.toISOString(),
          }),
        ),
      )
      if (message) showScheduled(sessionId, message, revision)
      // An earlier try reached the server, and the message was sent since.
      else await harness.fetchParts(sessionId)
      return true
    } catch (e: unknown) {
      useNotificationStore().error('Scheduling failed', deliveryError(e))
      return false
    } finally {
      answered()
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

  return { scheduleMessage, rescheduleMessage }
}

/** Drops a message the server no longer holds from the list that shows it. */
type DropMessage = (sessionId: string, messageId: string) => void

/** Taking queued and scheduled messages back into the composer, or sending one right away. */
function createReleases(
  state: HarnessState,
  harness: HarnessActions,
  {
    dropSteer,
    dropScheduledMessage,
  }: { dropSteer: DropMessage; dropScheduledMessage: DropMessage },
) {
  /**
   * Take a message out of its queue: its text goes back to the chat's composer
   * unless it was sent meanwhile. Resolves `true` once it is out.
   */
  async function takeOut(
    sessionId: string,
    message: QueuedMessage | undefined,
    drop: DropMessage,
    request: (messageId: string) => Promise<QueuedMessage>,
  ): Promise<boolean> {
    if (!message || harness.sessionTransitioning(sessionId)) return false
    const ended = harness.beginWithdrawal(sessionId, [message])
    try {
      await request(message.id)
    } catch (e: unknown) {
      ended(isRefused(e) ? 'refused' : 'unknown')
      // It was sent, or a request before this one took it out: the chat tells.
      if (isGone(e)) drop(sessionId, message.id)
      else useNotificationStore().error('Withdraw failed', errorMessage(e))
      harness.settleWithdrawn(sessionId)
      return false
    }
    ended('taken out')
    drop(sessionId, message.id)
    return true
  }

  function withdrawSteer(sessionId: string, steerId: string): Promise<boolean> {
    const steer = state.queuedSteers.value[sessionId]?.find(({ id }) => id === steerId)
    return takeOut(sessionId, steer, dropSteer, (id) => withdrawHarnessSteer(sessionId, id))
  }

  function withdrawScheduledMessage(sessionId: string, messageId: string): Promise<boolean> {
    const message = state.scheduledMessages.value[sessionId]?.find(({ id }) => id === messageId)
    return takeOut(sessionId, message, dropScheduledMessage, (id) =>
      withdrawHarnessScheduledMessage(sessionId, id),
    )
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

  return { withdrawSteer, withdrawScheduledMessage, sendScheduledMessageNow }
}

export function createQueues(state: HarnessState, harness: HarnessActions) {
  const steers = createSteers(state, harness)
  const lists = createScheduledLists(state)
  const { setScheduledMessages, dropScheduledMessage } = lists
  return {
    ...steers,
    setScheduledMessages,
    dropScheduledMessage,
    ...createScheduling(state, harness, lists),
    ...createReleases(state, harness, { ...steers, dropScheduledMessage }),
  }
}
