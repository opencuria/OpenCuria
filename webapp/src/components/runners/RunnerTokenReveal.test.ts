import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { RunnerCreateResult } from '@opencuria/client/types/runners'

import RunnerTokenReveal from './RunnerTokenReveal.vue'

const config = vi.hoisted(() => ({ wsBaseUrl: 'https://opencuria.example.com' }))
vi.mock('@/services/config', () => ({
  getConfig: () => ({ apiBaseUrl: '/api/v1', wsBaseUrl: config.wsBaseUrl }),
}))

const CopyButtonStub = { name: 'CopyButton', props: ['text', 'label'], template: '<button />' }

function reveal(version = 'latest') {
  const result: RunnerCreateResult = {
    id: 'runner-1',
    name: 'Runner',
    api_token: 'secret-runner-token',
    control_plane_version: version,
  }
  return mount(RunnerTokenReveal, {
    props: { result, commandLabel: 'Run on the KVM host' },
    global: { stubs: { CopyButton: CopyButtonStub } },
  })
}

function copied(wrapper: ReturnType<typeof reveal>, label: string): unknown {
  return wrapper
    .findAllComponents(CopyButtonStub)
    .find((button) => button.props('label') === label)
    ?.props('text')
}

const PREFIX = 'curl -fsSL https://opencuria.dev/install.sh | sudo bash -s -- runner'

beforeEach(() => {
  config.wsBaseUrl = 'https://opencuria.example.com'
})

describe('RunnerTokenReveal', () => {
  it('shows the token once and the install command for this control plane', () => {
    const wrapper = reveal()
    expect(copied(wrapper, 'runner token')).toBe('secret-runner-token')
    expect(wrapper.text()).toContain('Run on the KVM host')
    expect(copied(wrapper, 'install command')).toBe(
      `${PREFIX} --url https://opencuria.example.com --token secret-runner-token`,
    )
  })

  it('passes the plain HTTP consent on to runners of an HTTP control plane', () => {
    config.wsBaseUrl = 'http://203.0.113.7'
    expect(copied(reveal(), 'install command')).toBe(
      `${PREFIX} --url http://203.0.113.7 --token secret-runner-token --insecure-http`,
    )
    config.wsBaseUrl = 'ws://203.0.113.7'
    expect(copied(reveal(), 'install command')).toMatch(/--insecure-http$/)
  })

  it('pins runners to the version of a pinned control plane', () => {
    expect(copied(reveal('v1.0.0'), 'install command')).toBe(
      `${PREFIX} --url https://opencuria.example.com --token secret-runner-token --version v1.0.0`,
    )
    expect(copied(reveal(''), 'install command')).not.toContain('--version')
  })

  it('falls back to the page origin without a configured URL', () => {
    config.wsBaseUrl = ''
    expect(copied(reveal(), 'install command')).toContain(`--url ${window.location.origin} `)
  })
})
