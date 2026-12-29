"""The preview's script: the workspace's localhost (``localhost.js``) and the
companion bridge that talks only to the framing web app (``bridge.js``)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from apps.harness.browser.login import LOGIN_KIT
from apps.previews.realtime import ingress
from tests.apps.runners.support.workflows import run_program

#: The bridge with a stand-in login kit (the real kit runs in Chrome:
#: ``tests/apps/harness/browser/test_login_chrome.py``).
BRIDGE = (
    Path(ingress.__file__)
    .with_name("bridge.js")
    .read_text(encoding="utf-8")
    .replace(
        "__OPENCURIA_LOGIN_KIT__",
        "({ find: function (doc) { return doc.loginFields || {}; },"
        " set: function (el, value) { el.value = value; } })",
    )
)
LOCALHOST = Path(ingress.__file__).with_name("localhost.js").read_text(encoding="utf-8")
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


def test_the_companion_stays_inert_outside_an_iframe():
    _run(
        "run(false); assert.equal(posts.length, 0);"
        "assert.equal(winListeners.message, undefined);"
    )


FILL_CHECKS = r"""
const user = make('input', { type: 'email' });
const secret = make('input', { type: 'password' });
document.currentScript = { getAttribute: (name) => (name === 'data-port' ? '5173' : null) };
run(true);
// Page reports name the workspace port the preview stands for.
assert.equal(last('opencuria:preview-page').data.port, 5173);
document.loginFields = { username: user, password: secret };
const fill = { type: 'opencuria:preview-fill-login', username: 'admin@example.com', password: 'admin' };
// Only the framing web app may fill: not another window, not another origin.
message(fill, {}, WEB_ORIGIN);
message(fill, parentWindow, 'https://evil.test');
assert.equal(user.value, undefined);
assert.equal(last('opencuria:preview-login-filled'), undefined);
message(fill);
assert.equal(user.value, 'admin@example.com');
assert.equal(secret.value, 'admin');
const filled = last('opencuria:preview-login-filled');
assert.equal(filled.origin, WEB_ORIGIN);
assert.deepEqual(plain(filled.data.filled), ['username', 'password']);
// One step of a multi-step login: only the fields the page has.
document.loginFields = { username: user };
message({ type: 'opencuria:preview-fill-login', username: 'next', password: 42 });
assert.equal(user.value, 'next');
assert.deepEqual(plain(last('opencuria:preview-login-filled').data.filled), ['username']);
"""


def test_the_bridge_fills_test_logins_only_for_the_framing_web_app():
    _run(FILL_CHECKS)


def test_ingress_serves_the_bridge_with_the_web_apps_origin():
    assert ingress._ORIGIN_PLACEHOLDER in BRIDGE
    # The bridge fills with the workspace browser's login kit.
    assert "__OPENCURIA_LOGIN_KIT__" not in ingress._BRIDGE
    assert LOGIN_KIT.strip() in ingress._BRIDGE
    # One script: the workspace's localhost first, then the companion.
    assert ingress._BRIDGE.index("__opencuriaLocalhost") < ingress._BRIDGE.index(
        "__opencuriaBridge"
    )


#: Where previews live: a host of their own, or a port of the web app's host,
#: which is a loopback address itself where ``PUBLIC_URL`` is on localhost.
PREVIEW_ORIGINS = (
    "https://k.preview.test",
    "http://127.0.0.1:8100",
    "http://localhost:8100",
)

#: A page of the preview (at ``P``) of port 5173: globals as in a browser window.
LOCALHOST_PAGE = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
const calls = [];
const errors = [];
const beacons = [];
const docListeners = {};
const observers = [];
let changes = 0;
let opened = null;
class FakeXHR {
  constructor() { this.listeners = {}; this.headers = {}; this.withCredentials = false; this.dispatched = []; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  dispatchEvent(event) { this.dispatched.push(event.type); (this.listeners[event.type] || []).forEach((fn) => fn(event)); }
  setRequestHeader(name, value) { this.headers[name] = value; }
  getResponseHeader(name) { return (this.responseHeaders || {})[name] || null; }
}
FakeXHR.prototype.open = function (method, url) { this.method = method; this.url = url; };
FakeXHR.prototype.send = function () { this.sent = true; };
class FakeSocket { constructor(url, protocols) { this.url = url; this.protocols = protocols; } }
FakeSocket.OPEN = 1;
class FakeEventSource { constructor(url, init) { this.url = url; this.init = init; } }
class FakeElement {
  constructor(attrs = {}) { this.attrs = attrs; this.nodeType = 1; }
  setAttribute(name, value) { changes += 1; this.attrs[name] = String(value); }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
}
class FakeImage extends FakeElement {}
Object.defineProperty(FakeImage.prototype, 'src', {
  configurable: true, enumerable: true,
  get() { return this.attrs.src; }, set(value) { this.attrs.src = String(value); },
});
const answers = {
  '/__opencuria/port/8000/closed': () => new Response(
    JSON.stringify({ detail: "No 'Access-Control-Allow-Origin' header is present on the requested resource.", code: 'preview_cors_blocked' }),
    { status: 403, headers: { 'x-opencuria-error': 'preview_cors_blocked' } },
  ),
};
const g = {
  URL, Request, Headers, Response, TypeError,
  console: { error: (text) => errors.push(String(text)), log() {}, info() {}, warn() {}, debug() {} },
  location: {
    protocol: new URL(P).protocol, host: new URL(P).host, origin: P,
    href: P + '/todos', assign() {},
  },
  document: {
    currentScript: { getAttribute: (name) => (name === 'data-port' ? '5173' : null) },
    baseURI: P + '/todos',
    documentElement: {},
    addEventListener: (type, handler) => { docListeners[type] = handler; },
  },
  fetch: (url, options) => {
    calls.push({ url: String(url), options });
    const path = String(url).replace(P, '');
    return Promise.resolve(answers[path] ? answers[path]() : new Response('{}', { status: 200 }));
  },
  XMLHttpRequest: FakeXHR, WebSocket: FakeSocket, EventSource: FakeEventSource,
  open: (url) => { opened = url; return null; },
  navigator: { sendBeacon: (url) => { beacons.push(url); return true; } },
  ProgressEvent: class { constructor(type) { this.type = type; } },
  Element: FakeElement, HTMLImageElement: FakeImage,
  MutationObserver: class {
    constructor(callback) { observers.push(callback); }
    observe() {}
  },
};
g.window = g;
g.parent = g;
vm.runInNewContext(SCRIPT, g);
"""

LOCALHOST_CHECKS = r"""
return_promise = (async () => {
  // Other ports go under the port prefix and say how the page asked.
  const api = await g.fetch('http://localhost:8000/api/items?x=1', { credentials: 'include' });
  let call = calls.pop();
  assert.equal(call.url, P + '/__opencuria/port/8000/api/items?x=1');
  assert.equal(call.options.headers.get('x-opencuria-cors'), 'include');
  assert.equal(call.options.credentials, 'include');
  assert.equal(api.url, 'http://localhost:8000/api/items?x=1');
  // The page's own port is the preview itself.
  await g.fetch('http://127.0.0.1:5173/own');
  assert.equal(calls.pop().url, P + '/own');
  // Relative URLs and other hosts stay as they are.
  await g.fetch('/relative');
  call = calls.pop();
  assert.equal(call.url, '/relative');
  assert.equal(call.options, undefined);
  await g.fetch('https://example.com/x', { credentials: 'omit' });
  assert.deepEqual(calls.pop().options, { credentials: 'omit' });
  // The preview's login goes along even when the page omits credentials.
  await g.fetch('/same', { credentials: 'omit' });
  call = calls.pop();
  assert.equal(call.options.credentials, 'same-origin');
  assert.equal(call.options.headers.get('x-opencuria-cors'), 'omit');
  // Addresses already under the prefix count as other ports too.
  await g.fetch(P + '/__opencuria/port/8000/x');
  assert.equal(calls.pop().options.headers.get('x-opencuria-cors'), 'same-origin');
  // Request objects keep method and body.
  await g.fetch(new Request('http://localhost:8000/r', { method: 'POST', body: 'abc' }));
  call = calls.pop();
  assert.equal(call.url, P + '/__opencuria/port/8000/r');
  assert.equal(call.options.method, 'POST');
  assert.equal(Buffer.from(call.options.body).toString(), 'abc');
  // What CORS blocks fails as a network error, with the browser's message.
  await assert.rejects(g.fetch('http://localhost:8000/closed'), TypeError);
  assert.equal(
    errors.pop(),
    "Access to fetch at 'http://localhost:8000/closed' from origin 'http://localhost:5173' " +
      "has been blocked by CORS policy: No 'Access-Control-Allow-Origin' header is present " +
      'on the requested resource.'
  );
  const before = calls.length;
  await assert.rejects(g.fetch('http://localhost:8000/x', { mode: 'same-origin' }), TypeError);
  assert.equal(calls.length, before);
  assert.match(errors.pop(), /Request mode is "same-origin"/);

  // XHR
  const xhr = new g.XMLHttpRequest();
  xhr.open('GET', 'http://localhost:8000/x');
  xhr.withCredentials = true;
  xhr.send();
  assert.equal(xhr.url, P + '/__opencuria/port/8000/x');
  assert.equal(xhr.headers['x-opencuria-cors'], 'include');
  xhr.readyState = 4;
  xhr.responseHeaders = { 'x-opencuria-error': 'preview_cors_blocked' };
  xhr.responseText = '{"detail":"nope"}';
  xhr.status = 403;
  xhr.dispatchEvent({ type: 'readystatechange' });
  assert.equal(xhr.status, 0);
  assert.equal(xhr.getResponseHeader('x-opencuria-error'), null);
  assert.deepEqual(xhr.dispatched, ['readystatechange', 'error']);
  // The browser's own load event after a blocked answer never reaches the page.
  let stopped = false;
  xhr.dispatchEvent({ type: 'load', stopImmediatePropagation() { stopped = true; } });
  assert.equal(stopped, true);
  assert.match(errors.pop(), /Access to XMLHttpRequest at 'http:\/\/localhost:8000\/x'.*nope/);
  const own = new g.XMLHttpRequest();
  own.open('GET', 'http://localhost:5173/x');
  own.send();
  assert.equal(own.url, P + '/x');
  assert.equal(own.headers['x-opencuria-cors'], undefined);

  // Sockets, event streams, windows, beacons and element URLs.
  const socket = new g.WebSocket('ws://localhost:8000/live', ['chat']);
  assert.equal(socket.url, P.replace(/^http/, 'ws') + '/__opencuria/port/8000/live');
  assert.deepEqual(socket.protocols, ['chat']);
  assert.ok(socket instanceof g.WebSocket);
  assert.equal(g.WebSocket.OPEN, 1);
  assert.equal(new g.EventSource('http://localhost:8000/ev', { withCredentials: true }).url,
    P + '/__opencuria/port/8000/ev?__opencuria_cors=include');
  assert.equal(new g.EventSource('http://localhost:8000/ev').url, P + '/__opencuria/port/8000/ev');
  assert.equal(new g.EventSource('/ev').url, '/ev');
  g.open('http://localhost:8000/admin/');
  assert.equal(opened, P + '/__opencuria/port/8000/admin/');
  g.navigator.sendBeacon('http://localhost:8000/b', 'x');
  assert.deepEqual(beacons, [P + '/__opencuria/port/8000/b']);
  const image = new FakeImage();
  image.src = 'http://localhost:8000/a.png';
  assert.equal(image.src, P + '/__opencuria/port/8000/a.png');
  image.setAttribute('srcset', 'http://localhost:8000/a.png 1x, /b.png 2x');
  assert.equal(image.getAttribute('srcset'), P + '/__opencuria/port/8000/a.png 1x, /b.png 2x');
  image.setAttribute('alt', 'http://localhost:8000/');
  assert.equal(image.getAttribute('alt'), 'http://localhost:8000/');
  // Links the page made before the bridge saw them follow when clicked.
  const link = new FakeElement();
  link.attrs.href = 'http://localhost:8000/admin/';
  docListeners.click({ target: { closest: () => link } });
  assert.equal(link.attrs.href, P + '/__opencuria/port/8000/admin/');
})();
"""


#: Elements as the page builds them, seen by the bridge's MutationObserver.
OBSERVER_CHECKS = r"""
const own = P + '/session';
const api = P + '/__opencuria/port/8000/x';
const cases = [
  // Addresses of the preview itself stay as the page wrote them.
  ['/session', '/session'], ['session?a=1#b', 'session?a=1#b'], [own, own],
  // The workspace's localhost: other ports, and the port the preview shows.
  ['http://localhost:8000/x', api], ['http://127.0.0.1:8000/x', api],
  ['http://127.0.0.1:5173/session', own],
  // What is mapped already is not mapped again.
  [api, api], [P + '/__opencuria/port/5173/x', P + '/__opencuria/port/5173/x'],
  ['https://example.com/x', 'https://example.com/x'],
];
const [observer] = observers;
for (const name of ['src', 'href', 'action', 'formaction', 'data', 'poster', 'srcset']) {
  for (const [written, expected] of cases) {
    const element = new FakeElement({ [name]: written });
    changes = 0;
    observer([{ type: 'childList', addedNodes: [element] }]);
    const label = name + ' ' + written;
    assert.equal(element.attrs[name], expected, label);
    assert.equal(changes, written === expected ? 0 : 1, label);
    // The browser reports the bridge's own change too: it must end there.
    observer([{ type: 'attributes', target: element }]);
    assert.equal(element.attrs[name], expected, label);
    assert.equal(changes, written === expected ? 0 : 1, label);
    element.setAttribute(name, element.attrs[name]);
    assert.equal(element.attrs[name], expected, label);
  }
}
const image = new FakeElement({ srcset: '/a.png 1x, http://localhost:8000/x 2x' });
observer([{ type: 'childList', addedNodes: [image] }]);
observer([{ type: 'attributes', target: image }]);
assert.equal(image.attrs.srcset, '/a.png 1x, ' + api + ' 2x');
"""


def _run_page(origin: str, checks: str) -> None:
    run_program(
        [
            _node(),
            "-e",
            (
                f"const SCRIPT={json.dumps(LOCALHOST)};const P={json.dumps(origin)};"
                f"let return_promise;{LOCALHOST_PAGE};{checks};{FAIL_ON_REJECTION}"
            ),
        ],
        check=True,
        timeout=10,
    )


@pytest.mark.parametrize("origin", PREVIEW_ORIGINS)
def test_the_preview_points_the_workspaces_localhost_at_itself(origin: str):
    _run_page(origin, LOCALHOST_CHECKS)


@pytest.mark.parametrize("origin", PREVIEW_ORIGINS)
def test_urls_on_elements_are_mapped_once(origin: str):
    _run_page(origin, OBSERVER_CHECKS)
