"""Settling after input, window screenshots and coordinate mapping."""

from __future__ import annotations

import asyncio
import base64
import io
import math
import time
from typing import Any

from PIL import Image
from Xlib import X

from common import BoundWindow, DriverError


class ObservationMixin:
    """Wait for the UI to settle and capture what the agent sees."""

    def _mark(self, focus: bool = False) -> None:
        self.action_at = time.monotonic()
        self.dirty = True
        self.touch_focus = self.touch_focus or focus

    async def _settle(self, bound: BoundWindow | None, max_wait: float = 1.5) -> None:
        """After input, wait until the application stops reporting changes."""
        if not self.dirty:
            return
        started = self.action_at
        bus_name = bound.root[0] if bound is not None and bound.root else None
        # Chromium hands accessibility updates from the page to the browser in
        # batches about 200 ms apart, often without any event (re-sorted rows).
        minimum = 0.1
        if bus_name and any(
            name in self._toolkit(bus_name) for name in ("chrom", "electron")
        ):
            minimum = 0.35
        while True:
            now = time.monotonic()
            if self.atspi is None or not self.atspi.listening:
                if now - started >= 0.15:
                    break
            else:
                self.atspi.pump()
                last = (
                    self.atspi.activity.get(bus_name, 0.0)
                    if bus_name
                    else self.atspi.last_event
                )
                if now - started >= minimum and now - max(last, started) >= 0.12:
                    break
            if now - started >= max_wait:
                break
            await asyncio.sleep(0.02)
        self.dirty = False

    def _capture(self, bound: BoundWindow, args: dict[str, Any]) -> dict[str, Any]:
        x, y, width, height = self._geometry(bound.window)
        screen = self.root.get_geometry()
        if x < 0 or y < 0 or x + width > screen.width or y + height > screen.height:
            raise DriverError(
                "WINDOW_OFF_SCREEN",
                "Move the entire window onto the desktop before capturing it",
            )
        left, top, right, bottom = 0, 0, width, height
        region = args.get("region")
        if region is not None:
            if isinstance(region, dict):
                rx, ry, rw, rh = (
                    region["x"],
                    region["y"],
                    region["width"],
                    region["height"],
                )
                left, top = max(0, int(rx) - 8), max(0, int(ry) - 8)
                right, bottom = (
                    min(width, int(rx + rw) + 8),
                    min(height, int(ry + rh) + 8),
                )
            else:
                ox, oy, sx, sy = bound.transform
                rx, ry, rw, rh = (float(v) for v in region)
                left, top = max(0, int(ox + rx * sx)), max(0, int(oy + ry * sy))
                right, bottom = (
                    min(width, int(ox + (rx + rw) * sx)),
                    min(height, int(oy + (ry + rh) * sy)),
                )
            if right - left < 4 or bottom - top < 4:
                raise DriverError(
                    "INVALID_ARGUMENT", "The screenshot region is outside the window"
                )
        raw = bound.window.get_image(
            left, top, right - left, bottom - top, X.ZPixmap, 0xFFFFFFFF
        )
        image = Image.frombytes(
            "RGB", (right - left, bottom - top), raw.data, "raw", "BGRX"
        )
        self._draw_popups(image, x + left, y + top)
        limit = self.max_dimension
        if args.get("maxDimension"):
            limit = min(limit, max(200, int(args["maxDimension"])))
        image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=85)
        if output.tell() > 2 * 1024 * 1024:
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=55)
        if output.tell() > 2 * 1024 * 1024:
            raise DriverError(
                "OUTPUT_LIMIT", "Screenshot exceeds 2 MiB; pass a smaller maxDimension"
            )
        bound.transform = (
            float(left), float(top),
            (right - left) / image.width, (bottom - top) / image.height,
        )  # fmt: skip
        return {
            "image": base64.b64encode(output.getvalue()).decode("ascii"),
            "width": image.width,
            "height": image.height,
            "region": [left, top, right - left, bottom - top]
            if region is not None
            else None,
            "scale": round((right - left) / image.width, 4),
            "generation": self.generation,
        }

    def _point(
        self, bound: BoundWindow, args: dict[str, Any], key: str = "coordinates"
    ) -> tuple[int, int]:
        geometry = self._geometry(bound.window)
        point = args.get(key)
        if not isinstance(point, list) or len(point) != 2:
            raise DriverError("INVALID_ARGUMENT", "Coordinates require [x,y]")
        if any(
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            for v in point
        ):
            raise DriverError("INVALID_ARGUMENT", "Coordinates must be finite numbers")
        ox, oy, sx, sy = bound.transform
        x, y = ox + point[0] * sx, oy + point[1] * sy
        width, height = geometry[2:]
        if not 0 <= x < width or not 0 <= y < height:
            raise DriverError(
                "INVALID_ARGUMENT", "Coordinates are outside the observed screenshot"
            )
        return geometry[0] + round(x), geometry[1] + round(y)

    def _to_screenshot(
        self, bound: BoundWindow, rect: tuple[int, int, int, int]
    ) -> dict[str, float]:
        wx, wy, _, _ = self._geometry(bound.window)
        ox, oy, sx, sy = bound.transform
        x, y, width, height = rect
        return {
            "x": round((x - wx - ox) / sx, 1), "y": round((y - wy - oy) / sy, 1),
            "width": round(width / sx, 1), "height": round(height / sy, 1),
        }  # fmt: skip

    def _to_window(
        self, bound: BoundWindow, rect: tuple[int, int, int, int]
    ) -> dict[str, int]:
        wx, wy, _, _ = self._geometry(bound.window)
        x, y, width, height = rect
        return {"x": x - wx, "y": y - wy, "width": width, "height": height}
