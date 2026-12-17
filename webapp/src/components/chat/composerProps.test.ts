import { describe, expect, it, vi } from 'vitest'
import { reactive, watchEffect } from 'vue'
import { flattenComposerProps } from './composerProps'

type GroupedProps = Parameters<typeof flattenComposerProps>[0]

describe('flattenComposerProps', () => {
  it('reruns a reader when its own field changes, not on fresh equal groups', () => {
    const props = reactive<GroupedProps>({
      session: { workspaceId: 'ws-1', sessionId: 'session-1' },
      selection: { model: 'model-a' },
      mentionControl: { activeIndex: 0 },
    })
    const { workspaceId, selection, mentions } = flattenComposerProps(props)
    const reader = vi.fn()
    watchEffect(
      () => {
        reader(selection.sessionId, selection.model, mentions.mentionActiveIndex)
      },
      { flush: 'sync' },
    )

    props.session = { workspaceId: 'ws-1', sessionId: 'session-1' }
    props.selection = { model: 'model-a' }
    props.mentionControl = { activeIndex: 0 }
    expect(reader).toHaveBeenCalledOnce()

    props.mentionControl = { activeIndex: 2 }
    props.selection = { model: 'model-b' }
    expect(reader).toHaveBeenLastCalledWith('session-1', 'model-b', 2)
    expect(workspaceId.value).toBe('ws-1')
    expect(mentions.workspaceId).toBe('ws-1')
  })

  it('reads absent groups as unset fields', () => {
    const props = reactive<GroupedProps>({})
    const { selection, mentions } = flattenComposerProps(props)
    expect(selection.sessionId).toBeUndefined()
    expect(selection.harnessId).toBeUndefined()
    expect(mentions.mentionControlled).toBe(false)
    expect(mentions.filesAvailable).toBeUndefined()

    props.task = { prompt: '', skillIds: [], filesAvailable: false, resetKey: 0 }
    props.mentionControl = { activeIndex: 1 }
    expect(mentions.filesAvailable).toBe(false)
    expect(mentions.mentionControlled).toBe(true)
  })
})
