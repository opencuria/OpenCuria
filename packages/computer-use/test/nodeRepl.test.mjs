import { onTestFinished, test } from "vitest";
import assert from "node:assert/strict";
import { mkdtemp, rm, symlink, truncate, writeFile } from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadSource } from "./testUtils.mjs";

/** @type {typeof import("../src/nodeRepl.js")} */
const { imageContent, readWorkspaceFile } = await loadSource(
  new URL("../src/nodeRepl.ts", import.meta.url),
);

const PNG_BYTES = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a];
const JPEG_BYTES = [0xff, 0xd8, 0xff, 0xdb];
const WEBP_BYTES = Buffer.concat([
  Buffer.from("RIFF"),
  Buffer.from([0, 0, 0, 0]),
  Buffer.from("WEBP"),
]);

/** A folder under /tmp (a root readFile may read), removed after the test. */
async function folder() {
  const created = await mkdtemp("/tmp/opencuria-cua-repl-");
  onTestFinished(() => rm(created, { recursive: true, force: true }));
  return created;
}

/**
 * The type and base64 data of the image block an input shows.
 * @param {unknown} input
 */
async function shown(input) {
  const block = await imageContent(input);
  assert.deepEqual(block._meta, { "codex/imageDetail": "original" });
  return [block.mimeType, block.data];
}

/** @param {ArrayLike<number> | Buffer} bytes */
const base64 = (bytes) => Buffer.from(bytes).toString("base64");

test("a data URL names its type, also over a declared one", async () => {
  const data = base64(JPEG_BYTES);
  assert.deepEqual(await shown(`data:image/jpeg;base64,${data}`), [
    "image/jpeg",
    data,
  ]);
  assert.deepEqual(
    await shown({ bytes: `data:image/webp;base64,${data}`, mimeType: "x" }),
    ["image/webp", data],
  );
  assert.deepEqual(await shown("data:image/png;base64,"), ["image/png", ""]);
});

test("bytes, Buffers and file URLs are typed by their leading bytes", async () => {
  const dir = await folder();
  const file = path.join(dir, "picture");
  await writeFile(file, WEBP_BYTES);
  assert.deepEqual(await shown(pathToFileURL(file).href), [
    "image/webp",
    base64(WEBP_BYTES),
  ]);
  assert.deepEqual(await shown(new Uint8Array(PNG_BYTES)), [
    "image/png",
    base64(PNG_BYTES),
  ]);
  assert.deepEqual(await shown(Buffer.from(JPEG_BYTES)), [
    "image/jpeg",
    base64(JPEG_BYTES),
  ]);
});

test("a declared type wins over the bytes; null or no type leaves it to them", async () => {
  const unknown = new Uint8Array([7, 7, 7]);
  assert.deepEqual(await shown({ bytes: unknown, mimeType: "image/webp" }), [
    "image/webp",
    base64(unknown),
  ]);
  const png = new Uint8Array(PNG_BYTES);
  assert.deepEqual(
    (await shown({ bytes: png, mimeType: null }))[0],
    "image/png",
  );
  assert.deepEqual((await shown({ bytes: png }))[0], "image/png");
  assert.deepEqual(
    (await shown({ bytes: png, mimeType: undefined }))[0],
    "image/png",
  );
});

test("inputs that hold no image bytes are refused with the accepted forms", async () => {
  const forms = {
    message:
      "emitImage expects a data URL, file URL, image bytes, or { bytes, mimeType }.",
  };
  for (const input of [
    "picture.png",
    "data:image/gif;base64,R0lGOD",
    "data:image/png;base64,***",
    7,
    null,
    new ArrayBuffer(4),
    { bytes: [0x89, 0x50] },
    { data: new Uint8Array(PNG_BYTES) },
  ])
    await assert.rejects(imageContent(input), forms, String(input));
});

test("only PNG, JPEG and WebP are shown", async () => {
  const unsupported = { message: "Unsupported image format." };
  for (const input of [
    new Uint8Array([0x47, 0x49, 0x46, 0x38]),
    new Uint8Array([]),
    Buffer.from("RIFF\0\0\0\0WAVE"),
    { bytes: new Uint8Array(PNG_BYTES), mimeType: "image/svg+xml" },
    { bytes: new Uint8Array(PNG_BYTES), mimeType: 3 },
    { bytes: new Uint8Array(PNG_BYTES), mimeType: "" },
  ])
    await assert.rejects(imageContent(input), unsupported);
});

test("readFile gives text in the asked encoding or raw bytes", async () => {
  const file = path.join(await folder(), "notes.txt");
  await writeFile(file, "Größe ✓");
  assert.equal(await readWorkspaceFile(file), "Größe ✓");
  assert.equal(
    await readWorkspaceFile(file, { encoding: "hex" }),
    Buffer.from("Größe ✓").toString("hex"),
  );
  const bytes = await readWorkspaceFile(file, { encoding: null });
  assert.ok(bytes instanceof Uint8Array && !Buffer.isBuffer(bytes));
  assert.deepEqual(Buffer.from(bytes), Buffer.from("Größe ✓"));
});

test("readFile resolves relative paths against the working directory", async () => {
  const file = path.join(await folder(), "relative.txt");
  await writeFile(file, "found");
  assert.equal(
    await readWorkspaceFile(path.relative(process.cwd(), file)),
    "found",
  );
});

test("readFile reads regular files of up to 32 MiB; folders, larger and missing files fail", async () => {
  const dir = await folder();
  const limit = path.join(dir, "limit.bin");
  await writeFile(limit, "");
  await truncate(limit, 32 * 1024 * 1024);
  const read = await readWorkspaceFile(limit, { encoding: null });
  assert.equal(read.length, 32 * 1024 * 1024);
  await truncate(limit, 32 * 1024 * 1024 + 1);
  await assert.rejects(
    readWorkspaceFile(limit),
    /limit\.bin exceeds 32 MiB\.$/,
  );
  await assert.rejects(readWorkspaceFile(dir), /is not a regular file\.$/);
  await assert.rejects(readWorkspaceFile(path.join(dir, "missing")), {
    code: "ENOENT",
  });
});

test("readFile refuses non-paths and whatever resolves outside its roots", async () => {
  const dir = await folder();
  await symlink("/etc", path.join(dir, "etc"));
  const notAPath = { message: "readFile expects a file path." };
  await assert.rejects(readWorkspaceFile(42), notAPath);
  await assert.rejects(readWorkspaceFile(""), notAPath);
  const roots = [...new Set(["/workspace", "/tmp", process.cwd()])];
  const outside = { message: `readFile is limited to ${roots.join(", ")}.` };
  for (const file of ["/etc/passwd", "/", path.join(dir, "etc/passwd")])
    await assert.rejects(readWorkspaceFile(file), outside, file);
});
