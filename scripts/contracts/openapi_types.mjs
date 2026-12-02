// Generate the TypeScript types of the REST contract.
//
//   node scripts/contracts/openapi_types.mjs          # regenerate
//   node scripts/contracts/openapi_types.mjs --check  # fail on drift
//
// contracts/openapi.json is written by `python manage.py export_openapi` in
// backend/; openapi-typescript (pinned in the root package.json) renders it.
import openapiTS, { astToString } from "openapi-typescript";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const schemaPath = join(root, "contracts", "openapi.json");
const outputPath = join(
  root,
  "packages",
  "chat-core",
  "src",
  "generated",
  "openapi.ts",
);

const HEADER = `// Generated from contracts/openapi.json by openapi-typescript. Do not edit:
// change the API, run \`python manage.py export_openapi\` in backend/, then
// \`npm run generate:openapi\`.

`;

async function render() {
  const schema = JSON.parse(readFileSync(schemaPath, "utf8"));
  // Defaults make request fields optional; responses list them as required.
  const ast = await openapiTS(schema, { defaultNonNullable: false });
  return HEADER + astToString(ast);
}

const output = await render();
if (process.argv.includes("--check")) {
  let current = "";
  try {
    current = readFileSync(outputPath, "utf8");
  } catch {
    current = "";
  }
  if (current !== output) {
    process.stderr.write(
      "packages/chat-core/src/generated/openapi.ts is out of date; " +
        "run `npm run generate:openapi`.\n",
    );
    process.exit(1);
  }
} else {
  writeFileSync(outputPath, output);
}
