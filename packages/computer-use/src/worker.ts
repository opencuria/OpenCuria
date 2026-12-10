/**
 * The worker process the supervisor forks for a session: it hosts the
 * session's kernel (kernel.ts) and wires it to this process (inspector, IPC,
 * unhandled rejections). Process wiring only: the tests run it as a child
 * process, so coverage leaves it out (vitest.config.ts) and ESLint keeps
 * decisions out of it (eslint.config.ts).
 */
import inspector from "node:inspector";
import { Kernel } from "./kernel.js";
import type { SupervisorMessage } from "./protocol.js";

const session = new inspector.Session();
session.connect();
const kernel = new Kernel(session, process);
Object.assign(globalThis, kernel.globals);

process.on("message", (message: SupervisorMessage) => {
  kernel.receive(message);
});
process.on("unhandledRejection", (reason: unknown) => {
  kernel.reportRejection(reason);
});
process.on("disconnect", () => process.exit(0));
