/**
 * The processes of a session's supervisor (supervision.ts) in the installed
 * runtime: the JavaScript worker forked from worker.js and the Linux driver
 * (linux.py) that NativeClient starts, both next to this module. Process
 * wiring only: the tests run it bundled into a runtime folder, so coverage
 * leaves it out (vitest.config.ts) and ESLint keeps decisions out of it
 * (eslint.config.ts).
 */
import { fork } from "node:child_process";
import { fileURLToPath } from "node:url";
import { NativeClient } from "./native.js";
import { Supervisor } from "./supervision.js";

/** A supervisor over this runtime's worker and Linux driver. */
export function createSupervisor(): Supervisor {
  return new Supervisor({
    startWorker: () =>
      fork(fileURLToPath(new URL("./worker.js", import.meta.url)), [], {
        stdio: ["ignore", "pipe", "pipe", "ipc"],
        serialization: "advanced",
        execArgv: ["--max-old-space-size=256"],
        env: { PATH: "/usr/bin:/bin", HOME: process.env["HOME"] },
      }),
    driverClient: (context) => new NativeClient(context),
  });
}
