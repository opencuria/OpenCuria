import { afterEach, describe, expect, it, vi } from 'vitest'
import { buildVoiceSettings, buildVoiceTranscript } from '@opencuria/client/types/voice.fixtures'

import { requestBody, requests, stubFetch, stubHangingFetch } from './api.fixtures'
import { getVoiceConfig, getVoiceSettings, saveVoiceRecording, transcribeVoice } from './voice.api'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('voice API', () => {
  it('reads organization and workspace voice settings', async () => {
    const settings = buildVoiceSettings({ available: false, reason: 'No speech model' })
    const fetchMock = stubFetch(settings)
    await expect(getVoiceSettings()).resolves.toEqual(settings)
    await expect(getVoiceConfig('ws/1')).resolves.toEqual(settings)
    expect(requests(fetchMock)).toEqual([
      ['/api/v1/voice/config/', 'GET'],
      ['/api/v1/workspaces/ws%2F1/voice/config/', 'GET'],
    ])
  })

  it('transcribes and saves recordings in the workspace', async () => {
    const transcript = buildVoiceTranscript({ text: 'Hello' })
    const fetchMock = stubFetch(transcript)
    const audio = { audio_base64: 'UklGRg==', duration_ms: 900, mime_type: 'audio/webm' }
    await expect(transcribeVoice('ws', audio)).resolves.toEqual(transcript)
    stubFetch({ path: '/workspace/.opencuria/recordings/r1.json' })
    await expect(
      saveVoiceRecording('ws', {
        recording_id: 'r1',
        duration_ms: 900,
        frames: [],
        pointers: [],
        segments: [],
        text: 'Hello',
        timing: 'provider',
      }),
    ).resolves.toEqual({ path: '/workspace/.opencuria/recordings/r1.json' })
    expect(requests(fetchMock)).toEqual([['/api/v1/workspaces/ws/voice/transcribe/', 'POST']])
    expect(requestBody(fetchMock)).toEqual(audio)
  })

  it('stops a dictation the caller cancels', async () => {
    const fetchMock = stubHangingFetch()
    const controller = new AbortController()
    const pending = transcribeVoice(
      'ws',
      { audio_base64: '', duration_ms: 0, mime_type: 'audio/webm' },
      controller.signal,
    )
    controller.abort()
    await expect(pending).rejects.toBeDefined()
    expect(fetchMock.mock.calls[0]?.[1]?.signal?.aborted).toBe(true)
  })
})
