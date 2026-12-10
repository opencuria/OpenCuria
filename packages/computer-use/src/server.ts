import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import {
  CallToolRequestSchema,
  ListToolsRequestSchema,
  type CallToolResult,
} from "@modelcontextprotocol/sdk/types.js";
import { createSupervisor } from "./supervisor.js";
import {
  CuaError,
  TOOLS,
  VERSION,
  errorResult,
  isRuntimeContext,
  type RuntimeContext,
} from "./protocol.js";

type ToolArguments = Record<string, unknown>;
type ToolHandler = (
  args: ToolArguments,
  context: RuntimeContext,
  signal: AbortSignal,
) => Promise<CallToolResult>;

const supervisor = createSupervisor();

/** The backend's run context of a call; standalone runs name theirs in the environment. */
function runtimeContext(
  meta: Record<string, unknown> | undefined,
): RuntimeContext {
  const given = meta?.["opencuria/context"] ?? {
    session_id: process.env["OPENCURIA_CUA_SESSION_ID"] ?? "",
    turn_id: process.env["OPENCURIA_CUA_TURN_ID"] ?? "",
  };
  // A malformed context has no identity; bindContext rejects it.
  const context = isRuntimeContext(given)
    ? given
    : { session_id: "", turn_id: "" };
  return { ...context, request_meta: meta };
}

async function endTurn(
  args: ToolArguments,
  context: RuntimeContext,
): Promise<CallToolResult> {
  const turnId = args["turn_id"];
  const hook = args["hook_event_name"];
  if (
    args["session_id"] !== context.session_id ||
    typeof turnId !== "string" ||
    !turnId
  )
    throw new CuaError(
      "INVALID_CONTEXT",
      "Lifecycle identity does not match its owning session",
    );
  await supervisor.endTurn(turnId, typeof hook === "string" ? hook : "Stop");
  return { content: [{ type: "text", text: "" }], isError: false };
}

const TOOL_HANDLERS = new Map<string, ToolHandler>([
  [
    "js",
    async (args, context, signal) =>
      await supervisor.execute(args, context, signal),
  ],
  [
    "js_reset",
    async () => {
      await supervisor.reset();
      return {
        content: [{ type: "text", text: "js kernel reset" }],
        isError: false,
      };
    },
  ],
  ["turn_ended", endTurn],
]);

// The tools come as JSON Schema from contract.json, so the low-level server
// handles the requests (McpServer registers Zod-typed tools only).
const mcp = new McpServer(
  { name: "opencuria-computer-use", version: VERSION },
  { capabilities: { tools: {} } },
);
mcp.server.setRequestHandler(ListToolsRequestSchema, () => ({ tools: TOOLS }));
mcp.server.setRequestHandler(CallToolRequestSchema, async (request, extra) => {
  const args = request.params.arguments ?? {};
  const context = runtimeContext(request.params._meta);
  try {
    supervisor.bindContext(context);
    const handler = TOOL_HANDLERS.get(request.params.name);
    if (!handler)
      throw new CuaError("UNKNOWN_TOOL", "Unknown computer-use tool");
    return await handler(args, context, extra.signal);
  } catch (error) {
    return errorResult(error);
  }
});

let closing = false;
async function close(): Promise<void> {
  if (closing) return;
  closing = true;
  await supervisor.end();
  await mcp.close();
}
for (const signal of ["SIGTERM", "SIGINT"] as const)
  process.on(signal, () => {
    void close().finally(() => process.exit(0));
  });
process.stdin.on("end", () => {
  void close();
});
await mcp.connect(new StdioServerTransport());
