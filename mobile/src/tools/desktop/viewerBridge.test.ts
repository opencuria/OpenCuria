// @vitest-environment jsdom
import { runInThisContext } from "node:vm";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { present } from "../../platform/expectations.fixtures";
import {
  DESKTOP_VIEWER_BRIDGE,
  isDesktopViewerNavigation,
  keyCommand,
  parseDesktopViewerMessage,
  pointerCommand,
  textCommand,
} from "./viewerBridge";
import { DESKTOP_KEYS } from "./desktopKeys";

interface Recorded {
  type: string;
  key?: string;
  code?: string;
  clientX?: number;
  clientY?: number;
  button?: number;
  buttons?: number;
  ctrlKey?: boolean;
  deltaY?: number;
}

const posted: unknown[] = [];
let events: Recorded[] = [];

/** The parts of KasmVNC's page the bridge relies on. */
function kasmPage(): HTMLCanvasElement {
  document.documentElement.className = "noVNC_connecting";
  document.body.innerHTML =
    '<div id="noVNC_control_bar_anchor"></div>' +
    '<div id="noVNC_container"><div><canvas width="1920" height="1080"></canvas></div></div>';
  const canvas = present(document.querySelector("canvas"), "the canvas");
  canvas.getBoundingClientRect = () => new DOMRect(0, 0, 384, 216);
  for (const type of [
    "mousemove",
    "mousedown",
    "mouseup",
    "wheel",
    "keydown",
    "keyup",
  ])
    canvas.addEventListener(type, (event) => {
      events.push({ type, ...recorded(event) });
    });
  return canvas;
}

/** What the test checks of a replayed keyboard, mouse or wheel event. */
function recorded(event: Event): Omit<Recorded, "type"> {
  if (event instanceof KeyboardEvent)
    return { key: event.key, code: event.code, ctrlKey: event.ctrlKey };
  if (!(event instanceof MouseEvent)) return {};
  return {
    clientX: event.clientX,
    clientY: event.clientY,
    button: event.button,
    buttons: event.buttons,
    ctrlKey: event.ctrlKey,
    ...(event instanceof WheelEvent ? { deltaY: event.deltaY } : {}),
  };
}

/** Runs page script in the test document, as the WebView injects it. */
function run(script: string): void {
  runInThisContext(script);
}

beforeEach(() => {
  // The bridge's state heartbeat must not outlive the test document.
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  posted.length = 0;
  events = [];
  Reflect.deleteProperty(window, "__opencuriaDesktop");
  Object.assign(window, {
    ReactNativeWebView: {
      postMessage: (data: string) => posted.push(JSON.parse(data)),
    },
  });
  kasmPage();
  run(DESKTOP_VIEWER_BRIDGE);
});

afterEach(() => {
  vi.clearAllTimers();
  vi.useRealTimers();
  // Detach the previous page's observers by replacing the whole document.
  const html = document.createElement("html");
  html.append(document.createElement("head"), document.createElement("body"));
  document.replaceChild(html, document.documentElement);
});

describe("KasmVNC page bridge", () => {
  it("reduces the page to the framebuffer and reports state and size", async () => {
    const css = document.querySelector(
      "style[data-opencuria-mobile]",
    )?.textContent;
    expect(css).toContain(
      "body>*:not(#noVNC_container){display:none!important}",
    );
    expect(css).toContain("canvas{max-width:100%!important");
    // KasmVNC reads the platform to map keys; the bridge reports Linux.
    const browser: { readonly platform: string } = navigator;
    expect(browser.platform).toBe("Linux x86_64");
    document.documentElement.className = "noVNC_connected";
    await vi.waitFor(() => {
      expect(posted).toContainEqual({ type: "state", state: "connected" });
    });
    expect(posted).toContainEqual({
      type: "framebuffer",
      width: 1920,
      height: 1080,
    });
  });

  it("replays a click as canvas mouse events at the framebuffer pixel", () => {
    run(pointerCommand(960, 540, 1));
    run(pointerCommand(960, 540, 0));
    expect(events.map((event) => event.type)).toEqual([
      "mousemove",
      "mousedown",
      "mousemove",
      "mouseup",
    ]);
    // 384 CSS px show 1920 framebuffer px: pixel 960 lies at x = 192.
    expect(events[1]).toMatchObject({
      clientX: 192,
      clientY: 108,
      button: 0,
      buttons: 1,
    });
    expect(events[3]).toMatchObject({ button: 0, buttons: 0 });
  });

  it("holds modifiers around a key and releases them afterwards", () => {
    run(
      keyCommand(DESKTOP_KEYS.v, {
        ctrl: true,
        alt: false,
        shift: false,
        meta: false,
      }),
    );
    expect(events.map((event) => `${event.type}:${String(event.key)}`)).toEqual(
      ["keydown:Control", "keydown:v", "keyup:v", "keyup:Control"],
    );
    expect(events[1]?.ctrlKey).toBe(true);
    expect(events[3]?.ctrlKey).toBe(false);
  });

  it("types text through KasmVNC's virtual-keyboard path", () => {
    run(textCommand("aÄ"));
    expect(events).toEqual([
      expect.objectContaining({
        type: "keydown",
        key: "a",
        code: "Unidentified",
      }),
      expect.objectContaining({ type: "keyup", key: "a" }),
      expect.objectContaining({
        type: "keydown",
        key: "Ä",
        code: "Unidentified",
      }),
      expect.objectContaining({ type: "keyup", key: "Ä" }),
    ]);
  });
});

describe("page messages", () => {
  it("accepts only well-formed messages", () => {
    expect(
      parseDesktopViewerMessage('{"type":"state","state":"connected"}'),
    ).toEqual({
      type: "state",
      state: "connected",
    });
    expect(
      parseDesktopViewerMessage('{"type":"state","state":"evil"}'),
    ).toBeNull();
    expect(parseDesktopViewerMessage("not json")).toBeNull();
    expect(
      parseDesktopViewerMessage(
        '{"type":"cursor","image":"https://example.com/x.png","width":1,"height":1}',
      ),
    ).toBeNull();
    expect(
      parseDesktopViewerMessage(
        '{"type":"cursor","image":"data:image/png;base64,AA==","width":24,"height":24,"hotX":-3,"hotY":4}',
      ),
    ).toEqual({
      type: "cursor",
      image: "data:image/png;base64,AA==",
      width: 24,
      height: 24,
      hotX: 0,
      hotY: 4,
    });
  });

  it("ignores page-chosen types that name object members", () => {
    for (const type of [
      "constructor",
      "toString",
      "valueOf",
      "hasOwnProperty",
      "isPrototypeOf",
      "toLocaleString",
      "__proto__",
      "__defineGetter__",
      "nope",
    ]) {
      expect(parseDesktopViewerMessage(JSON.stringify({ type }))).toBeNull();
    }
  });
});

describe("viewer navigation", () => {
  const viewer = "https://curia.test/ws/desktop/ws-1/?ticket=t&resize=scale";

  it("stays on this desktop's proxy route", () => {
    for (const target of [
      viewer,
      "https://curia.test/ws/desktop/ws-1/vnc.html?autoconnect=true",
      "about:blank",
    ]) {
      expect(isDesktopViewerNavigation(viewer, target)).toBe(true);
    }
  });

  it("drops other desktops, origins, schemes and app routes", () => {
    for (const target of [
      "https://curia.test/ws/desktop/ws-2/vnc.html",
      "https://curia.test/api/v1/auth/me/",
      "https://evil.test/ws/desktop/ws-1/vnc.html",
      "http://curia.test/ws/desktop/ws-1/vnc.html",
      "intent://scan/#Intent;scheme=zxing;end",
      "javascript:alert(1)",
      "not a url",
    ]) {
      expect(isDesktopViewerNavigation(viewer, target)).toBe(false);
    }
  });
});
