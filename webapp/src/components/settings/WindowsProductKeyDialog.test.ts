import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { WindowsProductKey } from '@opencuria/client/types/windowsLicensing'

import { dialogStubs } from '@/components/ui/stubs.fixtures'
import WindowsProductKeyDialog from './WindowsProductKeyDialog.vue'
import { productKey } from './windowsKeys.fixtures'

const KEY = 'abcde-12345-fghij-67890-klmno'

function mountDialog(editing: WindowsProductKey | null = null, saving = false) {
  return mount(WindowsProductKeyDialog, {
    props: { open: true, productKey: editing, saving },
    global: { stubs: dialogStubs },
  })
}

function submit(wrapper: ReturnType<typeof mountDialog>) {
  return wrapper.get('form').trigger('submit')
}

function canSubmit(wrapper: ReturnType<typeof mountDialog>): boolean {
  return wrapper.get('[data-testid="windows-key-submit"]').attributes('disabled') === undefined
}

describe('WindowsProductKeyDialog', () => {
  it('adds a well-formed key in upper case with its label and seats', async () => {
    const wrapper = mountDialog()
    expect(canSubmit(wrapper)).toBe(false)
    await wrapper.get('#windows-key-value').setValue('not-a-key')
    expect(wrapper.text()).toContain('Enter the 25-character key')
    await wrapper.get('#windows-key-value').setValue(` ${KEY} `)
    await wrapper.get('#windows-key-label').setValue(' Lab ')
    await wrapper.get('#windows-key-seats').setValue('5')
    expect(canSubmit(wrapper)).toBe(true)
    await submit(wrapper)
    expect(wrapper.emitted('create')).toEqual([
      [{ product_key: KEY.toUpperCase(), label: 'Lab', seats: 5 }],
    ])
  })

  it('needs a whole number of seats, at least the seats in use', async () => {
    const wrapper = mountDialog(productKey({ used_seats: 2 }))
    expect(wrapper.find('#windows-key-value').exists()).toBe(false)
    expect(wrapper.text()).toContain('Key ending in ABCDE.')
    await wrapper.get('#windows-key-seats').setValue('1')
    expect(wrapper.text()).toContain('2 seats are in use.')
    await wrapper.get('#windows-key-seats').setValue('2.5')
    expect(wrapper.text()).toContain('Enter a whole number of seats.')
    expect(canSubmit(wrapper)).toBe(false)
    await submit(wrapper)
    expect(wrapper.emitted('update')).toBeUndefined()
  })

  it('sends only the changed fields of a key and closes when nothing changed', async () => {
    const wrapper = mountDialog(productKey())
    await submit(wrapper)
    expect(wrapper.emitted('update:open')).toEqual([[false]])
    await wrapper.get('#windows-key-seats').setValue('4')
    await submit(wrapper)
    await wrapper.get('#windows-key-label').setValue('Renamed')
    await submit(wrapper)
    expect(wrapper.emitted('update')).toEqual([[{ seats: 4 }], [{ label: 'Renamed', seats: 4 }]])
  })

  it('starts fresh each time it opens and ignores submits while saving', async () => {
    const wrapper = mountDialog(null, true)
    await wrapper.get('#windows-key-value').setValue(KEY)
    await submit(wrapper)
    expect(wrapper.emitted('create')).toBeUndefined()
    await wrapper.setProps({ open: false })
    await wrapper.setProps({ open: true, productKey: productKey({ label: 'Old' }) })
    expect((wrapper.get('#windows-key-label').element as HTMLInputElement).value).toBe('Old')
    expect((wrapper.get('#windows-key-seats').element as HTMLInputElement).value).toBe('3')
  })
})
