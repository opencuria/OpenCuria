/** Permission and question requests of the open chat, answered one at a time. */
import { computed, ref } from 'vue'
import type { HarnessPermissionResponse } from '@opencuria/chat-core/harness'
import { useHarnessStore } from '@/stores/harness'

export function useChatGateActions(canPrompt: () => boolean) {
  const harness = useHarnessStore()
  /** Requests whose answer is on its way; those of other chats do not wait for it. */
  const answering = ref<readonly string[]>([])

  const isAnswering = ({ request_id: id }: { request_id: string }) => answering.value.includes(id)
  const resolving = computed(() => harness.activePermissionRequests.some(isAnswering))
  const answeringQuestion = computed(() => harness.activeQuestionRequests.some(isAnswering))

  async function whileAnswering(requestId: string, answer: () => Promise<void>): Promise<void> {
    answering.value = [...answering.value, requestId]
    try {
      await answer()
    } finally {
      answering.value = answering.value.filter((id) => id !== requestId)
    }
  }

  async function resolvePermission(
    requestId: string,
    response: HarnessPermissionResponse,
  ): Promise<void> {
    const request = harness.activePermissionRequests.find((item) => item.request_id === requestId)
    if (!canPrompt() || !request) return
    await whileAnswering(requestId, () =>
      harness.resolvePermission(request.session_id, requestId, response),
    )
  }

  async function answerQuestion(
    requestId: string,
    answers: string[],
    skip: boolean,
  ): Promise<void> {
    const request = harness.activeQuestionRequests.find((item) => item.request_id === requestId)
    if (!canPrompt() || !request) return
    await whileAnswering(requestId, () =>
      harness.resolveQuestion(request.session_id, requestId, answers, skip),
    )
  }

  return {
    resolving,
    answeringQuestion,
    resolvePermission,
    submitQuestion: (requestId: string, answers: string[]) =>
      answerQuestion(requestId, answers, false),
    skipQuestion: (requestId: string) => answerQuestion(requestId, [], true),
  }
}
