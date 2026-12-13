/** Permission and question requests of the open chat, answered one at a time. */
import { ref } from 'vue'
import type { HarnessPermissionResponse } from '@opencuria/chat-core/harness'
import { useHarnessStore } from '@/stores/harness'

export function useChatGateActions(canPrompt: () => boolean) {
  const harness = useHarnessStore()
  const resolving = ref(false)
  const answeringQuestion = ref(false)

  async function resolvePermission(
    requestId: string,
    response: HarnessPermissionResponse,
  ): Promise<void> {
    const request = harness.activePermissionRequests.find((item) => item.request_id === requestId)
    if (!canPrompt() || !request) return
    resolving.value = true
    try {
      await harness.resolvePermission(request.session_id, request.request_id, response)
    } finally {
      resolving.value = false
    }
  }

  async function answerQuestion(
    requestId: string,
    answers: string[],
    skip: boolean,
  ): Promise<void> {
    const request = harness.activeQuestionRequests.find((item) => item.request_id === requestId)
    if (!canPrompt() || !request) return
    answeringQuestion.value = true
    try {
      if (skip) await harness.resolveQuestion(request.session_id, request.request_id, [], true)
      else await harness.resolveQuestion(request.session_id, request.request_id, answers)
    } finally {
      answeringQuestion.value = false
    }
  }

  async function submitQuestion(requestId: string, answers: string[]): Promise<void> {
    await answerQuestion(requestId, answers, false)
  }

  async function skipQuestion(requestId: string): Promise<void> {
    await answerQuestion(requestId, [], true)
  }

  return { resolving, answeringQuestion, resolvePermission, submitQuestion, skipQuestion }
}
