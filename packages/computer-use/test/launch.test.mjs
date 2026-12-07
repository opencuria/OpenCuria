import { test } from "node:test";
import assert from "node:assert/strict";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/launch.js")} */
const launch = await loadSource(new URL("../src/launch.ts", import.meta.url));

/** @typedef {import("../src/windowMatching.js").WindowInfo} WindowInfo */
/** @typedef {import("../src/windowMatching.js").AppInfo} AppInfo */

/**
 * A desktop whose launch opens `opens` (or fails) and whose apps are `apps`.
 * @param {{ apps: AppInfo[]; open?: WindowInfo[]; opens?: WindowInfo[]; fails?: boolean }} options
 */
function desktop({ apps, open = [], opens = [], fails = false }) {
  let windows = [...open];
  /** @type {unknown[]} */
  const written = [];
  /** @type {string[]} */
  const launched = [];
  /** @type {import("../src/protocol.js").Native} */
  const native = (op, args = {}) => {
    if (op === "apps") return Promise.resolve({ items: apps });
    if (op === "launch_app") {
      launched.push(String(args["app"]));
      if (fails) return Promise.reject(new Error("already running"));
      windows = [...windows, ...opens];
      return Promise.resolve({});
    }
    return Promise.reject(new Error(`unexpected ${op}`));
  };
  return {
    written,
    launched,
    desktop: {
      native,
      write: (/** @type {unknown} */ value) => written.push(value),
      windows: () => Promise.resolve(windows),
    },
  };
}

const CALC = { id: "org.gnome.Calculator.desktop", displayName: "Calculator" };

test("names an app only for queries a launch can satisfy", () => {
  assert.equal(launch.launchableName("Calculator"), "calculator");
  assert.equal(launch.launchableName({ app: "Calc" }), "calc");
  assert.equal(launch.launchableName({ app: "Calc", title: "x" }), undefined);
  assert.equal(launch.launchableName({ app: /calc/ }), undefined);
  assert.equal(launch.launchableName(/calc/), undefined);
});

test("returns the open window of an installed app without launching it", async () => {
  const window = { id: 5, app: "gnome-calculator", title: "Calculator" };
  const fake = desktop({
    apps: [{ ...CALC, windows: [window] }],
    open: [window],
  });
  assert.equal(
    await launch.installedAppWindow(fake.desktop, "calculator", "calculator", [
      window,
    ]),
    window,
  );
  assert.deepEqual(fake.launched, []);
});

test("launches the app and binds the window that stays", async () => {
  const window = { id: 7, app: "gnome-calculator", title: "Calculator" };
  const fake = desktop({ apps: [CALC], opens: [window] });
  assert.deepEqual(
    await launch.installedAppWindow(
      fake.desktop,
      "calculator",
      "calculator",
      [],
    ),
    window,
  );
  assert.deepEqual(fake.launched, ["org.gnome.Calculator.desktop"]);
});

test("hands over the dialog an app waits on when it refuses to start", async () => {
  const dialog = {
    id: 8,
    app: "gnome-calculator",
    title: "Calculator crashed",
    window_type: "dialog",
  };
  const fake = desktop({ apps: [CALC], open: [dialog], fails: true });
  assert.equal(
    await launch.installedAppWindow(
      fake.desktop,
      "calculator",
      "calculator",
      [],
    ),
    dialog,
  );
  assert.match(String(fake.written[0]), /Calculator is waiting for a dialog/);
  const plain = desktop({ apps: [CALC], fails: true });
  await assert.rejects(
    launch.installedAppWindow(plain.desktop, "calculator", "calculator", []),
    /already running/,
  );
});

test("asks for the exact name among several installed apps and ignores unknown ones", async () => {
  const apps = [
    { id: "calc-a.desktop", displayName: "Calc Pro" },
    { id: "calc-b.desktop", displayName: "Calc Lite" },
  ];
  await assert.rejects(
    launch.installedAppWindow(desktop({ apps }).desktop, "calc", "calc", []),
    /Several installed apps match "calc"; pass the exact name:\nCalc Pro \(calc-a\.desktop\)/,
  );
  assert.equal(
    await launch.installedAppWindow(
      desktop({ apps: [CALC] }).desktop,
      "editor",
      "editor",
      [],
    ),
    undefined,
  );
});
