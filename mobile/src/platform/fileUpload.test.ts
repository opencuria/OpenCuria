import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { File } from "expo-file-system";
import { UPLOAD_URL, uploadServer } from "./fileUpload.fixtures";
import { uploadFile } from "./fileUpload";
import {
  UploadType,
  __files,
  __setUpload,
  __uploads,
} from "./test-mocks/expo-file-system";

const TARGET = {
  directory: "/workspace/in",
  filename: "a.txt",
  conflict: "rename" as const,
};
const stored = {
  status: 201,
  body: JSON.stringify({ path: "/workspace/in/a_1.txt", size: 5 }),
  headers: {},
};

function picked(): File {
  const file = new File("file:///cache/a.txt");
  file.create();
  file.write("small");
  return file;
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  __files.clear();
  __uploads.length = 0;
});

it("streams the file from disk to the URL the server signed", async () => {
  __setUpload(() => stored);
  const { client, signed } = uploadServer();
  const { signal } = new AbortController();
  await expect(
    uploadFile(client, "ws-1", picked(), { ...TARGET, signal }),
  ).resolves.toBe("/workspace/in/a_1.txt");
  expect(signed).toEqual([{ workspaceId: "ws-1", ...TARGET, size: 5 }]);
  expect(__uploads).toEqual([
    [
      UPLOAD_URL,
      "file:///cache/a.txt",
      {
        httpMethod: "PUT",
        uploadType: UploadType.BINARY_CONTENT,
        headers: { "Content-Type": "application/octet-stream" },
        signal,
      },
    ],
  ]);
});

it("starts again when the transfer was cut, as in the background", async () => {
  const answers = vi
    .fn()
    .mockRejectedValueOnce(new Error("The network connection was lost."))
    .mockResolvedValueOnce({ status: 503, body: "", headers: {} })
    .mockResolvedValueOnce(stored);
  __setUpload(answers);
  const { client, signed } = uploadServer();
  const upload = uploadFile(client, "ws-1", picked(), TARGET);
  await vi.advanceTimersByTimeAsync(4_000);
  await expect(upload).resolves.toBe("/workspace/in/a_1.txt");
  expect(signed).toHaveLength(1);
  expect(answers).toHaveBeenCalledTimes(3);
});

it("ends with a file the system deleted meanwhile", async () => {
  __setUpload(() => Promise.reject(new Error("Lost.")));
  const { client } = uploadServer();
  const upload = uploadFile(client, "ws-1", picked(), TARGET).catch(
    (error: unknown) => error,
  );
  await vi.advanceTimersByTimeAsync(0);
  __files.clear();
  await vi.advanceTimersByTimeAsync(1_000);
  await expect(upload).resolves.toMatchObject({
    code: "file_unavailable",
    message: "Could not read a.txt.",
  });
  expect(__uploads).toHaveLength(1);
});
