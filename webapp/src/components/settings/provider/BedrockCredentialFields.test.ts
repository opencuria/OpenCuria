import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import BedrockCredentialFields from './BedrockCredentialFields.vue'

const FIELDS = ['accessKeyId', 'secretAccessKey', 'sessionToken', 'bearerToken', 'region'] as const

function mountFields(authMethod: 'access_keys' | 'bearer') {
  const handlers = Object.fromEntries(
    [...FIELDS, 'authMethod'].map((field) => [
      `onUpdate:${field}`,
      (value: string) => wrapper.setProps({ [field]: value }),
    ]),
  )
  const wrapper = mount(BedrockCredentialFields, {
    props: {
      keepSecretPlaceholder: 'Leave blank to keep',
      authMethod,
      accessKeyId: '',
      secretAccessKey: '',
      sessionToken: '',
      bearerToken: '',
      region: '',
      ...handlers,
    },
  })
  return wrapper
}

describe('BedrockCredentialFields', () => {
  it('takes access keys and the region', async () => {
    const wrapper = mountFields('access_keys')
    expect(wrapper.find('#bedrock-bearer-token').exists()).toBe(false)
    await wrapper.get('#bedrock-access-key-id').setValue('AKIA1')
    await wrapper.get('#bedrock-secret-access-key').setValue('secret')
    await wrapper.get('#bedrock-session-token').setValue('session')
    await wrapper.get('#bedrock-region').setValue('eu-central-1')
    expect(wrapper.props()).toMatchObject({
      accessKeyId: 'AKIA1',
      secretAccessKey: 'secret',
      sessionToken: 'session',
      region: 'eu-central-1',
    })
    expect(wrapper.get('#bedrock-secret-access-key').attributes('placeholder')).toBe(
      'Leave blank to keep',
    )
  })

  it('takes a bearer token instead', async () => {
    const wrapper = mountFields('bearer')
    expect(wrapper.find('#bedrock-access-key-id').exists()).toBe(false)
    await wrapper.get('#bedrock-bearer-token').setValue('token')
    expect(wrapper.props('bearerToken')).toBe('token')
    expect(wrapper.get('#bedrock-bearer-token').attributes('type')).toBe('password')
  })
})
