import { describe, expect, it } from "vitest";
import { attachSvgRasterizer, nextSvgJob, rasterizeSvg } from "./svgRaster";

describe("rasterizeSvg", () => {
  it("answers null while no rasterizer is attached", async () => {
    expect(await rasterizeSvg("<svg/>", 144)).toBeNull();
  });

  it("queues jobs for the attached rasterizer and drops them on detach", async () => {
    let notified = 0;
    const detach = attachSvgRasterizer(() => {
      notified += 1;
    });
    expect(notified).toBe(1);

    const first = rasterizeSvg("<svg id='a'/>", 96);
    const second = rasterizeSvg("<svg id='b'/>", 96);
    expect(notified).toBe(3);
    const job = nextSvgJob();
    expect(job?.xml).toBe("<svg id='a'/>");
    job?.resolve("cG5n");
    expect(await first).toBe("cG5n");

    detach();
    expect(await second).toBeNull();
    expect(nextSvgJob()).toBeNull();
    expect(await rasterizeSvg("<svg/>", 96)).toBeNull();
  });

  it("keeps a newer rasterizer when an older one detaches", async () => {
    const older = attachSvgRasterizer(() => undefined);
    const newer = attachSvgRasterizer(() => {
      nextSvgJob()?.resolve("bmV3");
    });
    older();
    expect(await rasterizeSvg("<svg/>", 48)).toBe("bmV3");
    newer();
  });
});
