// Generate the TypeScript types of the /frontend realtime contract.
//
//   npm run generate:realtime   (node scripts/contracts/realtime_types.mjs)
//   npm run check:realtime      (... --check: fail on drift)
//   node scripts/contracts/realtime_types.mjs --stdout  # print (realtime.py)
//
// The payload types come from json-schema-to-typescript (pinned in the root
// package.json); the event name lists are rendered here. See realtime.py.
import { compile } from "json-schema-to-typescript";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const schemaPath = join(root, "contracts", "realtime", "frontend.schema.json");
const outputPath = join(
  root,
  "packages",
  "chat-core",
  "src",
  "generated",
  "realtimeFrontend.ts",
);

const HEADER = `// Generated from contracts/realtime/frontend.schema.json by
// scripts/contracts/realtime.py. Do not edit: change the schema and
// run \`python scripts/contracts/realtime.py\`.
`;

const LISTS = {
  server_events: ["SERVER_EVENT_NAMES", "ServerEvents", "server to client"],
  client_events: ["CLIENT_EVENT_NAMES", "ClientEvents", "client to server"],
};

async function render() {
  const schema = JSON.parse(readFileSync(schemaPath, "utf8"));
  const types = await compile(schema, schema.title, {
    additionalProperties: false,
    bannerComment: HEADER,
    format: true,
    strictIndexSignatures: true,
    unknownAny: true,
    unreachableDefinitions: true,
    style: { printWidth: 80 },
  });
  const lists = Object.entries(LISTS).map(([key, [name, map, what]]) => {
    const names = Object.keys(schema.properties[key].properties)
      .map((event) => `  "${event}",`)
      .join("\n");
    return `\n/** Every ${what} event name of the catalogue. */\nexport const ${name} = [\n${names}\n] as const satisfies readonly (keyof ${map})[];\n`;
  });
  return types + lists.join("");
}

const content = await render();
if (process.argv.includes("--stdout")) {
  process.stdout.write(content);
} else if (process.argv.includes("--check")) {
  let current = "";
  try {
    current = readFileSync(outputPath, "utf8");
  } catch {
    current = "";
  }
  if (current !== content) {
    process.stderr.write(
      "packages/chat-core/src/generated/realtimeFrontend.ts is out of date.\n" +
        "Regenerate with `npm run generate:realtime` " +
        "(`python scripts/contracts/realtime.py` regenerates every target).\n",
    );
    process.exitCode = 1;
  }
} else {
  writeFileSync(outputPath, content);
}
