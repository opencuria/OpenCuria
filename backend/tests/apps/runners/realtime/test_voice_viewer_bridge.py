"""The voice bridge injected into the desktop viewer trusts only its embedder."""

from __future__ import annotations

import json
import shutil

import pytest

from apps.runners.realtime.desktop_proxy import inject_kasm_idle_guard
from apps.runners.realtime.voice_viewer_bridge import VOICE_VIEWER_BRIDGE
from tests.apps.runners.support.workflows import run_program


def test_voice_frame_bridge_accepts_only_embedding_parent_and_its_origin():
    """Execute the injected bridge to check its cross-origin security boundary."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is needed to execute the browser bridge")
    html = inject_kasm_idle_guard(b"<html><head></head></html>").decode()
    script = html.split("<script data-opencuria-kasm-idle-guard>", 1)[1].split(
        "</script>", 1
    )[0]
    assert script.endswith(VOICE_VIEWER_BRIDGE.decode())
    check = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
let message;
let captures = 0;
let time = 0;
const replies = [];
const listeners = {};
const parent = { postMessage: (...args) => replies.push(args) };
const attributes = () => ({
  attrs: new Set(),
  setAttribute(name) { this.attrs.add(name); },
  removeAttribute(name) { this.attrs.delete(name); }
});
const root = { ...attributes(), style: {
  setProperty() {}, removeProperty() {}
} };
let cursorStyle;
let pointerTick;
let timerCleared = false;
const window = { parent,
  setInterval: (handler) => { pointerTick = handler; return 1; },
  clearInterval: () => { timerCleared = true; },
  addEventListener: (type, handler) => { if (type === 'message') message = handler; } };
const framebuffer = { ...attributes(), width: 1920, height: 1080,
  getBoundingClientRect: () => ({ left: 40, top: 60, width: 960, height: 540 }) };
let hit = framebuffer;
const document = { referrer: 'https://app.example/chat',
  documentElement: root,
  head: { appendChild: (style) => { cursorStyle = style; } },
  elementFromPoint: () => hit,
  addEventListener: (type, handler, options) => {
    assert.equal(options.passive, true);
    assert.equal(options.capture, true);
    listeners[type] = handler;
  },
  querySelector: (selector) => {
    // The previous bridge captured the first arbitrary auxiliary canvas.
    assert.equal(selector, '#noVNC_container > div > canvas');
    return framebuffer;
  },
  createElement: (tag) => {
    if (tag === 'style') {
      return { textContent: '', remove() { cursorStyle = null; } };
    }
    assert.equal(tag, 'canvas');
    return { getContext: () => ({
        clearRect() {},
        drawImage: (source) => assert.equal(source, framebuffer),
        getImageData: () => ({ data: new Uint8ClampedArray([0, 0, 0, 255]) }) }),
      toBlob: (reply) => { captures++; reply('jpeg'); } };
  }
};
const performance = { timeOrigin: 1000, now: () => time };
vm.runInNewContext(SCRIPT, { window, document, URL, performance });
const data = { type: 'opencuria:voice-frame', requestId: 'request-1' };
message({ source: {}, origin: 'https://app.example', data });
message({ source: parent, origin: 'https://evil.example', data });
message({ source: parent, origin: 'https://app.example',
  data: { ...data, requestId: {} } });
assert.equal(captures, 0);
message({ source: parent, origin: 'https://app.example', data });
assert.equal(captures, 1);
assert.equal(replies[0][0].requestId, 'request-1');
assert.equal(replies[0][0].blob, 'jpeg');
assert.equal(replies[0][0].width, 1920);
assert.equal(replies[0][0].height, 1080);
assert.equal(replies[0][0].captured_at, 1000);
assert.equal(replies[0][1], 'https://app.example');
const pointer = { type: 'pointerdown', target: framebuffer, clientX: 200, clientY: 160,
  preventDefault: () => assert.fail('Recording must not block desktop input'),
  stopPropagation: () => assert.fail('Recording must not block desktop input') };
listeners.pointerdown(pointer);
assert.equal(replies.length, 1); // no observer outside an active recording
const sessionId = '11111111-1111-4111-8111-111111111111';
const observe = { type: 'opencuria:voice-observe', sessionId, enabled: true };
message({ source: parent, origin: 'https://evil.example', data: observe });
listeners.pointerdown(pointer);
assert.equal(replies.length, 1);
message({ source: parent, origin: 'https://app.example', data: observe });
listeners.pointerdown(pointer);
assert.equal(replies[1][0].type, 'opencuria:voice-pointer');
assert.equal(replies[1][0].sessionId, sessionId);
assert.equal(replies[1][0].x, 320);
assert.equal(replies[1][0].y, 200);
assert.equal(replies[1][0].event, 'down');
assert.equal(replies[1][0].observed_at, 1000);
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), false);
// Cursor feedback requires a same-size captured frame and a trusted parent.
const laser = { ...observe, cursor: 'url("data:image/svg+xml,laser") 12 12, crosshair',
  frameWidth: 1920, frameHeight: 1080 };
message({ source: parent, origin: 'https://evil.example', data: laser });
assert.equal(cursorStyle, undefined);
message({ source: parent, origin: 'https://app.example', data: laser });
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), true);
assert.ok(cursorStyle.textContent.includes('!important'));
assert.ok(cursorStyle.textContent.includes('body > canvas'));
// Resizing, letterboxing and viewer controls restore the normal cursor.
framebuffer.width = 1280;
pointerTick();
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), false);
framebuffer.width = 1920;
listeners.pointermove({ ...pointer, type: 'pointermove', clientX: 10 });
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), false);
listeners.pointerdown(pointer);
hit = {};
pointerTick();
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), false);
hit = framebuffer;
listeners.pointerdown(pointer);
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), true);
// Reproduce Kasm's real mouse capture sequence followed by a final move only
// 64ms after the previous one. It must survive throttling and remain sampled.
const captureElement = { ...attributes(), id: 'noVNC_mouse_capture_elem' };
time = 10;
listeners.pointermove({ ...pointer, type: 'pointermove' });
const beforeTransfer = replies.length;
time = 20;
listeners.pointerout({ ...pointer, type: 'pointerout',
  relatedTarget: captureElement });
assert.equal(replies.length, beforeTransfer);
time = 21;
hit = captureElement;
listeners.pointerup({ ...pointer, type: 'pointerup', target: captureElement });
assert.equal(replies[replies.length - 1][0].event, 'up');
assert.equal(captureElement.attrs.has('data-voice-pointing-cursor'), true);
time = 22;
hit = framebuffer;
listeners.pointerout({ ...pointer, type: 'pointerout', target: captureElement,
  relatedTarget: framebuffer });
assert.equal(replies[replies.length - 1][0].event, 'up');
time = 74;
const beforeFinalMove = replies.length;
listeners.pointermove({ ...pointer, type: 'pointermove',
  clientX: 440, clientY: 260 });
assert.equal(replies.length, beforeFinalMove); // immediate messages are throttled
for (const tick of [110, 210, 1210, 2210]) {
  time = tick;
  pointerTick();
  assert.equal(replies[replies.length - 1][0].x, 800);
  assert.equal(replies[replies.length - 1][0].y, 400);
  assert.equal(replies[replies.length - 1][0].event, 'move');
  assert.equal(replies[replies.length - 1][0].observed_at, 1000 + tick);
}
// Keepalive renewals retain the last position rather than starting over.
time = 2500;
message({ source: parent, origin: 'https://app.example', data: laser });
time = 3510;
pointerTick();
assert.equal(replies[replies.length - 1][0].x, 800);
const beforeExpiry = replies.length;
time = 5600;
pointerTick();
listeners.pointerdown(pointer);
assert.equal(replies.length, beforeExpiry);
assert.equal(timerCleared, true); // abandoned recordings expire in the viewer
assert.equal(cursorStyle, null);
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), false);
assert.equal(root.attrs.has('data-voice-pointing-active'), false);
// Explicit stop removes the feedback immediately, without waiting for expiry.
message({ source: parent, origin: 'https://app.example', data: laser });
listeners.pointerdown(pointer);
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), true);
message({ source: parent, origin: 'https://app.example',
  data: { ...observe, enabled: false } });
assert.equal(framebuffer.attrs.has('data-voice-pointing-cursor'), false);
assert.equal(cursorStyle, null);


"""
    run_program(
        [node, "-e", "const SCRIPT=" + json.dumps(script) + ";" + check],
        check=True,
        timeout=10,
    )
