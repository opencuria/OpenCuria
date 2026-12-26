/*
 * OpenCuria preview bridge: the AI companion inside a web preview.
 *
 * The preview ingress adds this script to the preview's HTML pages, after
 * localhost.js (the workspace's localhost) in the same response. It runs
 * with the page's own (preview) origin and no rights of its own: it talks
 * only to the OpenCuria web app framing the page, by postMessage to and from
 * WEB_ORIGIN. While the web app records, it reports the page, pointer and
 * clicks (with the element under them), console output, errors and fetch/XHR
 * requests, and shows the mouse as the web app's laser pointer; on request it
 * outlines an element the agent shows (preview_show) and fills a test login
 * of the app into the page's login form. Its page reports name the workspace
 * port the page comes from (the preview stands for http://localhost:<port>).
 */
(function () {
  "use strict";
  var WEB_ORIGIN = "__OPENCURIA_WEB_ORIGIN__";
  if (window.__opencuriaBridge || window.parent === window) {
    return;
  }
  window.__opencuriaBridge = true;
  var script = document.currentScript;
  var LOCAL_PORT = Number((script && script.getAttribute("data-port")) || 0);
  // The login kit of the workspace browser (apps/harness/browser/login_kit.js).
  var LOGIN_KIT = __OPENCURIA_LOGIN_KIT__;
  var parentWindow = window.parent;
  var session = null;
  var lastMove = 0;
  var MOVE_INTERVAL_MS = 100;
  var MAX_TEXT = 120;
  var MAX_TEXTS = 40;
  var MAX_MESSAGE = 1000;
  var PENDING_SHOW = "opencuria:preview-show";
  var now = function () {
    return performance.timeOrigin + performance.now();
  };
  var post = function (message) {
    try {
      parentWindow.postMessage(message, WEB_ORIGIN);
    } catch (error) {
      /* The web app went away. */
    }
  };
  var clip = function (value, max) {
    var text = String(value == null ? "" : value).replace(/\s+/g, " ").trim();
    return text.length > max ? text.slice(0, max - 1) + "…" : text;
  };
  var pagePath = function () {
    return location.pathname + location.search + location.hash;
  };
  var visible = function (element) {
    var rect = element.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) {
      return false;
    }
    var style = getComputedStyle(element);
    return style.visibility !== "hidden" && style.display !== "none";
  };

  // -- What the page shows -------------------------------------------------

  var pageTexts = function () {
    var texts = [];
    var seen = {};
    var nodes = document.querySelectorAll(
      "h1,h2,h3,button,a,label,[role=button],[role=tab],input[type=submit]"
    );
    for (var i = 0; i < nodes.length && texts.length < MAX_TEXTS; i++) {
      var text = clip(nodes[i].innerText || nodes[i].value || "", MAX_TEXT);
      if (text && !seen[text] && visible(nodes[i])) {
        seen[text] = true;
        texts.push(text);
      }
    }
    return texts;
  };
  var reportPage = function () {
    post({
      type: "opencuria:preview-page",
      // Set while the web app records: the page then counts for the recording.
      sessionId: session,
      url: pagePath(),
      port: LOCAL_PORT,
      title: clip(document.title, MAX_TEXT),
      width: window.innerWidth,
      height: window.innerHeight,
      texts: pageTexts(),
      observed_at: now(),
    });
  };
  var wrapHistory = function (name) {
    var original = history[name];
    if (typeof original !== "function") {
      return;
    }
    history[name] = function () {
      var result = original.apply(this, arguments);
      setTimeout(reportPage, 0);
      return result;
    };
  };
  wrapHistory("pushState");
  wrapHistory("replaceState");
  window.addEventListener("popstate", reportPage);
  window.addEventListener("hashchange", reportPage);

  // -- Elements under the pointer --------------------------------------------

  var INTERACTIVE =
    "a,button,input,select,textarea,summary,label,[role=button],[role=link]," +
    "[role=tab],[role=checkbox],[role=menuitem],[onclick],[tabindex]";
  var testId = function (element) {
    return (
      element.getAttribute("data-testid") ||
      element.getAttribute("data-test") ||
      element.getAttribute("data-cy") ||
      ""
    );
  };
  var cssEscape = function (value) {
    return window.CSS && CSS.escape ? CSS.escape(value) : value.replace(/[^\w-]/g, "\\$&");
  };
  var selectorOf = function (element) {
    var parts = [];
    for (var node = element; node && node.nodeType === 1 && parts.length < 4; node = node.parentElement) {
      var id = testId(node);
      if (id) {
        parts.unshift('[data-testid="' + id.replace(/"/g, '\\"') + '"]');
        break;
      }
      if (node.id) {
        parts.unshift("#" + cssEscape(node.id));
        break;
      }
      var part = node.tagName.toLowerCase();
      var parent = node.parentElement;
      if (parent) {
        var same = 0;
        var index = 0;
        for (var child = parent.firstElementChild; child; child = child.nextElementSibling) {
          if (child.tagName === node.tagName) {
            same++;
            if (child === node) {
              index = same;
            }
          }
        }
        if (same > 1) {
          part += ":nth-of-type(" + index + ")";
        }
      }
      parts.unshift(part);
      if (node.tagName === "BODY") {
        break;
      }
    }
    return parts.join(" > ");
  };
  var describe = function (target) {
    if (!target || target.nodeType !== 1) {
      return undefined;
    }
    var interactive = target.closest(INTERACTIVE);
    var element = interactive || target;
    var rect = element.getBoundingClientRect();
    var tag = element.tagName.toLowerCase();
    var type = element.getAttribute("type");
    var secret = tag === "input" && (type === "password" || type === "hidden");
    var text = secret
      ? ""
      : clip(element.innerText || element.getAttribute("placeholder") || "", MAX_TEXT);
    return {
      role: element.getAttribute("role") || tag,
      label: clip(element.getAttribute("aria-label") || element.getAttribute("title") || "", MAX_TEXT),
      text: text,
      test_id: clip(testId(element), MAX_TEXT),
      type: type ? tag + "[type=" + type + "]" : tag,
      interactive: !!interactive,
      selector: clip(selectorOf(element), 200),
      bounds: [
        Math.max(0, Math.round(rect.left)),
        Math.max(0, Math.round(rect.top)),
        Math.max(0, Math.round(Math.min(rect.width, window.innerWidth - Math.max(0, rect.left)))),
        Math.max(0, Math.round(Math.min(rect.height, window.innerHeight - Math.max(0, rect.top)))),
      ],
    };
  };
  var pointer = function (event, kind) {
    if (!session || event.clientX < 0 || event.clientY < 0) {
      return;
    }
    if (kind === "move") {
      var at = now();
      if (at - lastMove < MOVE_INTERVAL_MS) {
        return;
      }
      lastMove = at;
    }
    post({
      type: "opencuria:preview-pointer",
      sessionId: session,
      event: kind,
      x: Math.min(event.clientX, window.innerWidth - 1),
      y: Math.min(event.clientY, window.innerHeight - 1),
      width: window.innerWidth,
      height: window.innerHeight,
      url: pagePath(),
      element: describe(event.target),
      observed_at: now(),
    });
  };
  document.addEventListener("pointermove", function (event) { pointer(event, "move"); }, true);
  document.addEventListener("pointerdown", function (event) { pointer(event, "down"); }, true);
  document.addEventListener("pointerup", function (event) { pointer(event, "up"); }, true);
  document.addEventListener("pointerout", function (event) {
    if (session && !event.relatedTarget) {
      post({ type: "opencuria:preview-pointer", sessionId: session, event: "leave", observed_at: now() });
    }
  }, true);

  // -- The laser pointer -----------------------------------------------------

  // The mouse looks like the web app's laser while its position is recorded.
  // Adopted style sheets leave the page's DOM alone and apply under any
  // style-src policy; in a layer, !important beats the page's own.
  var laser = null;
  var createLaser = function (cursor) {
    var sheet = new CSSStyleSheet();
    sheet.replaceSync("@layer opencuria-laser { *, ::before, ::after { cursor: auto } }");
    sheet.cssRules[0].cssRules[0].style.setProperty("cursor", cursor, "important");
    return { cursor: cursor, sheet: sheet, roots: [] };
  };
  var lightUp = function (root) {
    var sheets = Array.from(root.adoptedStyleSheets);
    if (sheets.indexOf(laser.sheet) === -1) {
      root.adoptedStyleSheets = sheets.concat(laser.sheet);
    }
    if (laser.roots.indexOf(root) === -1) {
      laser.roots.push(root);
    }
  };
  /** Show the laser *cursor* (a CSS value) on the page; "" ends it. */
  var showLaser = function (cursor) {
    if (laser && laser.cursor !== cursor) {
      var ended = laser.sheet;
      laser.roots.forEach(function (root) {
        root.adoptedStyleSheets = Array.from(root.adoptedStyleSheets).filter(function (sheet) {
          return sheet !== ended;
        });
      });
      laser = null;
    }
    if (!cursor || !document.adoptedStyleSheets) {
      return;
    }
    laser = laser || createLaser(cursor);
    lightUp(document);
  };
  // The document's styles end at shadow roots: light up those under the mouse.
  document.addEventListener("pointermove", function (event) {
    if (laser) {
      event.composedPath().forEach(function (node) {
        if (node.adoptedStyleSheets) {
          lightUp(node);
        }
      });
    }
  }, true);

  // -- Logs, errors and requests --------------------------------------------

  var record = function (event) {
    if (!session) {
      return;
    }
    event.t = now();
    post({ type: "opencuria:preview-event", sessionId: session, event: event });
  };
  var text = function (values) {
    var parts = [];
    for (var i = 0; i < values.length; i++) {
      var value = values[i];
      if (value instanceof Error) {
        parts.push(value.stack || value.message);
      } else if (typeof value === "object") {
        try {
          parts.push(JSON.stringify(value));
        } catch (error) {
          parts.push(String(value));
        }
      } else {
        parts.push(String(value));
      }
    }
    return clip(parts.join(" "), MAX_MESSAGE);
  };
  ["debug", "log", "info", "warn", "error"].forEach(function (level) {
    var original = console[level];
    if (typeof original !== "function") {
      return;
    }
    console[level] = function () {
      record({ kind: "log", level: level === "log" ? "info" : level, message: text(arguments) });
      return original.apply(this, arguments);
    };
  });
  window.addEventListener("error", function (event) {
    var where = event.filename ? " (" + event.filename + ":" + event.lineno + ")" : "";
    record({ kind: "error", message: clip((event.message || "Error") + where, MAX_MESSAGE) });
  });
  window.addEventListener("unhandledrejection", function (event) {
    record({ kind: "error", message: "Unhandled rejection: " + text([event.reason]) });
  });
  // Query values can hold secrets; the timeline keeps their names only.
  var safeUrl = function (raw) {
    try {
      var url = new URL(raw, location.href);
      var names = [];
      url.searchParams.forEach(function (_value, name) { names.push(name + "=…"); });
      var where = url.origin === location.origin ? url.pathname : url.origin + url.pathname;
      return clip(where + (names.length ? "?" + names.join("&") : ""), 500);
    } catch (error) {
      return clip(raw, 500);
    }
  };
  var request = function (method, url, started, status, failure) {
    record({
      kind: "network",
      method: clip(String(method || "GET").toUpperCase(), 12),
      url: safeUrl(url),
      status: status || undefined,
      message: failure ? clip(failure, MAX_MESSAGE) : undefined,
      duration_ms: Math.max(0, Math.round(now() - started)),
    });
  };
  if (typeof window.fetch === "function") {
    var originalFetch = window.fetch;
    window.fetch = function (input, init) {
      var started = now();
      var method = (init && init.method) || (input && input.method) || "GET";
      var url = typeof input === "string" ? input : (input && input.url) || String(input);
      return originalFetch.apply(this, arguments).then(
        function (response) {
          request(method, url, started, response.status);
          return response;
        },
        function (error) {
          request(method, url, started, 0, String((error && error.message) || error));
          throw error;
        }
      );
    };
  }
  if (window.XMLHttpRequest) {
    var open = XMLHttpRequest.prototype.open;
    var send = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
      this.__opencuria = { method: method, url: String(url) };
      return open.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
      var info = this.__opencuria;
      if (info) {
        var started = now();
        var xhr = this;
        xhr.addEventListener("loadend", function () {
          request(info.method, info.url, started, xhr.status, xhr.status ? "" : "network error");
        });
      }
      return send.apply(this, arguments);
    };
  }

  // -- Showing an element (preview_show) -------------------------------------

  var overlay = null;
  var clearOverlay = function () {
    if (overlay) {
      overlay.host.remove();
      cancelAnimationFrame(overlay.frame);
      clearTimeout(overlay.timer);
      overlay = null;
    }
  };
  var byText = function (wanted) {
    var needle = clip(wanted, MAX_TEXT).toLowerCase();
    if (!needle) {
      return null;
    }
    var best = null;
    var candidates = document.querySelectorAll(INTERACTIVE + ",h1,h2,h3,h4,p,li,td,th,span,div");
    for (var i = 0; i < candidates.length; i++) {
      var node = candidates[i];
      var label = clip(
        node.getAttribute("aria-label") || node.innerText || node.value || node.getAttribute("placeholder") || "",
        MAX_TEXT
      ).toLowerCase();
      if (!label || !visible(node)) {
        continue;
      }
      var exact = label === needle;
      if (!exact && label.indexOf(needle) === -1) {
        continue;
      }
      var score = (exact ? 0 : 1000) + (node.matches(INTERACTIVE) ? 0 : 100) + label.length;
      if (!best || score < best.score) {
        best = { node: node, score: score };
      }
    }
    return best && best.node;
  };
  var find = function (request) {
    if (request.selector) {
      try {
        var found = document.querySelector(request.selector);
        if (found) {
          return found;
        }
      } catch (error) {
        /* Not a valid selector: try the text. */
      }
    }
    return request.text ? byText(request.text) : null;
  };
  var outline = function (element, note) {
    clearOverlay();
    var host = document.createElement("opencuria-highlight");
    var root = host.attachShadow ? host.attachShadow({ mode: "closed" }) : host;
    var box = document.createElement("div");
    box.setAttribute(
      "style",
      "position:fixed;z-index:2147483647;pointer-events:none;border:3px solid #ef4444;" +
        "border-radius:6px;box-shadow:0 0 0 4px rgba(239,68,68,.25),0 0 24px rgba(239,68,68,.45);" +
        "transition:all .15s ease-out"
    );
    root.appendChild(box);
    var bubble = null;
    if (note) {
      bubble = document.createElement("div");
      bubble.textContent = note;
      bubble.setAttribute(
        "style",
        "position:fixed;z-index:2147483647;pointer-events:none;max-width:280px;padding:6px 10px;" +
          "border-radius:8px;background:#ef4444;color:#fff;font:600 13px/1.35 system-ui,sans-serif;" +
          "box-shadow:0 4px 14px rgba(0,0,0,.2)"
      );
      root.appendChild(bubble);
    }
    document.documentElement.appendChild(host);
    overlay = { host: host, frame: 0, timer: 0 };
    var place = function () {
      var rect = element.getBoundingClientRect();
      box.style.left = rect.left - 4 + "px";
      box.style.top = rect.top - 4 + "px";
      box.style.width = rect.width + 8 + "px";
      box.style.height = rect.height + 8 + "px";
      if (bubble) {
        var below = rect.bottom + 10;
        var top = below + 40 < window.innerHeight ? below : Math.max(4, rect.top - 44);
        bubble.style.left = Math.max(4, Math.min(rect.left, window.innerWidth - 290)) + "px";
        bubble.style.top = top + "px";
      }
      if (overlay) {
        overlay.frame = requestAnimationFrame(place);
      }
    };
    place();
    overlay.timer = setTimeout(clearOverlay, 10000);
  };
  var show = function (request) {
    var path = request.path || "";
    if (path && path.charAt(0) === "/" && path.charAt(1) !== "/" && path !== pagePath()) {
      try {
        sessionStorage.setItem(PENDING_SHOW, JSON.stringify({ selector: request.selector, text: request.text, note: request.note }));
      } catch (error) {
        /* Storage is off: the page opens without the outline. */
      }
      location.assign(path);
      return;
    }
    var attempts = 0;
    var tryShow = function () {
      var element = find(request);
      if (element) {
        element.scrollIntoView({ block: "center", inline: "nearest", behavior: "smooth" });
        outline(element, clip(request.note || "", 200));
        post({ type: "opencuria:preview-shown", found: true, selector: selectorOf(element) });
      } else if (++attempts < 20) {
        setTimeout(tryShow, 250);
      } else {
        post({ type: "opencuria:preview-shown", found: false });
      }
    };
    tryShow();
  };
  document.addEventListener("pointerdown", clearOverlay, true);

  // -- Test logins -----------------------------------------------------------

  // Fills the user name and password of a test login into the page's login
  // form (only what the form asks for; one step of a multi-step login).
  var fillLogin = function (username, password) {
    var fields = LOGIN_KIT.find(document);
    var values = { username: username, password: password };
    var filled = [];
    ["username", "password"].forEach(function (kind) {
      var element = fields[kind];
      if (element && values[kind]) {
        LOGIN_KIT.set(element, values[kind]);
        filled.push(kind);
      }
    });
    post({ type: "opencuria:preview-login-filled", filled: filled });
  };

  // -- Messages from the web app ---------------------------------------------

  window.addEventListener("message", function (event) {
    if (event.origin !== WEB_ORIGIN || event.source !== parentWindow) {
      return;
    }
    var data = event.data || {};
    if (data.type === "opencuria:preview-observe") {
      // The web app renews this every half second while it records.
      var previous = session;
      session = data.enabled && typeof data.sessionId === "string" ? data.sessionId : null;
      if (session && session !== previous) {
        reportPage();
      }
      showLaser(session && typeof data.cursor === "string" ? data.cursor : "");
    } else if (data.type === "opencuria:preview-show") {
      show({
        selector: typeof data.selector === "string" ? data.selector : "",
        text: typeof data.text === "string" ? data.text : "",
        note: typeof data.note === "string" ? data.note : "",
        path: typeof data.path === "string" ? data.path : "",
      });
    } else if (data.type === "opencuria:preview-ping") {
      reportPage();
    } else if (data.type === "opencuria:preview-fill-login") {
      fillLogin(
        typeof data.username === "string" ? data.username : "",
        typeof data.password === "string" ? data.password : ""
      );
    }
  });
  var ready = function () {
    reportPage();
    var pending = null;
    try {
      pending = sessionStorage.getItem(PENDING_SHOW);
      sessionStorage.removeItem(PENDING_SHOW);
    } catch (error) {
      pending = null;
    }
    if (pending) {
      try {
        show(JSON.parse(pending));
      } catch (error) {
        /* A broken entry shows nothing. */
      }
    }
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ready);
  } else {
    ready();
  }
})();
