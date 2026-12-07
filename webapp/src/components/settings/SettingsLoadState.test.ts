import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import SettingsLoadState from './SettingsLoadState.vue'

function mountState(loading: boolean, error: string | null) {
  return mount(SettingsLoadState, {
    props: { loading, error },
    slots: { default: '<p data-testid="content">Loaded</p>' },
    global: { stubs: { LoadingSpinner: { template: '<span data-testid="spinner" />' } } },
  })
}

describe('SettingsLoadState', () => {
  it('shows a spinner, then the error or the content', () => {
    const loading = mountState(true, 'ignored')
    expect(loading.find('[data-testid="spinner"]').exists()).toBe(true)
    expect(loading.text()).not.toContain('ignored')
    const failed = mountState(false, 'Could not load')
    expect(failed.text()).toBe('Could not load')
    expect(failed.find('[data-testid="content"]').exists()).toBe(false)
    expect(mountState(false, null).get('[data-testid="content"]').text()).toBe('Loaded')
  })
})
