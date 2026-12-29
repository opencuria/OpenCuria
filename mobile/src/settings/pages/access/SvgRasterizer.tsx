import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import type Svg from "react-native-svg";
import { SvgXml } from "react-native-svg";
import { attachSvgRasterizer, nextSvgJob, type SvgJob } from "./svgRaster";

/**
 * Draws queued SVG icons (`rasterizeSvg`) off screen and hands back
 * PNGs; mounted next to a page whose icons may be SVG.
 */
export function SvgRasterizer(): React.JSX.Element | null {
  const [job, setJob] = useState<SvgJob | null>(null);
  const svg = useRef<Svg>(null);
  const settled = useRef<SvgJob | null>(null);
  useEffect(
    () =>
      attachSvgRasterizer(() => {
        setJob((current) => current ?? nextSvgJob());
      }),
    [],
  );
  if (!job) return null;
  // Each job is answered once: a parse error and the layout may both end it.
  const finish = (png: string | null) => {
    if (settled.current === job) return;
    settled.current = job;
    job.resolve(png);
    setJob(nextSvgJob());
  };
  const capture = () => {
    const view = svg.current;
    if (!view) {
      finish(null);
      return;
    }
    view.toDataURL(
      (png) => {
        finish(png || null);
      },
      { width: job.pixels, height: job.pixels },
    );
  };
  return (
    <View
      pointerEvents="none"
      testID="svg-rasterizer"
      style={[styles.stage, { width: job.pixels, height: job.pixels }]}
      onLayout={capture}
    >
      <SvgXml
        xml={job.xml}
        onError={() => {
          // SvgXml reports parse errors while it renders: answer afterwards.
          void Promise.resolve().then(() => {
            finish(null);
          });
        }}
        override={{ width: job.pixels, height: job.pixels, ref: svg }}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  // Off screen and transparent: it only exists to be drawn into a bitmap.
  stage: { position: "absolute", left: -10_000, top: 0, opacity: 0 },
});
