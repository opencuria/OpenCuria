/** A recording surface double for the file preview tests. */
import type { VisualSurface } from "@opencuria/chat-core/visualRecorder";

/** A file surface and the mocks recording what it was told. */
export function fakeSurface() {
  const view = jest.fn<undefined, Parameters<VisualSurface["view"]>>();
  const pointer = jest.fn<undefined, Parameters<VisualSurface["pointer"]>>();
  const surface: VisualSurface = {
    kind: "file",
    active: true,
    pointable: true,
    view,
    pointer,
    refresh: jest.fn(),
    hide: jest.fn(),
  };
  return { surface, view, pointer };
}
