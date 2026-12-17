/** One SVG to turn into a PNG, and who waits for it. */
export interface SvgJob {
  xml: string;
  pixels: number;
  resolve: (png: string | null) => void;
}

const queue: SvgJob[] = [];
let wake: (() => void) | null = null;

/**
 * Render SVG markup to a base64 PNG with the mounted rasterizer
 * (`SvgRasterizer`), or `null` without one or when the markup does not draw.
 * Native lists show local bitmaps only, and the image manipulator decodes
 * no SVG.
 */
export function rasterizeSvg(
  xml: string,
  pixels: number,
): Promise<string | null> {
  const ready = wake;
  if (!ready) return Promise.resolve(null);
  return new Promise((resolve) => {
    queue.push({ xml, pixels, resolve });
    ready();
  });
}

/** The next waiting job, if any. */
export function nextSvgJob(): SvgJob | null {
  return queue.shift() ?? null;
}

/**
 * Attach the rasterizer: `notify` runs whenever a job waits. The returned
 * function detaches it and answers every waiting job with `null`.
 */
export function attachSvgRasterizer(notify: () => void): () => void {
  wake = notify;
  notify();
  return () => {
    if (wake === notify) wake = null;
    for (const pending of queue.splice(0)) pending.resolve(null);
  };
}
