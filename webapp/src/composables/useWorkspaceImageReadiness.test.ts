import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import type { CapturedImage, ImageDefinition } from '@opencuria/client/types/images'
import type { Runner } from '@opencuria/client/types/runners'
import {
  buildCapturedImage,
  buildImageDefinition,
  buildImageInstance,
  buildListedRunnerBuild,
} from '@opencuria/client/types/images.fixtures'
import { buildRunner } from '@opencuria/client/types/runners.fixtures'

import { useWorkspaceImageReadiness } from './useWorkspaceImageReadiness'

const runners = reactive({
  runners: [] as Runner[],
  error: null as string | null,
  fetchRunners: vi.fn(() => Promise.resolve()),
})
const images = reactive({
  imageDefinitions: [] as ImageDefinition[],
  runnerBuildsByDefinition: {},
  capturedImages: [] as CapturedImage[],
  error: null as string | null,
  definitionsError: null as string | null,
  fetchCapturedImages: vi.fn(() => Promise.resolve()),
  fetchImageDefinitionsWithBuilds: vi.fn(() => Promise.resolve()),
})
vi.mock('@/stores/runners', () => ({ useRunnerStore: () => runners }))
vi.mock('@/stores/images', () => ({ useImageStore: () => images }))

beforeEach(() => {
  Object.assign(runners, { runners: [], error: null })
  Object.assign(images, {
    imageDefinitions: [],
    runnerBuildsByDefinition: {},
    capturedImages: [],
    error: null,
    definitionsError: null,
  })
})

describe('useWorkspaceImageReadiness', () => {
  it('is ready once an image is built on an online runner', () => {
    const readiness = useWorkspaceImageReadiness()
    images.imageDefinitions = [buildImageDefinition({ id: 'def-1' })]
    expect(readiness.ready.value).toBe(false)
    expect(readiness.buildableDefinition.value?.id).toBe('def-1')
    runners.runners = [buildRunner({ id: 'runner-1', status: 'online' })]
    images.runnerBuildsByDefinition = {
      'def-1': [
        buildListedRunnerBuild({
          runner_id: 'runner-1',
          status: 'active',
          image_instance_id: 'instance-1',
        }),
      ],
    }
    expect(readiness.onlineRunner.value?.id).toBe('runner-1')
    expect(readiness.ready.value).toBe(true)
    expect(readiness.readyImages.value.map((image) => image.value)).toEqual(['definition:def-1'])
  })

  it('offers captured images with a ready version', () => {
    const readiness = useWorkspaceImageReadiness()
    runners.runners = [buildRunner({ id: 'runner-1' })]
    images.capturedImages = [
      buildCapturedImage({
        runner_id: 'runner-1',
        latest_id: 'v1',
        versions: [
          buildImageInstance({
            id: 'v1',
            status: 'ready',
            is_latest: true,
            source_runner_id: 'runner-1',
          }),
        ],
      }),
    ]
    expect(readiness.imageOptions.value.captured).toHaveLength(1)
    expect(readiness.ready.value).toBe(true)
  })

  it('reports the first list error as unknown readiness', () => {
    const readiness = useWorkspaceImageReadiness()
    expect(readiness.error.value).toBeNull()
    images.definitionsError = 'Definitions failed'
    runners.error = 'Runners failed'
    expect(readiness.error.value).toBe('Runners failed')
  })

  it('checks all three lists before it counts as checked', async () => {
    const readiness = useWorkspaceImageReadiness()
    expect(readiness.checked.value).toBe(false)
    await readiness.check()
    expect(runners.fetchRunners).toHaveBeenCalled()
    expect(images.fetchCapturedImages).toHaveBeenCalled()
    expect(images.fetchImageDefinitionsWithBuilds).toHaveBeenCalled()
    expect(readiness.checked.value).toBe(true)
  })
})
