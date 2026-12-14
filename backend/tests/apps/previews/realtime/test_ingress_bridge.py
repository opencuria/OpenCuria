"""The companion bridge inside previews talks only to the framing web app."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from apps.previews.realtime import ingress
from tests.apps.runners.support.workflows import run_program

BRIDGE = Path(ingress.__file__).with_name("bridge.js").read_text(encoding="utf-8")
WEB_ORIGIN = "https://oc.test"

#: A small DOM: enough elements, events and globals for the bridge.
FAKE_DOM = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
const posts = [];
const timers = [];
const docListeners = {};
const winListeners = {};
const stored = {};
let assigned = null;
let clock = 0;
const parse = (simple) => {
  const match = /^([a-z0-9]+)?(?:\[([\w-]+)(?:=([\w-]+))?\])?$/.exec(simple.trim());
  if (!match) { throw new SyntaxError('bad selector ' + simple); }
  return { tag: match[1], attr: match[2], value: match[3] };
};
class FakeElement {
  constructor(tag, attrs = {}, text = '', rect = { left: 10, top: 20, width: 100, height: 30 }) {
    this.tagName = tag.toUpperCase();
    this.attrs = attrs;
    this.innerText = text;
    this.rect = rect;
    this.nodeType = 1;
    this.parentElement = null;
    this.children = [];
    this.id = attrs.id || '';
    this.value = attrs.value;
  }
  append(...children) {
    for (const child of children) { child.parentElement = this; this.children.push(child); }
    return this;
  }
  get firstElementChild() { return this.children[0] || null; }
  get nextElementSibling() {
    const siblings = this.parentElement ? this.parentElement.children : [];
    return siblings[siblings.indexOf(this) + 1] || null;
  }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  setAttribute(name, value) { this.attrs[name] = value; }
  getBoundingClientRect() { return { ...this.rect, right: this.rect.left + this.rect.width, bottom: this.rect.top + this.rect.height }; }
  matches(list) {
    return list.split(',').some((simple) => {
      const { tag, attr, value } = parse(simple);
      if (tag && tag !== this.tagName.toLowerCase()) { return false; }
      if (attr && !(attr in this.attrs)) { return false; }
      return !(value && this.attrs[attr] !== value);
    });
  }
  closest(list) {
    for (let node = this; node; node = node.parentElement) {
      if (node.matches(list)) { return node; }
    }
    return null;
  }
  scrollIntoView(options) { this.scrolled = options; }
  attachShadow() { return this; }
  appendChild(child) { return this.append(child); }
  remove() { this.removed = true; }
  get style() { return this._style || (this._style = {}); }
}
const all = [];
const make = (...args) => { const element = new FakeElement(...args); all.push(element); return element; };
const body = make('body', {}, '', { left: 0, top: 0, width: 800, height: 600 });
const heading = make('h1', {}, 'Todos');
const add = make('button', { 'data-testid': 'add' }, 'Add todo');
const icon = make('span', {}, '+');
add.append(icon);
const password = make('input', { type: 'password', placeholder: 'Secret' }, '');
const hidden = make('button', {}, 'Ghost', { left: 0, top: 0, width: 0, height: 0 });
body.append(heading, add, password, hidden);
const html = make('html');
html.append(body);
const document = {
  readyState: 'complete',
  title: 'My todos',
  documentElement: html,
  addEventListener: (type, handler) => { (docListeners[type] = docListeners[type] || []).push(handler); },
  querySelectorAll: (list) => all.filter((element) => element !== html && element.matches(list)),
  querySelector: (selector) => {
    const test = /^\[data-testid="([^"]+)"\]$/.exec(selector);
    if (test) { return all.find((element) => element.attrs['data-testid'] === test[1]) || null; }
    if (selector.startsWith('#')) { return all.find((element) => element.id === selector.slice(1)) || null; }
    parse(selector);
    return all.find((element) => element.matches(selector)) || null;
  },
  createElement: (tag) => new FakeElement(tag),
};
const parentWindow = { postMessage: (data, origin) => posts.push({ data, origin }) };
const history = { pushState() {}, replaceState() {} };
const location = {
  pathname: '/todos', search: '?filter=open', hash: '', href: 'https://k.preview.test/todos?filter=open',
  origin: 'https://k.preview.test',
  assign: (path) => { assigned = path; },
};
const consoleLines = [];
const fakeConsole = { log: (...a) => consoleLines.push(a), info() {}, warn() {}, debug() {}, error: (...a) => consoleLines.push(a) };
const fetched = [];
const window = {
  innerWidth: 800, innerHeight: 600,
  addEventListener: (type, handler) => { winListeners[type] = handler; },
  fetch: (url) => { fetched.push(url); return Promise.resolve({ status: 201 }); },
};
const sandbox = {
  window, document, history, location, console: fakeConsole, URL,
  performance: { timeOrigin: 1000, now: () => clock },
  sessionStorage: {
    setItem: (k, v) => { stored[k] = v; }, getItem: (k) => stored[k] || null, removeItem: (k) => { delete stored[k]; },
  },
  getComputedStyle: () => ({ visibility: 'visible', display: 'block' }),
  setTimeout: (handler) => { timers.push(handler); return timers.length; },
  clearTimeout() {}, requestAnimationFrame: () => 0, cancelAnimationFrame() {},
  CSS: { escape: (v) => v }, JSON, Math, String, Error, Promise,
};
const run = (framed) => {
  window.parent = framed ? parentWindow : window;
  vm.runInNewContext(SCRIPT, sandbox);
};
const message = (data, source = parentWindow, origin = WEB_ORIGIN) =>
  winListeners.message({ data, source, origin });
const fire = (type, event) => (docListeners[type] || []).forEach((handler) => handler(event));
const last = (type) => [...posts].reverse().find((post) => post.data.type === type);
// Objects of the bridge's realm compare by value only after a copy.
const plain = (value) => JSON.parse(JSON.stringify(value));
"""

CHECKS = r"""
run(true);
// The page announces itself to the web app, and only to its origin.
const page = last('opencuria:preview-page');
assert.equal(page.origin, WEB_ORIGIN);
assert.equal(page.data.url, '/todos?filter=open');
assert.equal(page.data.title, 'My todos');
assert.equal(page.data.sessionId, null);
assert.deepEqual(plain(page.data.texts), ['Todos', 'Add todo']);

// Pointers are private until the web app records, and only it may ask.
fire('pointerdown', { clientX: 20, clientY: 30, target: icon });
assert.equal(last('opencuria:preview-pointer'), undefined);
message({ type: 'opencuria:preview-observe', sessionId: 's1', enabled: true }, {}, WEB_ORIGIN);
message({ type: 'opencuria:preview-observe', sessionId: 's1', enabled: true }, parentWindow, 'https://evil.test');
fire('pointerdown', { clientX: 20, clientY: 30, target: icon });
assert.equal(last('opencuria:preview-pointer'), undefined);
message({ type: 'opencuria:preview-observe', sessionId: 's1', enabled: true });
assert.equal(last('opencuria:preview-page').data.sessionId, 's1');
const pages = posts.length;
message({ type: 'opencuria:preview-observe', sessionId: 's1', enabled: true });
assert.equal(posts.length, pages); // a renewed observation reports nothing new
clock = 50;
fire('pointerdown', { clientX: 20, clientY: 30, target: icon });
const click = last('opencuria:preview-pointer').data;
assert.equal(click.sessionId, 's1');
assert.equal(click.event, 'down');
assert.equal(click.observed_at, 1050);
assert.equal(click.element.role, 'button');
assert.equal(click.element.test_id, 'add');
assert.equal(click.element.selector, '[data-testid="add"]');
assert.equal(click.element.interactive, true);
fire('pointerdown', { clientX: 5, clientY: 5, target: password });
assert.equal(last('opencuria:preview-pointer').data.element.text, '');

// Logs and requests reach the recording, query values never.
sandbox.console.error('boom', { code: 7 });
assert.equal(consoleLines.length, 1);
const log = last('opencuria:preview-event').data.event;
assert.deepEqual(plain([log.kind, log.level, log.message]), ['log', 'error', 'boom {"code":7}']);
return_promise = window.fetch('/api/todos?token=secret&page=2', { method: 'post' }).then(() => {
  const request = last('opencuria:preview-event').data.event;
  assert.equal(request.kind, 'network');
  assert.equal(request.method, 'POST');
  assert.equal(request.url, '/api/todos?token=…&page=…');
  assert.equal(request.status, 201);

  // The agent shows an element: found by selector or by text.
  message({ type: 'opencuria:preview-show', selector: '[data-testid="add"]', note: 'Here' });
  assert.deepEqual(plain(add.scrolled), { block: 'center', inline: 'nearest', behavior: 'smooth' });
  assert.equal(last('opencuria:preview-shown').data.found, true);
  assert.equal(html.children.some((child) => child.tagName === 'OPENCURIA-HIGHLIGHT'), true);
  message({ type: 'opencuria:preview-show', selector: '!!!', text: 'todos' });
  assert.ok(heading.scrolled);
  message({ type: 'opencuria:preview-show', text: 'Ghost' });
  while (timers.length) { timers.shift()(); }
  assert.equal(last('opencuria:preview-shown').data.found, false);
  // Another page first: remembered across the navigation.
  message({ type: 'opencuria:preview-show', path: '/settings', text: 'Save' });
  assert.equal(assigned, '/settings');
  assert.equal(JSON.parse(stored['opencuria:preview-show']).text, 'Save');
  message({ type: 'opencuria:preview-show', path: '//evil.test', text: 'Add todo' });
  assert.equal(assigned, '/settings');
});
"""


#: A rejected check fails the program, not just a warning.
FAIL_ON_REJECTION = (
    "Promise.resolve(return_promise).catch((e)=>{console.error(e);process.exit(1);});"
)


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is needed to execute the browser bridge")
    return node


def _run(program: str) -> None:
    script = BRIDGE.replace('"__OPENCURIA_WEB_ORIGIN__"', json.dumps(WEB_ORIGIN))
    run_program(
        [
            _node(),
            "-e",
            (
                f"const SCRIPT={json.dumps(script)};"
                f"const WEB_ORIGIN={json.dumps(WEB_ORIGIN)};"
                f"let return_promise;{FAKE_DOM}{program};{FAIL_ON_REJECTION}"
            ),
        ],
        check=True,
        timeout=10,
    )


def test_bridge_reports_to_and_obeys_only_the_framing_web_app():
    _run(CHECKS)


def test_bridge_stays_inert_outside_an_iframe():
    _run(
        "run(false); assert.equal(posts.length, 0);"
        "assert.equal(winListeners.message, undefined);"
    )


def test_ingress_serves_the_bridge_with_the_web_apps_origin():
    assert ingress._ORIGIN_PLACEHOLDER in BRIDGE
