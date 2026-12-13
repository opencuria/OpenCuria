import { computed, ref, type InjectionKey, type Ref } from 'vue'
import { defineStore } from 'pinia'
import { useWindowSize } from '@vueuse/core'
import { useSidePanelStore } from '@/stores/sidePanel'
import { DEFAULT_PANEL_WIDTH, MAX_PANEL_VIEWPORT_FRACTION, MIN_PANEL_WIDTH } from '@/lib/sidePanel'
import { STORED } from '@/lib/browserStorage'
import {
  COLLAPSED_NAVIGATION_WIDTH,
  DEFAULT_NAVIGATION_WIDTH,
  MIN_LEFT_CHAT_WIDTH,
  MIN_NAVIGATION_WIDTH,
  loadChatSide,
  loadSidebarWidth,
  maxSidebarWidth,
  saveLayoutPreference,
  type ChatSide,
} from '@/lib/workspaceLayout'

export const sidebarChatTargetKey: InjectionKey<Ref<HTMLElement | null>> =
  Symbol('sidebarChatTarget')

/** Layout inputs the sidebar widths follow. */
interface LayoutInputs {
  viewportWidth: Ref<number>
  isWideLayout: Ref<boolean>
  navigationOpen: Ref<boolean>
  sidebarChatOpen: Ref<boolean>
  rightPanelVisible: Ref<boolean>
  chatSide: Ref<ChatSide>
  navigationWidth: Ref<number>
  leftChatWidth: Ref<number>
  /** Preferred width of the right side panel. */
  panelWidth: () => number
}

/** Shown widths: the preferred ones, clamped so content and the opposite panel keep room. */
function createSidebarGeometry(inputs: LayoutInputs) {
  const { viewportWidth, isWideLayout, rightPanelVisible } = inputs
  const leftChatDocked = computed(
    () => isWideLayout.value && inputs.sidebarChatOpen.value && inputs.chatSide.value === 'left',
  )
  const leftMinimum = computed(() =>
    leftChatDocked.value ? MIN_LEFT_CHAT_WIDTH : MIN_NAVIGATION_WIDTH,
  )
  const leftWidth = computed(() => {
    if (viewportWidth.value <= 768) return 0
    if (!leftChatDocked.value && !inputs.navigationOpen.value) return COLLAPSED_NAVIGATION_WIDTH
    const preferred = leftChatDocked.value
      ? inputs.leftChatWidth.value
      : inputs.navigationWidth.value
    const reservedRight = isWideLayout.value && rightPanelVisible.value ? MIN_PANEL_WIDTH : 0
    return Math.min(
      preferred,
      maxSidebarWidth(viewportWidth.value, reservedRight, leftMinimum.value),
    )
  })
  const rightMaxWidth = computed(() =>
    Math.min(
      maxSidebarWidth(viewportWidth.value, leftWidth.value, MIN_PANEL_WIDTH),
      Math.max(MIN_PANEL_WIDTH, Math.floor(viewportWidth.value * MAX_PANEL_VIEWPORT_FRACTION)),
    ),
  )
  const rightWidth = computed(() => Math.min(inputs.panelWidth(), rightMaxWidth.value))
  const leftMaxWidth = computed(() =>
    maxSidebarWidth(
      viewportWidth.value,
      isWideLayout.value && rightPanelVisible.value ? rightWidth.value : 0,
      leftMinimum.value,
    ),
  )
  return { leftChatDocked, leftMinimum, leftWidth, leftMaxWidth, rightWidth, rightMaxWidth }
}

export const useWorkspaceLayoutStore = defineStore('workspaceLayout', () => {
  const sidePanel = useSidePanelStore()
  const { width: viewportWidth } = useWindowSize({ listenOrientation: false })
  const isWideLayout = computed(() => viewportWidth.value >= 1024)
  const navigationOpen = ref(true)
  const sidebarChatOpen = ref(false)
  const rightPanelVisible = ref(false)
  const chatSide = ref(loadChatSide())
  const navigationWidth = ref(
    loadSidebarWidth(STORED.navigationWidth, DEFAULT_NAVIGATION_WIDTH, MIN_NAVIGATION_WIDTH),
  )
  const leftChatWidth = ref(
    loadSidebarWidth(STORED.leftChatWidth, DEFAULT_PANEL_WIDTH, MIN_LEFT_CHAT_WIDTH),
  )
  const geometry = createSidebarGeometry({
    viewportWidth,
    isWideLayout,
    navigationOpen,
    sidebarChatOpen,
    rightPanelVisible,
    chatSide,
    navigationWidth,
    leftChatWidth,
    panelWidth: () => sidePanel.width,
  })
  const { leftChatDocked, leftMinimum, leftMaxWidth, rightMaxWidth } = geometry

  function moveChat(): void {
    chatSide.value = chatSide.value === 'right' ? 'left' : 'right'
    saveLayoutPreference(STORED.chatSide, chatSide.value)
  }

  function setLeftWidth(width: number): void {
    if (!Number.isFinite(width)) return
    const clamped = Math.round(Math.min(leftMaxWidth.value, Math.max(leftMinimum.value, width)))
    if (leftChatDocked.value) leftChatWidth.value = clamped
    else navigationWidth.value = clamped
  }

  function persistLeftWidth(): void {
    saveLayoutPreference(
      leftChatDocked.value ? STORED.leftChatWidth : STORED.navigationWidth,
      leftChatDocked.value ? leftChatWidth.value : navigationWidth.value,
    )
  }

  function resetLeftWidth(): void {
    setLeftWidth(leftChatDocked.value ? DEFAULT_PANEL_WIDTH : DEFAULT_NAVIGATION_WIDTH)
    persistLeftWidth()
  }

  function setRightWidth(width: number): void {
    sidePanel.setWidth(Math.min(width, rightMaxWidth.value))
  }

  return {
    isWideLayout,
    navigationOpen,
    sidebarChatOpen,
    rightPanelVisible,
    chatSide,
    ...geometry,
    moveChat,
    setLeftWidth,
    persistLeftWidth,
    resetLeftWidth,
    setRightWidth,
  }
})
