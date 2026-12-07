import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive, ref } from 'vue'

import { sidebarChatTargetKey } from '@/stores/workspaceLayout'
import AppSidebar from './AppSidebar.vue'

const sidebarOpen = ref(true)
const layout = reactive({
  leftWidth: 256,
  leftChatDocked: false,
  leftMinimum: 240,
  leftMaxWidth: 480,
  navigationOpen: true,
  setLeftWidth: vi.fn((width: number) => {
    layout.leftWidth = width
  }),
  persistLeftWidth: vi.fn(),
  resetLeftWidth: vi.fn(),
})

vi.mock('@/stores/workspaceLayout', () => ({
  sidebarChatTargetKey: Symbol('sidebarChatTarget'),
  useWorkspaceLayoutStore: () => layout,
}))
vi.mock('@/components/ui/sidebar', () => ({
  useSidebar: () => ({ open: sidebarOpen }),
  SidebarRail: { template: '<div data-testid="rail" />' },
}))

function mountSidebar(target = ref<HTMLElement | null>(null)) {
  return mount(AppSidebar, {
    attachTo: document.body,
    global: {
      provide: { [sidebarChatTargetKey as symbol]: target },
      stubs: {
        ChatSidebar: { template: '<nav data-testid="chat-sidebar"><slot name="rail" /></nav>' },
      },
    },
  })
}

function handle(wrapper: ReturnType<typeof mountSidebar>) {
  return wrapper.get('[data-testid="left-sidebar-resize-handle"]')
}

beforeEach(() => {
  vi.clearAllMocks()
  sidebarOpen.value = true
  Object.assign(layout, { leftWidth: 256, leftChatDocked: false, navigationOpen: true })
})

describe('AppSidebar', () => {
  it('mirrors the sidebar state into the layout and sizes the navigation', async () => {
    const wrapper = mountSidebar()
    expect(layout.navigationOpen).toBe(true)
    expect((wrapper.element as HTMLElement).style.getPropertyValue('--sidebar-width')).toBe('256px')
    expect(handle(wrapper).attributes()).toMatchObject({
      'aria-valuemin': '240',
      'aria-valuemax': '480',
      'aria-valuenow': '256',
    })
    expect(wrapper.find('[data-testid="rail"]').exists()).toBe(false)
    sidebarOpen.value = false
    await wrapper.vm.$nextTick()
    expect(layout.navigationOpen).toBe(false)
    expect(wrapper.find('[data-testid="rail"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="left-sidebar-resize-handle"]').exists()).toBe(false)
  })

  it('resizes with the arrow keys in 16 px steps and resets on double click', async () => {
    const wrapper = mountSidebar()
    await handle(wrapper).trigger('keydown', { key: 'ArrowRight' })
    await handle(wrapper).trigger('keydown', { key: 'ArrowLeft' })
    await handle(wrapper).trigger('keydown', { key: 'ArrowLeft' })
    await handle(wrapper).trigger('keydown', { key: 'Enter' })
    expect(layout.setLeftWidth.mock.calls).toEqual([[272], [256], [240]])
    expect(layout.persistLeftWidth).toHaveBeenCalledTimes(3)
    await handle(wrapper).trigger('dblclick')
    expect(layout.resetLeftWidth).toHaveBeenCalledOnce()
  })

  it('resizes by dragging with the primary button and saves on release', async () => {
    const wrapper = mountSidebar()
    const element = handle(wrapper).element
    /** jsdom has no PointerEvent; a mouse event carries what the drag reads. */
    async function pointer(type: string, init: MouseEventInit): Promise<void> {
      element.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, ...init }))
      await wrapper.vm.$nextTick()
    }
    await pointer('pointerdown', { button: 2, clientX: 100 })
    await pointer('pointermove', { clientX: 150 })
    expect(layout.setLeftWidth).not.toHaveBeenCalled()
    await pointer('pointerdown', { button: 0, clientX: 100 })
    expect(wrapper.classes()).toContain('select-none')
    await pointer('pointermove', { clientX: 140 })
    await pointer('pointerup', {})
    expect(layout.setLeftWidth).toHaveBeenLastCalledWith(296)
    expect(layout.persistLeftWidth).toHaveBeenCalledOnce()
    expect(wrapper.classes()).not.toContain('select-none')
  })

  it('docks the chat in place of the navigation and hands out its container', async () => {
    layout.leftChatDocked = true
    sidebarOpen.value = false
    const target = ref<HTMLElement | null>(null)
    const wrapper = mountSidebar(target)
    await wrapper.vm.$nextTick()
    const aside = wrapper.get('[data-testid="workspace-left-sidebar"]')
    expect((aside.element as HTMLElement).style.display).toBe('')
    const navigation = wrapper.get('[data-testid="chat-sidebar"]').element.parentElement
    expect(navigation?.style.display).toBe('none')
    expect(target.value).toBe(wrapper.get('[data-testid="workspace-left-chat-target"]').element)
    expect(wrapper.find('[data-testid="left-sidebar-resize-handle"]').exists()).toBe(true)
  })
})
