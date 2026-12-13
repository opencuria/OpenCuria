import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'

import ImageLightbox from './ImageLightbox.vue'
import { voiceCaptureControls } from '@/lib/voiceCaptureControls'
import { activePointingWorkspace, pointingEngaged, pointingError } from '@/services/voicePointing'
import { present } from '@/components/queries.fixtures'

let mounted: VueWrapper | null = null
const setPointerCapture = vi.fn<(id: number) => void>()
const releasePointerCapture = vi.fn<(id: number) => void>()

/** The mounted lightbox. */
function lightbox(): VueWrapper {
  return present(mounted, 'mounted lightbox')
}
let stageRect: DOMRect
let stageTransformScale: number
const disconnect = vi.fn()

async function loadImage(dialog: HTMLElement, width = 2000, height = 1400): Promise<void> {
  const image = present(dialog.querySelector('img'))
  Object.defineProperties(image, {
    naturalWidth: { value: width, configurable: true },
    naturalHeight: { value: height, configurable: true },
  })
  image.dispatchEvent(new Event('load'))
  await nextTick()
}

async function mountLightbox(load = true): Promise<HTMLElement> {
  mounted = mount(ImageLightbox, {
    props: { src: 'data:image/png;base64,abc', alt: 'Chat photo' },
    attachTo: document.body,
  })
  await nextTick()
  await nextTick()
  const dialog = present(document.body.querySelector<HTMLElement>('[role="dialog"]'))
  const captured = new Set<number>()
  const stage = viewport(dialog)
  setPointerCapture.mockImplementation((id) => {
    captured.add(id)
  })
  releasePointerCapture.mockImplementation((id) => {
    captured.delete(id)
  })
  stage.setPointerCapture = setPointerCapture
  stage.hasPointerCapture = (id) => captured.has(id)
  stage.releasePointerCapture = releasePointerCapture
  if (load) await loadImage(dialog)
  return dialog
}

function viewport(dialog: HTMLElement): HTMLElement {
  return present(dialog.querySelector<HTMLElement>('[data-slot="image-viewport"]'))
}

function button(name: string): HTMLButtonElement {
  return present(document.body.querySelector<HTMLButtonElement>(`button[aria-label="${name}"]`))
}

function downloadLink(): HTMLAnchorElement {
  return present(document.body.querySelector<HTMLAnchorElement>('a[aria-label="Download image"]'))
}

function percent(dialog: HTMLElement): string {
  return present(dialog.querySelector('[aria-label="Zoom level"]')).textContent.trim()
}

function view(dialog: HTMLElement): { x: number; y: number; scale: number } {
  const transform = present(dialog.querySelector('img')).style.transform
  const [x, y] = present(present(/translate3d\(([^)]+)\)/.exec(transform))[1])
    .split(',')
    .map(parseFloat)
  return {
    x: present(x),
    y: present(y),
    scale: Number(present(/scale\(([^)]+)\)/.exec(transform))[1]),
  }
}

async function key(
  dialog: HTMLElement,
  value: string,
  options: KeyboardEventInit = {},
): Promise<void> {
  dialog.dispatchEvent(new KeyboardEvent('keydown', { key: value, bubbles: true, ...options }))
  await nextTick()
}

interface PointerAt {
  id: number
  x: number
  y: number
  button?: number
}

async function pointer(
  dialog: HTMLElement,
  type: string,
  { id, x, y, button = 0 }: PointerAt,
): Promise<void> {
  // jsdom does not implement pointer capture; the mounted viewport tracks it above.
  const event = new MouseEvent(type, {
    clientX: x + stageRect.left,
    clientY: y + stageRect.top,
    button,
    bubbles: true,
    cancelable: true,
  })
  Object.defineProperty(event, 'pointerId', { value: id })
  viewport(dialog).dispatchEvent(event)
  await nextTick()
}

async function doubleClick(dialog: HTMLElement, x = 500, y = 350): Promise<void> {
  present(dialog.querySelector('img')).dispatchEvent(
    new MouseEvent('dblclick', {
      clientX: x + stageRect.left,
      clientY: y + stageRect.top,
      bubbles: true,
      cancelable: true,
    }),
  )
  await nextTick()
}

describe('ImageLightbox', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    stageRect = new DOMRect(20, 80, 1000, 700)
    stageTransformScale = 1
    vi.spyOn(Element.prototype, 'clientWidth', 'get').mockImplementation(function (this: Element) {
      return this.getAttribute('data-slot') === 'image-viewport' ? stageRect.width : 0
    })
    vi.spyOn(Element.prototype, 'clientHeight', 'get').mockImplementation(function (this: Element) {
      return this.getAttribute('data-slot') === 'image-viewport' ? stageRect.height : 0
    })
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.dataset['slot'] === 'image-viewport'
        ? new DOMRect(
            stageRect.x,
            stageRect.y,
            stageRect.width * stageTransformScale,
            stageRect.height * stageTransformScale,
          )
        : new DOMRect()
    })
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe = () => undefined
        disconnect = disconnect
      },
    )
  })

  afterEach(() => {
    mounted?.unmount()
    mounted = null
    voiceCaptureControls.value = null
    activePointingWorkspace.value = null
    pointingEngaged.value = false
    pointingError.value = null
    document.body.innerHTML = ''
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('shows controls for an active dictation and hides them when it ends', async () => {
    const dialog = await mountLightbox()
    expect(dialog.querySelector('[data-testid="voice-capture-bar"]')).toBeNull()
    const controls = {
      workspaceId: 'workspace-a',
      state: 'recording' as const,
      levels: [0.2, 0.5],
      stop: vi.fn(),
      send: vi.fn(),
      cancel: vi.fn(),
    }
    voiceCaptureControls.value = controls
    pointingEngaged.value = true
    await nextTick()
    expect(dialog.querySelector('[data-testid="voice-capture-bar"]')).not.toBeNull()
    expect(dialog.querySelector('[aria-label="Pointing is recorded"]')).not.toBeNull()
    button('Stop and edit').click()
    button('Stop and send').click()
    button('Discard recording').click()
    expect(controls.stop).toHaveBeenCalledOnce()
    expect(controls.send).toHaveBeenCalledOnce()
    expect(controls.cancel).toHaveBeenCalledOnce()
    voiceCaptureControls.value = null
    await nextTick()
    expect(dialog.querySelector('[data-testid="voice-capture-bar"]')).toBeNull()
    expect(dialog.querySelectorAll('button, a')).toHaveLength(4)
  })

  it('zooms with controls and keyboard, respects limits, and fits with 0', async () => {
    const dialog = await mountLightbox()
    button('Zoom in').click()
    await nextTick()
    expect(percent(dialog)).toBe('67%')
    await key(dialog, '+')
    expect(percent(dialog)).toBe('75%')
    await key(dialog, '-')
    expect(percent(dialog)).toBe('67%')
    for (let i = 0; i < 20; i++) await key(dialog, '+')
    expect(percent(dialog)).toBe('800%')
    expect(button('Zoom in').disabled).toBe(true)
    await key(dialog, '0')
    expect(view(dialog)).toEqual({ x: 0, y: 0, scale: 0.5 })
    await key(dialog, '-')
    expect(percent(dialog)).toBe('50%')
    await key(dialog, '+', { ctrlKey: true })
    expect(percent(dialog)).toBe('50%')
  })

  it('pans directly, keeps all edges reachable, and continues dragging outside the viewport', async () => {
    const dialog = await mountLightbox()
    const stage = viewport(dialog)
    await doubleClick(dialog)
    await pointer(dialog, 'pointerdown', { id: 1, x: 500, y: 350 })
    expect(setPointerCapture).toHaveBeenCalledWith(1)
    await pointer(dialog, 'pointermove', { id: 1, x: 680, y: 440 })
    expect(view(dialog)).toEqual({ x: 180, y: 90, scale: 1 })
    await pointer(dialog, 'pointerleave', { id: 1, x: 1001, y: 701 })
    await pointer(dialog, 'pointermove', { id: 1, x: 5000, y: 5000 })
    expect(view(dialog)).toEqual({ x: 500, y: 350, scale: 1 })
    // Reversing at an edge must respond immediately, without a drag dead zone.
    await pointer(dialog, 'pointermove', { id: 1, x: 4990, y: 4990 })
    expect(view(dialog)).toEqual({ x: 490, y: 340, scale: 1 })
    await pointer(dialog, 'pointermove', { id: 1, x: -5000, y: -5000 })
    expect(view(dialog)).toEqual({ x: -500, y: -350, scale: 1 })
    await pointer(dialog, 'pointerup', { id: 1, x: -5000, y: -5000 })
    expect(releasePointerCapture).toHaveBeenCalledWith(1)
    await pointer(dialog, 'pointermove', { id: 1, x: 500, y: 350 })
    expect(view(dialog)).toEqual({ x: -500, y: -350, scale: 1 })
    stage.click()
    expect(lightbox().emitted('close')).toBeUndefined()
  })

  it('emits close only from the close button or Escape', async () => {
    const dialog = await mountLightbox()
    viewport(dialog).click()
    expect(lightbox().emitted('close')).toBeUndefined()
    button('Close image preview').click()
    await nextTick()
    expect(lightbox().emitted('close')).toHaveLength(1)
    await key(dialog, 'Escape')
    expect(lightbox().emitted('close')).toHaveLength(2)
  })

  it('handles load failures and recovers when the image source changes', async () => {
    const dialog = await mountLightbox()
    present(dialog.querySelector('img')).dispatchEvent(new Event('error'))
    await nextTick()
    expect(dialog.querySelector('[role="status"]')?.textContent).toContain(
      'Image could not be loaded.',
    )
    expect(button('Zoom in').disabled).toBe(true)
    expect(button('Zoom out').disabled).toBe(true)
    expect(button('Close image preview').disabled).toBe(false)
    await lightbox().setProps({ src: 'blob:replacement' })
    await loadImage(dialog, 400, 200)
    expect(percent(dialog)).toBe('100%')
    expect(dialog.querySelector('[role="status"]')).toBeNull()
  })

  it('downloads workspace images from their signed download URL', async () => {
    await mountLightbox()
    await lightbox().setProps({
      src: 'https://files.test/content/workspace/design.png',
      path: '/workspace/design.png',
      downloadUrl: 'https://files.test/download/workspace/design.png',
    })
    const link = downloadLink()
    expect(link.getAttribute('href')).toBe('https://files.test/download/workspace/design.png')
    // The server names the file (`Content-Disposition`).
    expect(link.getAttribute('download')).toBe('')
  })
})
