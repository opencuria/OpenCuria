"""Recording payload fixtures for the voice tests."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.voice.schemas import (
    MAX_DURATION_MS,
)
from tests.apps.harness.voice.voice_fixtures import Recording


@pytest.fixture
def recording() -> Recording:
    """An image and one synchronized desktop frame."""
    root = f"/workspace/.opencuria/recordings/{uuid.uuid4()}"
    path = f"{root}/frames/000001.jpg"
    return {
        "recording_id": root.rsplit("/", 1)[1],
        "duration_ms": 1000,
        "text": "Change this.",
        "timing": "provider",
        "segments": [{"start_ms": 10, "end_ms": 800, "text": "Change this."}],
        "pointers": [
            {
                "t_ms": 500,
                "event": "down",
                "x": 100,
                "y": 50,
                "target": {
                    "kind": "desktop",
                    "path": path,
                    "width": 1920,
                    "height": 1080,
                },
            }
        ],
        "frames": [{"t_ms": 0, "path": path}],
    }


@pytest.fixture
def ten_minute_recording(recording: Recording) -> Recording:
    """A continuously changing desktop with pointer movement and late speech."""
    root = f"/workspace/.opencuria/recordings/{recording['recording_id']}"
    recording["duration_ms"] = MAX_DURATION_MS
    recording["segments"] = [
        {"start_ms": 599_000, "end_ms": MAX_DURATION_MS, "text": "Change this."}
    ]
    recording["frames"] = [
        {"t_ms": index * 500, "path": f"{root}/frames/{index:06d}.jpg"}
        for index in range(1201)
    ]
    recording["pointers"] = [
        {
            **recording["pointers"][0],
            "event": "move",
            "t_ms": index * 100,
            "target": {
                **recording["pointers"][0]["target"],
                "path": recording["frames"][index // 5]["path"],
            },
        }
        for index in range(6001)
    ]
    return recording


@pytest.fixture
def app_recording(recording: Recording) -> Recording:
    """An app screen with a tap, a pointed-at button, a log and a request."""
    root = f"/workspace/.opencuria/recordings/{recording['recording_id']}"
    first, second = f"{root}/frames/000000.jpg", f"{root}/frames/000001.jpg"
    target = {"kind": "app", "width": 540, "height": 1200}
    recording.update(
        duration_ms=4000,
        text="Make this button green. Nothing happens here.",
        segments=[
            {"start_ms": 200, "end_ms": 1800, "text": "Make this button green."},
            {"start_ms": 2100, "end_ms": 3500, "text": "Nothing happens here."},
        ],
        frames=[
            {"t_ms": 0, "path": first, "texts": ["Todos", "Buy milk", "Add"]},
            {"t_ms": 2400, "path": second, "texts": ["Todos", "Profile"]},
        ],
        pointers=[
            {
                "t_ms": 900,
                "event": "down",
                "x": 270,
                "y": 980,
                "mode": "point",
                "target": {**target, "path": first},
                "element": {
                    "role": "button",
                    "text": "Add",
                    "test_id": "add-button",
                    "interactive": True,
                    "bounds": [200, 950, 140, 60],
                },
            },
            {
                "t_ms": 1000,
                "event": "up",
                "x": 272,
                "y": 981,
                "mode": "point",
                "target": {**target, "path": first},
            },
            {
                "t_ms": 2500,
                "event": "down",
                "x": 120,
                "y": 410,
                "mode": "use",
                "target": {**target, "path": second},
                "element": {"role": "text", "text": "Profile", "interactive": False},
            },
            {
                "t_ms": 2600,
                "event": "up",
                "x": 120,
                "y": 410,
                "mode": "use",
                "target": {**target, "path": second},
            },
        ],
        events=[
            {"t_ms": 2550, "kind": "log", "level": "warn", "message": "No handler"},
            {
                "t_ms": 2700,
                "kind": "network",
                "method": "GET",
                "url": "http://api.opencuria.local:8080/todos",
                "status": 500,
                "duration_ms": 120,
            },
        ],
        app={
            "app_id": "app-1",
            "name": "Todo Demo",
            "version": "1.0.2",
            "platform": "android",
        },
    )
    return recording


@pytest.fixture
def shown_recording(recording: Recording) -> Recording:
    """Mobile: an image and a source file shown while talking, no frames."""
    image = {
        "kind": "image",
        "path": "/workspace/screens/login.png",
        "width": 1600,
        "height": 800,
    }
    source = {
        "kind": "file",
        "path": "/workspace/src/cart.ts",
        "width": 58,
        "height": 120,
    }
    recording.update(
        duration_ms=9000,
        text="This button is too small. And this line is wrong.",
        segments=[
            {"start_ms": 300, "end_ms": 2000, "text": "This button is too small."},
            {"start_ms": 5200, "end_ms": 7000, "text": "And this line is wrong."},
        ],
        frames=[],
        views=[
            {"t_ms": 100, "target": image},
            {"t_ms": 1500, "target": image, "region": [400, 0, 800, 400]},
            {"t_ms": 3000, "target": None},
            {"t_ms": 3200, "target": source, "region": [0, 40, 58, 36]},
            {
                "t_ms": 8000,
                "target": {**source, "path": "/workspace/README.md"},
                "region": [0, 10, 58, 20],
                "approximate": True,
            },
        ],
        pointers=[
            {
                "t_ms": 600,
                "event": "down",
                "x": 610,
                "y": 220,
                "mode": "point",
                "target": image,
            },
            {
                "t_ms": 1100,
                "event": "move",
                "x": 900,
                "y": 260,
                "mode": "point",
                "target": image,
            },
            {
                "t_ms": 1200,
                "event": "up",
                "x": 905,
                "y": 262,
                "mode": "point",
                "target": image,
            },
            {
                "t_ms": 5600,
                "event": "down",
                "x": 0,
                "y": 51,
                "mode": "use",
                "target": source,
                "element": {"role": "line", "text": "return items.reduce(sum, 0);"},
            },
            {
                "t_ms": 5700,
                "event": "up",
                "x": 0,
                "y": 51,
                "mode": "use",
                "target": source,
            },
            {
                "t_ms": 6000,
                "event": "down",
                "x": 4,
                "y": 51,
                "mode": "point",
                "target": source,
                "element": {"role": "line", "text": "return items.reduce(sum, 0);"},
            },
            {
                "t_ms": 6500,
                "event": "up",
                "x": 0,
                "y": 54,
                "mode": "point",
                "target": source,
            },
        ],
    )
    return recording


@pytest.fixture
def preview_recording(recording: Recording) -> Recording:
    """Webapp: a web preview with a page, a hover, a click, a log and a request."""
    page = {"kind": "page", "path": "/todos", "width": 1024, "height": 700}
    add = {
        "role": "button",
        "text": "Add",
        "test_id": "add",
        "selector": '[data-testid="add"]',
        "interactive": True,
        "bounds": [40, 80, 90, 32],
    }
    recording.update(
        duration_ms=3000,
        text="This button does nothing.",
        segments=[
            {"start_ms": 300, "end_ms": 1900, "text": "This button does nothing."}
        ],
        frames=[],
        pointers=[
            {
                "t_ms": 500,
                "event": "move",
                "x": 60,
                "y": 90,
                "target": page,
                "element": add,
            },
            {
                "t_ms": 900,
                "event": "down",
                "x": 61,
                "y": 91,
                "target": page,
                "element": add,
            },
            {
                "t_ms": 1000,
                "event": "up",
                "x": 61,
                "y": 91,
                "target": page,
                "element": add,
            },
            {"t_ms": 1500, "event": "leave"},
        ],
        events=[
            {
                "t_ms": 100,
                "kind": "page",
                "url": "/todos",
                "message": "My todos",
                "texts": ["Todos", "Add"],
            },
            {
                "t_ms": 950,
                "kind": "network",
                "method": "POST",
                "url": "/api/todos",
                "status": 500,
                "duration_ms": 30,
            },
            {"t_ms": 980, "kind": "error", "message": "TypeError: x is undefined"},
        ],
        preview={"name": "web", "url": "https://k3x7.preview.oc.test/"},
    )
    return recording
