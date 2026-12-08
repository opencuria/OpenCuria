import { onTestFinished, test } from "vitest";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { setTimeout as sleep } from "node:timers/promises";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import {
  DESKTOP,
  SERVER,
  definedEnvironment,
  imageBlocks,
  output,
} from "./testUtils.mjs";

const chromePath =
  process.env["CUA_TEST_CHROME"] ?? "/opt/google/chrome/chrome";
test(
  "real Chrome: navigate with native keys and paste, without activation or browser automation",
  {
    skip: !DESKTOP || !existsSync(chromePath),
  },
  async () => {
    const directory = await mkdtemp("/tmp/opencuria-cua-chrome-");
    const windowClass = `OpenCuriaBrowserTest${process.pid}`;
    const server = createServer((_, response) => {
      response.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      response.end(
        "<!doctype html><title>OpenCuria native browser verified</title><h1>Computer Use browser verification</h1><p>Navigation succeeded through native keyboard input.</p>",
      );
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    const chrome = spawn(
      chromePath,
      [
        "--no-sandbox",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--password-store=basic",
        "--use-mock-keychain",
        "--disable-dev-shm-usage",
        `--user-data-dir=${directory}`,
        `--class=${windowClass}`,
        "--window-position=20,20",
        "--window-size=1000,700",
        "about:blank",
      ],
      { stdio: "ignore" },
    );
    const client = new Client({
      name: "native-browser-contract",
      version: "1",
    });
    onTestFinished(async () => {
      await client.close();
      chrome.kill();
      if (chrome.exitCode === null) await once(chrome, "exit");
      server.close();
      await once(server, "close");
      await rm(directory, { recursive: true, force: true });
    });
    await client.connect(
      new StdioClientTransport({
        command: process.execPath,
        args: [SERVER],
        env: definedEnvironment({
          PATH: process.env["PATH"],
          DISPLAY: process.env["DISPLAY"],
          XAUTHORITY: process.env["XAUTHORITY"],
          DBUS_SESSION_BUS_ADDRESS: process.env["DBUS_SESSION_BUS_ADDRESS"],
          OPENCURIA_CUA_SESSION_ID: windowClass,
          OPENCURIA_CUA_TURN_ID: windowClass,
        }),
        stderr: "pipe",
      }),
    );
    /** @param {string} code */
    async function js(code) {
      const result = await client.callTool({ name: "js", arguments: { code } });
      assert.equal(result.isError, false, output(result));
      return result;
    }
    let windows = "";
    for (let attempt = 0; attempt < 50; attempt++) {
      windows = output(
        await js("nodeRepl.write(await cua.listWindows({emit:false}));"),
      );
      if (windows.includes(windowClass)) break;
      await sleep(100);
    }
    assert.ok(windows.includes(windowClass));
    const address = server.address();
    assert.ok(address !== null && typeof address === "object");
    const url = `http://127.0.0.1:${address.port}/`;
    await js(
      `var window = (await cua.listWindows({emit:false})).find(w=>w.app===${JSON.stringify(windowClass)}); var app = await cua.getApp({windowId:window.id});`,
    );
    await js(
      `await app.pressKey('ctrl+l'); await app.typeText(${JSON.stringify(url)}); await app.pressKey('Return');`,
    );
    let observed = "";
    for (let attempt = 0; attempt < 30; attempt++) {
      observed = output(await js("await cua.listWindows();"));
      if (observed.includes("OpenCuria native browser verified")) break;
      await sleep(100);
    }
    assert.ok(observed.includes("OpenCuria native browser verified"), observed);
    const screenshot = await js("await app.getAXStateAndScreenshot();");
    assert.equal(imageBlocks(screenshot).length, 1);
  },
);
