// Copyright OpenCuria contributors. AGPL-3.0-only.
//
// Runs inside an installed app's JavaScript, before and again after its
// bundle. It reports the app's console output, uncaught errors and
// XMLHttpRequest/fetch requests (method, URL without query values, status,
// duration; never headers or bodies) to the app runtime, which keeps the
// latest ones for the app companion's recordings. Each hook installs once;
// the run before the bundle finds only the native logger. The parts share
// one hidden object on the global, so the script defines no globals.

// The shared state and reporting, created by the first run.
(function setUp(g) {
  "use strict";
  if (g.__opencuriaInspector) return;
  var MAX_PER_SECOND = 40;
  var inspector = {
    second: 0,
    sent: 0,
    retries: 0,
    logs: false,
    xhr: false,
    fetch: false,
    errors: false,
    MAX_MESSAGE: 1000,
    report: report,
    text: text,
    withoutQueryValues: withoutQueryValues,
  };

  function sink(json) {
    if (typeof g.__opencuriaInspectorReport === "function") {
      g.__opencuriaInspectorReport(json);
      return;
    }
    var proxy = g.nativeModuleProxy;
    var module = proxy && proxy.OpenCuriaAppInspector;
    if (module && typeof module.report === "function") module.report(json);
  }

  function report(event) {
    try {
      var second = Math.floor(Date.now() / 1000);
      if (second !== inspector.second) {
        inspector.second = second;
        inspector.sent = 0;
      }
      if (inspector.sent++ >= MAX_PER_SECOND) return;
      event.t = event.t || Date.now();
      sink(JSON.stringify(event));
    } catch {
      // Reporting never breaks the app.
    }
  }

  function text(value) {
    try {
      if (value instanceof Error) return value.message || String(value);
      return String(value);
    } catch {
      return "";
    }
  }

  function withoutQueryValues(url) {
    var base = url.split("#")[0];
    var index = base.indexOf("?");
    if (index < 0) return base.slice(0, 500);
    var keys = base
      .slice(index + 1)
      .split("&")
      .map(function (pair) {
        return pair.split("=")[0];
      })
      .filter(Boolean)
      .map(function (key) {
        return key + "=…";
      });
    return (base.slice(0, index) + "?" + keys.join("&")).slice(0, 500);
  }

  Object.defineProperty(g, "__opencuriaInspector", { value: inspector });
})(globalThis);

// Console output: React Native's console calls this hook for every line.
(function logs(g) {
  "use strict";
  var inspector = g.__opencuriaInspector;
  var LEVELS = ["debug", "info", "warn", "error"];
  inspector.hookLogs = function () {
    var logger = g.nativeLoggingHook;
    if (inspector.logs || typeof logger !== "function") return;
    inspector.logs = true;
    g.nativeLoggingHook = function (message, level) {
      inspector.report({
        kind: "log",
        level: LEVELS[level] || "info",
        message: inspector.text(message).slice(0, inspector.MAX_MESSAGE),
      });
      return logger.apply(this, arguments);
    };
  };
})(globalThis);

// Requests: fetch is built on XMLHttpRequest in React Native.
(function requests(g) {
  "use strict";
  var inspector = g.__opencuriaInspector;

  function reportWhenDone(request, info) {
    info.start = Date.now();
    request.addEventListener("loadend", function () {
      var status = request.status || 0;
      inspector.report({
        kind: "network",
        method: info.method.toUpperCase(),
        url: inspector.withoutQueryValues(info.url),
        status: status,
        durationMs: Date.now() - info.start,
        message: status ? "" : "Network request failed",
        t: info.start,
      });
    });
  }

  inspector.hookRequests = function () {
    var Request = g.XMLHttpRequest;
    if (inspector.xhr || !Request || !Request.prototype) return;
    inspector.xhr = true;
    var open = Request.prototype.open;
    var send = Request.prototype.send;
    Request.prototype.open = function (method, url) {
      this.__opencuria = {
        method: inspector.text(method || "GET"),
        url: inspector.text(url),
      };
      return open.apply(this, arguments);
    };
    Request.prototype.send = function () {
      var info = this.__opencuria;
      if (info && typeof this.addEventListener === "function")
        reportWhenDone(this, info);
      return send.apply(this, arguments);
    };
  };
})(globalThis);

// Expo replaces fetch with its native implementation (expo/fetch); React
// Native's own fetch polyfill runs on XMLHttpRequest, hooked above.
(function fetches(g) {
  "use strict";
  var inspector = g.__opencuriaInspector;

  function requestUrl(input) {
    if (typeof input === "string") return input;
    return inspector.text((input && input.url) || input);
  }

  function requestMethod(input, init) {
    var method = (init && init.method) || (input && input.method);
    return inspector.text(method || "GET").toUpperCase();
  }

  function reported(nativeFetch) {
    return function (input, init) {
      var method = requestMethod(input, init);
      var url = inspector.withoutQueryValues(requestUrl(input));
      var start = Date.now();
      var done = function (status, message) {
        inspector.report({
          kind: "network",
          method: method,
          url: url,
          status: status,
          durationMs: Date.now() - start,
          message: message,
          t: start,
        });
      };
      return nativeFetch.apply(this, arguments).then(
        function (response) {
          done((response && response.status) || 0, "");
          return response;
        },
        function (error) {
          var message = inspector.text(error).slice(0, inspector.MAX_MESSAGE);
          done(0, message || "Network request failed");
          throw error;
        },
      );
    };
  }

  inspector.hookFetch = function () {
    var nativeFetch = g.fetch;
    if (inspector.fetch || !inspector.xhr) return;
    if (typeof nativeFetch !== "function" || nativeFetch.polyfill) return;
    inspector.fetch = true;
    try {
      Object.defineProperty(g, "fetch", {
        value: reported(nativeFetch),
        writable: true,
        configurable: true,
        enumerable: true,
      });
    } catch {
      inspector.fetch = false;
    }
  };
})(globalThis);

// Uncaught errors, before React Native's own handler shows or reports them.
(function errors(g) {
  "use strict";
  var inspector = g.__opencuriaInspector;
  inspector.hookErrors = function () {
    var utils = g.ErrorUtils;
    if (inspector.errors || !utils) return;
    if (typeof utils.getGlobalHandler !== "function") return;
    inspector.errors = true;
    var previous = utils.getGlobalHandler();
    utils.setGlobalHandler(function (error, isFatal) {
      var message = (isFatal ? "Fatal: " : "") + inspector.text(error);
      inspector.report({
        kind: "error",
        level: "error",
        message: message.slice(0, inspector.MAX_MESSAGE),
      });
      if (typeof previous === "function") return previous(error, isFatal);
    });
  };
})(globalThis);

// Installs every hook; requests and errors exist only once the bundle ran,
// so it tries again shortly.
(function install(g) {
  "use strict";
  var inspector = g.__opencuriaInspector;
  function inspect() {
    inspector.hookLogs();
    inspector.hookRequests();
    inspector.hookFetch();
    inspector.hookErrors();
    var missing = !inspector.xhr || !inspector.fetch || !inspector.errors;
    if (!missing || typeof g.setTimeout !== "function") return;
    inspector.retries += 1;
    if (inspector.retries <= 100) g.setTimeout(inspect, 100);
  }
  inspect();
})(globalThis);
