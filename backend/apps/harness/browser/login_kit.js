/*
 * OpenCuria login kit: finds a page's login fields (user name, password,
 * one-time code) and sets their values the way typing does, so frameworks
 * like React see them. One expression, embedded where logins are filled:
 * the backend evaluates it in an isolated world of the workspace browser
 * (website and test logins, apps/harness/browser/login.py), the preview
 * bridge in the page itself (test logins, apps/previews/realtime/bridge.js).
 */
({
  find: function (doc) {
    var view = doc.defaultView || window;
    var visible = function (el) {
      if (!el || el.disabled || el.readOnly) return false;
      var box = el.getBoundingClientRect();
      if (box.width < 2 || box.height < 2) return false;
      var style = view.getComputedStyle(el);
      return style.visibility !== "hidden" && style.display !== "none";
    };
    var describe = function (el) {
      return [el.name, el.id, el.getAttribute("aria-label"), el.placeholder]
        .join(" ")
        .toLowerCase();
    };
    var auto = function (el) {
      return (el.getAttribute("autocomplete") || "").toLowerCase();
    };
    var isTotp = function (el) {
      return (
        auto(el).indexOf("one-time-code") !== -1 ||
        (el.type !== "password" &&
          /(^|[^a-z])(otp|totp|2fa|mfa|one.?time|verification.?code|auth.?code|security.?code|two.?factor)([^a-z]|$)/.test(
            describe(el)
          ))
      );
    };
    var inputs = Array.prototype.filter.call(doc.querySelectorAll("input"), visible);
    var passwords = inputs.filter(function (el) {
      return el.type === "password" && !isTotp(el);
    });
    var password =
      passwords.filter(function (el) {
        return auto(el) !== "new-password";
      })[0] || passwords[0];
    var totp = inputs.filter(isTotp)[0];
    var texts = inputs.filter(function (el) {
      return ["text", "email", "tel", ""].indexOf(el.type) !== -1 && !isTotp(el);
    });
    var first = function (list, test) {
      return list.filter(test)[0];
    };
    var pick = function (list) {
      return (
        first(list, function (el) {
          return /(^|\s)(username|email)(\s|$)/.test(auto(el));
        }) ||
        first(list, function (el) {
          return el.type === "email";
        }) ||
        first(list, function (el) {
          return /user|login|e-?mail|account|identifier/.test(describe(el));
        })
      );
    };
    var username;
    if (password) {
      var before = texts.filter(function (el) {
        return (
          el.form === password.form &&
          el.compareDocumentPosition(password) & Node.DOCUMENT_POSITION_FOLLOWING
        );
      });
      username = pick(before) || before[before.length - 1];
    } else if (!totp) {
      username = pick(texts);
    }
    return { username: username, password: password, totp: totp };
  },
  // The origin the fields' form submits to; null without a form.
  action: function (fields, doc) {
    var target = fields.password || fields.totp || fields.username;
    var form = target && target.form;
    if (!form) return null;
    var submitter = form.querySelector(
      "button[type=submit], input[type=submit], button:not([type])"
    );
    var action = (submitter && submitter.formAction) || form.action || doc.location.href;
    return new URL(action, doc.location.href).origin;
  },
  set: function (el, value) {
    el.focus();
    var setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  },
})
