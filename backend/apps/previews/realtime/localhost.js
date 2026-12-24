/*
 * OpenCuria preview: the workspace's localhost inside a web preview.
 *
 * The preview ingress serves this with the companion bridge (bridge.js), as
 * the first script of the preview's HTML pages. It runs with the page's own
 * (preview) origin and no rights of its own, in every page, framed or not.
 *
 * It points addresses of the workspace's own machine (localhost, 127.0.0.1,
 * [::1], 0.0.0.0) at the preview: the port this page comes from (data-port of
 * its script tag) is the preview's origin itself, other ports live under
 * /__opencuria/port/<port>/. fetch, XHR, WebSocket, EventSource, sendBeacon,
 * workers, window.open, URLs set on elements, links and forms all follow.
 * Requests to other ports say how the page asked (credentials) in
 * x-opencuria-cors, so the ingress can apply the browser's cross-origin
 * rules; where those block a request, it fails here as it would locally.
 */
(function () {
  "use strict";
  if (window.__opencuriaLocalhost) {
    return;
  }
  window.__opencuriaLocalhost = true;
  var script = document.currentScript;
  var LOCAL_PORT = Number((script && script.getAttribute("data-port")) || 0);
  var PORT_PREFIX = "/__opencuria/port/";
  var CORS_HEADER = "x-opencuria-cors";
  var CORS_QUERY = "__opencuria_cors";
  var LOOPBACK = { localhost: true, "127.0.0.1": true, "[::1]": true, "0.0.0.0": true };
  var BLOCKED = {
    preview_cors_blocked: true,
    preview_cross_origin: true,
    backend_port_closed: true,
    backend_unreachable: true,
  };

  // -- The workspace's localhost -------------------------------------------

  var localOrigin = function (port) {
    return "http://localhost:" + port;
  };
  // Where a URL of the page goes: { href, port, cross, local } or null for
  // URLs that leave the workspace (other hosts) or are not HTTP(S)/WS(S).
  var target = function (raw) {
    if (raw === null || raw === undefined) {
      return null;
    }
    var url;
    try {
      url = new URL(String(raw), document.baseURI || location.href);
    } catch (error) {
      return null;
    }
    var scheme = url.protocol;
    var socket = scheme === "ws:" || scheme === "wss:";
    if (!socket && scheme !== "http:" && scheme !== "https:") {
      return null;
    }
    // The preview's own origin comes first: it may be a loopback address itself
    // (PUBLIC_URL on localhost), and what is mapped already must stay as it is.
    if (url.host === location.host) {
      var prefixed = /^\/__opencuria\/port\/(\d{1,5})(\/.*)?$/.exec(url.pathname);
      if (!prefixed || Number(prefixed[1]) === LOCAL_PORT) {
        return null;
      }
      var other = Number(prefixed[1]);
      var path = (prefixed[2] || "/") + url.search + url.hash;
      return { href: url.href, port: other, cross: true, local: localOrigin(other) + path };
    }
    if (!LOOPBACK[url.hostname]) {
      return null;
    }
    var port = Number(url.port) || (scheme === "https:" || scheme === "wss:" ? 443 : 80);
    var own = location.protocol + "//" + location.host;
    var origin = socket ? own.replace(/^http/, "ws") : own;
    var base = port === LOCAL_PORT ? "" : PORT_PREFIX + port;
    var rest = url.pathname + url.search + url.hash;
    return { href: origin + base + rest, port: port, cross: port !== LOCAL_PORT, local: url.href };
  };
  var sameOrigin = function (raw) {
    try {
      return new URL(String(raw), document.baseURI || location.href).origin === location.origin;
    } catch (error) {
      return false;
    }
  };
  var mapped = function (raw) {
    var where = target(raw);
    return where ? where.href : raw;
  };
  var srcset = function (value) {
    return String(value).replace(/(^|,)(\s*)(\S+)/g, function (_all, comma, space, url) {
      return comma + space + mapped(url);
    });
  };
  // What the browser in the workspace prints when CORS blocks a request.
  var blockedMessage = function (kind, where, reason) {
    return (
      "Access to " + kind + " at '" + where.local + "' from origin '" + localOrigin(LOCAL_PORT) +
      "' has been blocked by CORS policy: " + reason
    );
  };
  var reportBlocked = function (kind, where, code, detail) {
    var text =
      code === "preview_cors_blocked"
        ? blockedMessage(kind, where, detail)
        : kind + " " + where.local + " failed: " + detail;
    console.error(text);
  };

  if (typeof window.fetch === "function") {
    var fetchLocal = window.fetch;
    var withBody = function (input, init, body) {
      var options = {};
      var keys = [
        "method", "headers", "mode", "credentials", "cache", "redirect", "referrer",
        "referrerPolicy", "integrity", "keepalive", "signal", "priority",
      ];
      for (var i = 0; i < keys.length; i++) {
        var key = keys[i];
        if (init && init[key] !== undefined) {
          options[key] = init[key];
        } else if (input && typeof input === "object" && input[key] !== undefined) {
          options[key] = input[key];
        }
      }
      if (body !== undefined && body !== null) {
        options.body = body;
      }
      return options;
    };
    window.fetch = function (input, init) {
      var isRequest = typeof Request === "function" && input instanceof Request;
      var raw = isRequest ? input.url : input;
      var where = target(raw);
      var credentials = (init && init.credentials) || (isRequest ? input.credentials : "same-origin");
      // Without credentials the preview's own login cookie would stay home:
      // the request takes it along and asks the ingress to drop the app's.
      if (!where && !(credentials === "omit" && sameOrigin(raw))) {
        return fetchLocal.apply(this, arguments);
      }
      var self = this;
      var mode = (init && init.mode) || (isRequest ? input.mode : "cors");
      if (where && where.cross && mode === "same-origin") {
        console.error(
          "Fetch API cannot load " + where.local + ". Request mode is \"same-origin\" but the URL's " +
            "origin is not same as the request origin " + localOrigin(LOCAL_PORT) + "."
        );
        return Promise.reject(new TypeError("Failed to fetch"));
      }
      var needsBody = isRequest && !(init && "body" in init) && input.method !== "GET" && input.method !== "HEAD";
      var body = needsBody ? input.clone().arrayBuffer() : Promise.resolve(init && init.body);
      return body.then(function (content) {
        var options = withBody(isRequest ? input : null, init, content);
        var headers = new Headers(options.headers || undefined);
        if (mode !== "no-cors") {
          headers.set(CORS_HEADER, credentials);
          options.headers = headers;
        }
        // The preview's login cookie must go; the ingress drops the app's own.
        options.credentials = credentials === "omit" ? "same-origin" : credentials;
        var href = where ? where.href : raw instanceof URL ? raw.href : String(raw);
        return fetchLocal.call(self, href, options).then(function (response) {
          var code = response.headers.get("x-opencuria-error");
          if (where && where.cross && BLOCKED[code]) {
            return response.json().then(
              function (error) {
                reportBlocked("fetch", where, code, error && error.detail);
                throw new TypeError("Failed to fetch");
              },
              function () {
                throw new TypeError("Failed to fetch");
              }
            );
          }
          if (where) {
            try {
              Object.defineProperty(response, "url", { value: where.local, configurable: true });
            } catch (error) {
              /* Keep the preview's URL. */
            }
          }
          return response;
        });
      });
    };
  }

  if (window.XMLHttpRequest) {
    var xhrOpen = XMLHttpRequest.prototype.open;
    var xhrSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
      var where = target(url);
      this.__opencuriaTarget = where;
      var args = Array.prototype.slice.call(arguments);
      if (where) {
        args[1] = where.href;
        var xhr = this;
        var blocked = false;
        // Registered before the page's own listeners: a blocked answer looks
        // like the network error the browser in the workspace reports.
        xhr.addEventListener("load", function (event) {
          if (blocked) {
            event.stopImmediatePropagation();
          }
        });
        xhr.addEventListener("readystatechange", function () {
          if (xhr.readyState !== 4 || !where.cross || blocked) {
            return;
          }
          var code = xhr.getResponseHeader("x-opencuria-error");
          if (!BLOCKED[code]) {
            return;
          }
          blocked = true;
          var detail = "";
          try {
            detail = JSON.parse(xhr.responseText).detail;
          } catch (error) {
            detail = "";
          }
          reportBlocked("XMLHttpRequest", where, code, detail);
          var blank = { status: 0, statusText: "", responseText: "", response: "", responseURL: "" };
          Object.keys(blank).forEach(function (name) {
            Object.defineProperty(xhr, name, { value: blank[name], configurable: true });
          });
          Object.defineProperty(xhr, "getResponseHeader", { value: function () { return null; }, configurable: true });
          Object.defineProperty(xhr, "getAllResponseHeaders", { value: function () { return ""; }, configurable: true });
          xhr.dispatchEvent(new ProgressEvent("error"));
        });
      }
      return xhrOpen.apply(this, args);
    };
    XMLHttpRequest.prototype.send = function () {
      var where = this.__opencuriaTarget;
      if (where && where.cross) {
        this.setRequestHeader(CORS_HEADER, this.withCredentials ? "include" : "same-origin");
      }
      return xhrSend.apply(this, arguments);
    };
  }

  var wrapConstructor = function (name, map) {
    var Native = window[name];
    if (typeof Native !== "function") {
      return;
    }
    var Wrapped = function (url, options) {
      var args = Array.prototype.slice.call(arguments);
      args[0] = map(url, options);
      return new (Function.prototype.bind.apply(Native, [null].concat(args)))();
    };
    Wrapped.prototype = Native.prototype;
    Object.getOwnPropertyNames(Native).forEach(function (key) {
      if (!(key in Wrapped)) {
        try {
          Wrapped[key] = Native[key];
        } catch (error) {
          /* Read-only statics stay on the prototype. */
        }
      }
    });
    window[name] = Wrapped;
  };
  wrapConstructor("WebSocket", mapped);
  wrapConstructor("EventSource", function (url, options) {
    var where = target(url);
    if (!where) {
      return url;
    }
    if (!where.cross || !(options && options.withCredentials)) {
      return where.href;
    }
    var href = new URL(where.href);
    href.searchParams.set(CORS_QUERY, "include");
    return href.href;
  });
  wrapConstructor("Worker", mapped);
  wrapConstructor("SharedWorker", mapped);
  if (typeof window.open === "function") {
    var openWindow = window.open;
    window.open = function (url) {
      var args = Array.prototype.slice.call(arguments);
      if (args.length) {
        args[0] = mapped(url);
      }
      return openWindow.apply(this, args);
    };
  }
  if (window.navigator && typeof navigator.sendBeacon === "function") {
    var beacon = navigator.sendBeacon;
    navigator.sendBeacon = function (url, data) {
      return beacon.call(navigator, mapped(url), data);
    };
  }

  // URLs set on elements: properties, setAttribute and what other code
  // inserts as HTML (the ingress already mapped the page's own HTML).
  var URL_ATTRIBUTES = { src: mapped, href: mapped, action: mapped, formaction: mapped, data: mapped, poster: mapped, srcset: srcset };
  var patchProperty = function (type, property, attribute) {
    var Type = window[type];
    var descriptor = Type && Object.getOwnPropertyDescriptor(Type.prototype, property);
    if (!descriptor || !descriptor.set) {
      return;
    }
    Object.defineProperty(Type.prototype, property, {
      configurable: true,
      enumerable: descriptor.enumerable,
      get: descriptor.get,
      set: function (value) {
        descriptor.set.call(this, URL_ATTRIBUTES[attribute](value));
      },
    });
  };
  [
    ["HTMLImageElement", "src", "src"], ["HTMLImageElement", "srcset", "srcset"],
    ["HTMLScriptElement", "src", "src"], ["HTMLLinkElement", "href", "href"],
    ["HTMLIFrameElement", "src", "src"], ["HTMLMediaElement", "src", "src"],
    ["HTMLSourceElement", "src", "src"], ["HTMLSourceElement", "srcset", "srcset"],
    ["HTMLTrackElement", "src", "src"], ["HTMLEmbedElement", "src", "src"],
    ["HTMLObjectElement", "data", "data"], ["HTMLVideoElement", "poster", "poster"],
    ["HTMLAnchorElement", "href", "href"], ["HTMLAreaElement", "href", "href"],
    ["HTMLFormElement", "action", "action"], ["HTMLInputElement", "formAction", "formaction"],
    ["HTMLButtonElement", "formAction", "formaction"], ["HTMLBaseElement", "href", "href"],
  ].forEach(function (entry) {
    patchProperty(entry[0], entry[1], entry[2]);
  });
  if (window.Element && Element.prototype.setAttribute) {
    var setAttribute = Element.prototype.setAttribute;
    Element.prototype.setAttribute = function (name, value) {
      var map = URL_ATTRIBUTES[String(name).toLowerCase()];
      return setAttribute.call(this, name, map ? map(value) : value);
    };
  }
  var fixElement = function (element) {
    if (!setAttribute || !element || element.nodeType !== 1 || !element.getAttribute) {
      return;
    }
    for (var name in URL_ATTRIBUTES) {
      var value = element.getAttribute(name);
      if (value) {
        var next = URL_ATTRIBUTES[name](value);
        if (next !== value) {
          setAttribute.call(element, name, next);
        }
      }
    }
  };
  if (typeof window.MutationObserver === "function" && setAttribute) {
    new MutationObserver(function (records) {
      for (var i = 0; i < records.length; i++) {
        var record = records[i];
        if (record.type === "attributes") {
          fixElement(record.target);
          continue;
        }
        for (var j = 0; j < record.addedNodes.length; j++) {
          var node = record.addedNodes[j];
          fixElement(node);
          var inner = node.querySelectorAll ? node.querySelectorAll("[src],[href],[action],[formaction],[data],[poster],[srcset]") : [];
          for (var k = 0; k < inner.length; k++) {
            fixElement(inner[k]);
          }
        }
      }
    }).observe(document.documentElement, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: Object.keys(URL_ATTRIBUTES),
    });
  }
  // Links and forms the page built before anything above saw them.
  document.addEventListener("click", function (event) {
    var link = event.target && event.target.closest ? event.target.closest("a[href],area[href]") : null;
    if (link) {
      fixElement(link);
    }
  }, true);
  document.addEventListener("submit", function (event) {
    fixElement(event.target);
    fixElement(event.submitter);
  }, true);
  // location.assign/href and other navigations (where the browser can tell).
  if (window.navigation && typeof navigation.addEventListener === "function") {
    navigation.addEventListener("navigate", function (event) {
      var where = event.destination && target(event.destination.url);
      if (where && where.href !== event.destination.url && event.cancelable) {
        event.preventDefault();
        location.assign(where.href);
      }
    });
  }
})();
