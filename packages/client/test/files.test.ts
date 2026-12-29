import { afterEach, describe, expect, it, vi } from "vitest";
import { createClient } from "../src/client";
import { FileTransferError, type UploadAnswer } from "../src/files";
import { itemAt } from "@opencuria/chat-core/lists";
import {
  fetchStub,
  fileLinkEntry,
  jsonResponse,
  requestJson,
  requestPaths,
  requestUrl,
} from "./testUtils";

const NOW = 1_800_000_000;

function makeClient(
  fetch: typeof globalThis.fetch,
  organization = { id: "org-a" },
) {
  return createClient({
    apiBaseUrl: "https://api.example/api/v1",
    wsBaseUrl: "https://api.example",
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: () => undefined,
    getOrganizationId: () => organization.id,
    onAuthenticationExpired: () => undefined,
    fetch,
  });
}

/** A links answer for the paths a request asked for, valid for two hours. */
function linksAnswer(
  init: RequestInit | undefined,
  entry: (path: string) => Record<string, unknown> = (path) =>
    fileLinkEntry(path),
): Promise<Response> {
  return Promise.resolve(
    jsonResponse({
      files: requestPaths(init).map(entry),
      expires_at: NOW + 7200,
    }),
  );
}

/** Link entries for every path except `missing.png`, which is not found. */
function entryOrMissing(path: string): Record<string, unknown> {
  return path.endsWith("missing.png")
    ? { ...fileLinkEntry(path), error: "file_not_found" }
    : fileLinkEntry(path);
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("workspace file links", () => {
  it("batches same-tick requests into one call and resolves absolute URLs", async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const fetch = fetchStub((_input, init) =>
      linksAnswer(init, entryOrMissing),
    );
    const client = makeClient(fetch);
    const first = client.files.link("ws-1", "/workspace/a.png");
    const again = client.files.link("ws-1", "/workspace/a.png");
    const missing = client.files.link("ws-1", "/workspace/missing.png");
    const missingRefused = expect(missing).rejects.toMatchObject({
      code: "file_not_found",
    });
    await vi.advanceTimersByTimeAsync(0);

    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, init] = itemAt(fetch.mock.calls, 0);
    expect(url).toBe("https://api.example/api/v1/workspaces/ws-1/files/links/");
    expect(requestJson(init)).toEqual({
      paths: ["/workspace/a.png", "/workspace/missing.png"],
    });
    const link = await first;
    expect(await again).toBe(link);
    expect(link).toMatchObject({
      size: 1234,
      kind: "image",
      expiresAt: NOW + 7200,
      contentUrl:
        "https://api.example/api/v1/workspace-files/content/tok/a.png?v=1234-1700",
      thumbnailUrl:
        "https://api.example/api/v1/workspace-files/thumbnail/tok?v=1234-1700",
    });
    await missingRefused;

    // Cached until shortly before expiry, then renewed.
    expect(client.files.peekLink("ws-1", "/workspace/a.png")).toBe(link);
    await expect(client.files.link("ws-1", "/workspace/a.png")).resolves.toBe(
      link,
    );
    expect(fetch).toHaveBeenCalledTimes(1);
    vi.setSystemTime((NOW + 7200 - 60) * 1000);
    expect(client.files.peekLink("ws-1", "/workspace/a.png")).toBeUndefined();
    const renewed = client.files.link("ws-1", "/workspace/a.png");
    await vi.advanceTimersByTimeAsync(0);
    await renewed;
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("forgets links on request, on context change and rejects failed batches", async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    let fail = false;
    const fetch = fetchStub((_input, init) => {
      if (fail)
        return Promise.resolve(
          jsonResponse(
            { detail: "Workspace not found.", code: "workspace_not_found" },
            404,
          ),
        );
      return linksAnswer(init);
    });
    const client = makeClient(fetch);
    const pending = client.files.link("ws-1", "/workspace/a.png");
    await vi.advanceTimersByTimeAsync(0);
    await pending;
    client.files.forget("ws-1", "/workspace/a.png");
    expect(client.files.peekLink("ws-1", "/workspace/a.png")).toBeUndefined();

    fail = true;
    const refused = client.files.link("ws-1", "/workspace/b.png");
    const failure = refused.catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(0);
    const error = await failure;
    expect(error).toBeInstanceOf(FileTransferError);
    expect(error).toMatchObject({ code: "workspace_not_found" });
  });

  it("lets one caller abort without cancelling the shared batch", async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const fetch = fetchStub((_input, init) => linksAnswer(init));
    const client = makeClient(fetch);
    const controller = new AbortController();
    const aborted = client.files.link(
      "ws-1",
      "/workspace/a.png",
      controller.signal,
    );
    const kept = client.files.link("ws-1", "/workspace/a.png");
    controller.abort();
    await expect(aborted).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(0);
    await expect(kept).resolves.toMatchObject({ path: "/workspace/a.png" });
  });
});

describe("workspace file reads and uploads", () => {
  it("reads only the first bytes of a file with a Range request", async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const fetch = fetchStub((input, init) => {
      if (requestUrl(input).endsWith("/files/links/"))
        return Promise.resolve(
          jsonResponse({
            files: [
              fileLinkEntry("/workspace/notes.txt", { kind: "text", size: 10 }),
            ],
            expires_at: NOW + 7200,
          }),
        );
      expect(new Headers(init?.headers).get("Range")).toBe("bytes=0-3");
      return Promise.resolve(new Response("abcd", { status: 206 }));
    });
    const client = makeClient(fetch);
    const read = client.files.readBytes("ws-1", "/workspace/notes.txt", {
      maxBytes: 4,
    });
    await vi.advanceTimersByTimeAsync(0);
    const result = await read;
    expect(new TextDecoder().decode(result.bytes)).toBe("abcd");
    expect(result.truncated).toBe(true);
  });

  it("signs an upload, sends the bytes and reports server refusals", async () => {
    const fetch = fetchStub((input, init) => {
      const url = requestUrl(input);
      if (url.endsWith("/files/uploads/")) {
        expect(requestJson(init)).toEqual({
          directory: "/workspace/in",
          filename: "a.txt",
          size: 3,
          conflict: "rename",
        });
        return Promise.resolve(
          jsonResponse({
            upload_url: "/workspace-files/upload/tok",
            expires_at: NOW,
            max_bytes: 500 * 1024 * 1024,
          }),
        );
      }
      expect(url).toBe("https://api.example/api/v1/workspace-files/upload/tok");
      expect(init?.method).toBe("PUT");
      return Promise.resolve(
        jsonResponse({ path: "/workspace/in/a_1.txt", size: 3 }, 201),
      );
    });
    vi.stubGlobal("XMLHttpRequest", undefined);
    const client = makeClient(fetch);
    await expect(
      client.files.upload("ws-1", {
        directory: "/workspace/in",
        filename: "a.txt",
        body: new Blob(["abc"]),
      }),
    ).resolves.toEqual({ path: "/workspace/in/a_1.txt", size: 3 });

    const put = vi.fn();
    await expect(
      client.files.uploadWith(
        "ws-1",
        {
          directory: "/workspace",
          filename: "huge.bin",
          size: 501 * 1024 * 1024,
        },
        put,
      ),
    ).rejects.toMatchObject({ code: "file_too_large" });
    expect(put).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledTimes(2);
  });
});

describe("interrupted uploads", () => {
  const UPLOAD = {
    directory: "/workspace/in",
    filename: "a.txt",
    body: new Blob(["abc"]),
  };

  /** Signs uploads and answers their bytes with `answers` in turn. */
  function uploads(...answers: (() => Response)[]) {
    vi.useFakeTimers({ now: NOW * 1000 });
    vi.stubGlobal("XMLHttpRequest", undefined);
    const puts: string[] = [];
    const fetch = fetchStub((input) => {
      const url = requestUrl(input);
      if (url.endsWith("/files/uploads/"))
        return Promise.resolve(
          jsonResponse({
            upload_url: "/workspace-files/upload/tok",
            expires_at: NOW + 7200,
            max_bytes: 500 * 1024 * 1024,
          }),
        );
      puts.push(url);
      const answer = answers.shift();
      if (!answer) throw new Error("No answer left");
      return Promise.resolve().then(answer);
    });
    return { client: makeClient(fetch), puts };
  }

  const stored = () =>
    jsonResponse({ path: "/workspace/in/a.txt", size: 3 }, 201);
  const refusal = (status: number, code: string) => () =>
    jsonResponse({ detail: "No.", code }, status);

  it("start again by themselves", async () => {
    const { client, puts } = uploads(
      () => {
        throw new TypeError("Failed to fetch");
      },
      () => new Response("", { status: 502 }),
      refusal(503, "runner_offline"),
      stored,
    );
    const upload = client.files.upload("ws-1", UPLOAD);
    await vi.advanceTimersByTimeAsync(7_000);
    await expect(upload).resolves.toEqual({
      path: "/workspace/in/a.txt",
      size: 3,
    });
    expect(puts).toHaveLength(4);
  });

  it("end with the reason when the connection stays away", async () => {
    const { client, puts } = uploads(
      ...Array.from({ length: 8 }, () => () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    const upload = client.files
      .upload("ws-1", UPLOAD)
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(61_000);
    await expect(upload).resolves.toMatchObject({
      code: "network",
      message: "The upload failed. Check your connection.",
    });
    expect(puts).toHaveLength(8);
  });

  it("start again also when an app sends the bytes itself", async () => {
    const { client } = uploads();
    const saved = JSON.stringify({ path: "/workspace/in/a.txt", size: 3 });
    const put = vi
      .fn<(url: string) => Promise<UploadAnswer>>()
      .mockRejectedValueOnce(new Error("The network connection was lost."))
      .mockResolvedValueOnce({ status: 503, body: "" })
      .mockResolvedValueOnce({ status: 201, body: saved });
    const input = { directory: "/workspace/in", filename: "a.txt", size: 3 };
    const upload = client.files.uploadWith("ws-1", input, put);
    await vi.advanceTimersByTimeAsync(4_000);
    await expect(upload).resolves.toMatchObject({
      path: "/workspace/in/a.txt",
    });
    const url = "https://api.example/api/v1/workspace-files/upload/tok";
    expect(put.mock.calls).toEqual([[url], [url], [url]]);

    // What the app itself says about its file is final.
    put.mockRejectedValueOnce(new FileTransferError("Gone.", "unreadable"));
    await expect(
      client.files.uploadWith("ws-1", input, put),
    ).rejects.toMatchObject({ code: "unreadable" });
    const stopped = AbortSignal.abort();
    await expect(
      client.files.uploadWith("ws-1", input, put, stopped),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(put).toHaveBeenCalledTimes(4);
  });

  it("tell refusals from a server that cannot be reached", async () => {
    const refused = uploads(
      ...Array.from({ length: 8 }, () => refusal(503, "runner_offline")),
    );
    const upload = refused.client.files
      .upload("ws-1", UPLOAD)
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(61_000);
    await expect(upload).resolves.toMatchObject({
      status: 503,
      code: "runner_offline",
    });

    const away = makeClient(
      fetchStub(() => Promise.reject(new TypeError("Failed to fetch"))),
    );
    const unsigned = away.files
      .upload("ws-1", UPLOAD)
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(120_000);
    await expect(unsigned).resolves.toMatchObject({
      status: undefined,
      code: "network",
      message: "The upload could not start.",
    });
  });

  it("are not repeated when refused or cancelled", async () => {
    const { client, puts } = uploads(refusal(404, "link_expired"), () => {
      throw new TypeError("Failed to fetch");
    });
    await expect(client.files.upload("ws-1", UPLOAD)).rejects.toMatchObject({
      code: "link_expired",
    });
    expect(puts).toHaveLength(1);

    const controller = new AbortController();
    const cancelled = client.files
      .upload("ws-1", { ...UPLOAD, signal: controller.signal })
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(100);
    controller.abort();
    await vi.advanceTimersByTimeAsync(0);
    await expect(cancelled).resolves.toMatchObject({ name: "AbortError" });
    expect(puts).toHaveLength(2);
  });
});

describe("workspace file link context", () => {
  it("drops cached links when the REST client is replaced", async () => {
    vi.useFakeTimers({ now: NOW * 1000 });
    const { ApiClient } = await import("../src/api");
    const { createWorkspaceFilesApi } = await import("../src/files");
    const fetch = fetchStub((_input, init) => linksAnswer(init));
    const make = (base: string) =>
      new ApiClient({
        apiBaseUrl: base,
        getAccessToken: () => "access",
        getRefreshToken: () => "refresh",
        setTokens: () => undefined,
        getOrganizationId: () => "org",
        onAuthenticationExpired: () => undefined,
        fetch,
      });
    let client = make("https://a.example/api/v1");
    const files = createWorkspaceFilesApi(() => client);
    const first = files.link("ws-1", "/workspace/a.png");
    await vi.advanceTimersByTimeAsync(0);
    expect((await first).contentUrl.startsWith("https://a.example/")).toBe(
      true,
    );
    client = make("https://b.example/api/v1");
    expect(files.peekLink("ws-1", "/workspace/a.png")).toBeUndefined();
  });
});
