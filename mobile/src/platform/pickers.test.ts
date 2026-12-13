import { afterEach, assert, describe, expect, it, vi } from "vitest";
import {
  File,
  UploadType,
  __directories,
  __files,
  __setUpload,
  __uploads,
} from "./test-mocks/expo-file-system";
import { __setNextResult } from "./test-mocks/expo-image-picker";
import { FILE_TRANSFER_MAX_BYTES } from "@opencuria/chat-core/workspaceFiles";
import { clearPickedPhotoCache, pickPhoto, uploadAttachments } from "./pickers";

afterEach(() => {
  vi.restoreAllMocks();
  __files.clear();
  __directories.clear();
  __uploads.length = 0;
  clearPickedPhotoCache();
  __setNextResult({ canceled: true, assets: null });
});

describe("native picker upload adapter", () => {
  function uploadClient(path = "/workspace/.opencuria/user-uploaded/x") {
    const createUpload = vi.fn(() =>
      Promise.resolve({
        uploadUrl: "https://curia.test/api/v1/files/upload/token",
        expiresAt: 4_000_000_000,
        maxBytes: FILE_TRANSFER_MAX_BYTES,
      }),
    );
    const forget = vi.fn();
    __setUpload(() => ({
      status: 201,
      body: JSON.stringify({ path, size: 5 }),
      headers: {},
    }));
    return {
      client: { files: { createUpload, forget } },
      createUpload,
      forget,
    };
  }

  it("converts HEIC photos to JPEG, keeps others as picked and deletes adapter copies", async () => {
    const source = new File("file:///cache/IMG.HEIC");
    source.create();
    source.write("x".repeat(20));
    __setNextResult({
      canceled: false,
      assets: [
        {
          uri: source.uri,
          fileName: "IMG.HEIC",
          fileSize: source.size,
          mimeType: "image/heic",
          width: 4096,
          type: "image",
        },
      ],
    });
    const heic = await pickPhoto("library");
    expect(heic[0]).toMatchObject({
      name: "IMG.jpg",
      mimeType: "image/jpeg",
      size: 3,
      kind: "image",
    });
    const [converted] = heic;
    assert.exists(converted);
    const convertedUri = converted.uri;
    expect(new File(convertedUri).exists).toBe(true);
    clearPickedPhotoCache();
    expect(new File(convertedUri).exists).toBe(false);
    expect(source.exists).toBe(true);

    const large = new File("file:///cache/large.png");
    large.create();
    large.write("x".repeat(64));
    __setNextResult({
      canceled: false,
      assets: [
        {
          uri: large.uri,
          fileName: "large.png",
          fileSize: large.size,
          mimeType: "image/png",
          width: 4000,
          type: "image",
        },
      ],
    });
    const picked = await pickPhoto("library");
    expect(picked[0]).toMatchObject({
      uri: large.uri,
      name: "large.png",
      mimeType: "image/png",
      size: 64,
    });
  });

  it("uploads each file with one PUT and returns the path the server chose", async () => {
    const file = new File("file:///cache/source.txt");
    file.create();
    file.write("small");
    const saved = "/workspace/.opencuria/user-uploaded/source_file_1.txt";
    const { client, createUpload, forget } = uploadClient(saved);
    const paths = await uploadAttachments(client, "workspace", [
      { id: "a", uri: file.uri, name: "source file.txt" },
    ]);
    expect(createUpload).toHaveBeenCalledWith("workspace", {
      directory: "/workspace/.opencuria/user-uploaded",
      filename: "source_file.txt",
      size: 5,
      conflict: "rename",
    });
    expect(__uploads).toEqual([
      [
        "https://curia.test/api/v1/files/upload/token",
        file.uri,
        {
          httpMethod: "PUT",
          uploadType: UploadType.BINARY_CONTENT,
          headers: { "Content-Type": "application/octet-stream" },
        },
      ],
    ]);
    expect(paths).toEqual([saved]);
    expect(forget).toHaveBeenCalledWith("workspace", saved);
  });

  it("refuses files above the transfer limit before any upload", async () => {
    const small = new File("file:///cache/small.txt");
    small.create();
    small.write("small");
    const large = new File("file:///cache/large.bin");
    large.create();
    vi.spyOn(File.prototype, "size", "get").mockImplementation(function (
      this: File,
    ) {
      return this.uri === large.uri
        ? FILE_TRANSFER_MAX_BYTES + 1
        : (__files.get(this.uri)?.data.length ?? 0);
    });
    const { client, createUpload } = uploadClient();
    await expect(
      uploadAttachments(client, "workspace", [
        { id: "a", uri: small.uri, name: "small.txt" },
        { id: "b", uri: large.uri, name: "large.bin" },
      ]),
    ).rejects.toMatchObject({
      code: "size_limit",
      message: "large.bin is too large. Files up to 500 MB can be transferred.",
    });
    expect(createUpload).not.toHaveBeenCalled();
    expect(__uploads).toHaveLength(0);
  });

  it("reports refused uploads with the server's message", async () => {
    const file = new File("file:///cache/source.txt");
    file.create();
    file.write("small");
    const { client } = uploadClient();
    __setUpload(() => ({
      status: 507,
      body: JSON.stringify({
        detail: "The workspace disk is full.",
        code: "disk_full",
      }),
      headers: {},
    }));
    await expect(
      uploadAttachments(client, "workspace", [
        { id: "a", uri: file.uri, name: "source.txt" },
      ]),
    ).rejects.toMatchObject({
      code: "disk_full",
      message: "The workspace disk is full.",
    });
    __setUpload(() => ({ status: 502, body: "Bad gateway", headers: {} }));
    await expect(
      uploadAttachments(client, "workspace", [
        { id: "a", uri: file.uri, name: "source.txt" },
      ]),
    ).rejects.toMatchObject({
      code: "upload_failed",
      message: "The upload failed (502).",
    });
  });
});
