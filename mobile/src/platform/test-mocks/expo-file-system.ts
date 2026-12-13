const files = new Map<string, { data: string; encoding: string }>();
const directories = new Set<string>();

/** Body a `File.downloadFileAsync` URL serves (utf8); throwing fails it. */
type DownloadHandler = (
  url: string,
  destination: string,
) => Promise<string> | string;
/** Response an upload receives. */
type UploadHandler = (
  url: string,
  file: File,
  options?: UploadOptions,
) => Promise<UploadResult> | UploadResult;
let download: DownloadHandler = () => {
  throw new Error("No download handler");
};
let upload: UploadHandler = () => ({ status: 201, body: "{}", headers: {} });
/** Every download as `[url, destination uri, options]`. */
export const __downloads: [string, string, DownloadOptions | undefined][] = [];
/** Every upload as `[url, file uri, options]`. */
export const __uploads: [string, string, UploadOptions | undefined][] = [];
export const __setDownload = (handler: DownloadHandler): void => {
  download = handler;
};
export const __setUpload = (handler: UploadHandler): void => {
  upload = handler;
};

export const UploadType = { BINARY_CONTENT: 0, MULTIPART: 1 } as const;
export type UploadType = (typeof UploadType)[keyof typeof UploadType];
export interface UploadOptions {
  httpMethod?: "POST" | "PUT" | "PATCH";
  uploadType?: UploadType;
  headers?: Record<string, string>;
  signal?: AbortSignal;
}
export interface UploadResult {
  body: string;
  status: number;
  headers: Record<string, string>;
}
export interface DownloadOptions {
  headers?: Record<string, string>;
  idempotent?: boolean;
  signal?: AbortSignal;
}

function abortError(): Error {
  const error = new Error("The download was aborted.");
  error.name = "AbortError";
  return error;
}

function uriOf(...parts: (string | Directory)[]): string {
  return parts
    .map((part) =>
      part instanceof Directory ? part.uri.replace(/\/$/, "") : part,
    )
    .join("/");
}

/** Directories from the scheme down to `uri`, as `intermediates` creates them. */
function addWithAncestors(uri: string): void {
  const scheme = /^[a-z]+:\/\/\/?/.exec(uri)?.[0] ?? "";
  const segments = uri.slice(scheme.length).split("/").filter(Boolean);
  for (let index = 1; index <= segments.length; index += 1)
    directories.add(`${scheme}${segments.slice(0, index).join("/")}`);
}

export class Directory {
  readonly uri: string;
  constructor(...parts: (string | Directory)[]) {
    this.uri = uriOf(...parts);
  }
  get exists(): boolean {
    return directories.has(this.uri);
  }
  get name(): string {
    return this.uri.split("/").pop() ?? "";
  }
  /** Like expo-file-system: an existing directory fails unless `idempotent`. */
  create(options?: { intermediates?: boolean; idempotent?: boolean }): void {
    if (this.exists && options?.idempotent) return;
    if (this.exists) throw new Error("Unable to create: it already exists");
    if (options?.intermediates) addWithAncestors(this.uri);
    else directories.add(this.uri);
  }
  delete(): void {
    directories.delete(this.uri);
    for (const key of [...directories])
      if (key.startsWith(`${this.uri}/`)) directories.delete(key);
    for (const key of files.keys())
      if (key.startsWith(`${this.uri}/`)) files.delete(key);
  }
  /** Files and directories directly inside this one. */
  list(): (File | Directory)[] {
    const inside = (key: string) =>
      key.startsWith(`${this.uri}/`) &&
      !key.slice(this.uri.length + 1).includes("/");
    return [
      ...[...directories].filter(inside).map((key) => new Directory(key)),
      ...[...files.keys()].filter(inside).map((key) => new File(key)),
    ];
  }
}

export class File {
  readonly uri: string;
  constructor(...parts: (string | Directory)[]) {
    this.uri = uriOf(...parts);
  }
  /** Writes the handler's body to `destination`, like Android streaming into it. */
  static async downloadFileAsync(
    url: string,
    destination: File,
    options?: DownloadOptions,
  ): Promise<File> {
    __downloads.push([url, destination.uri, options]);
    if (options?.signal?.aborted) throw abortError();
    if (destination.exists && !options?.idempotent)
      throw new Error("DestinationAlreadyExists");
    const aborted = new Promise<never>((_, reject) =>
      options?.signal?.addEventListener(
        "abort",
        () => {
          reject(abortError());
        },
        {
          once: true,
        },
      ),
    );
    const body = await Promise.race([
      Promise.resolve().then(() => download(url, destination.uri)),
      aborted,
    ]);
    files.set(destination.uri, { data: body, encoding: "utf8" });
    return destination;
  }
  async upload(url: string, options?: UploadOptions): Promise<UploadResult> {
    if (!files.has(this.uri)) throw new Error("missing file");
    __uploads.push([url, this.uri, options]);
    return upload(url, this, options);
  }
  get exists(): boolean {
    return files.has(this.uri);
  }
  get size(): number {
    const item = files.get(this.uri);
    if (!item) return 0;
    return item.encoding === "base64"
      ? Math.floor((item.data.length * 3) / 4) -
          (item.data.endsWith("==") ? 2 : item.data.endsWith("=") ? 1 : 0)
      : item.data.length;
  }
  get name(): string {
    return this.uri.split("/").pop() ?? "";
  }
  /** Like expo-file-system: an existing file fails unless `overwrite`. */
  create(options?: { intermediates?: boolean; overwrite?: boolean }): void {
    if (this.exists && !options?.overwrite)
      throw new Error("Unable to create: it already exists");
    if (options?.intermediates)
      addWithAncestors(this.uri.slice(0, this.uri.lastIndexOf("/")));
    files.set(this.uri, { data: "", encoding: "utf8" });
  }
  write(data: string, options?: { encoding?: string }): void {
    files.set(this.uri, { data, encoding: options?.encoding ?? "utf8" });
  }
  base64(): Promise<string> {
    const item = files.get(this.uri);
    if (!item) return Promise.reject(new Error("missing file"));
    return Promise.resolve(
      item.encoding === "base64" ? item.data : btoa(item.data),
    );
  }
  text(): Promise<string> {
    const item = files.get(this.uri);
    if (!item) return Promise.reject(new Error("missing file"));
    return Promise.resolve(
      item.encoding === "base64" ? atob(item.data) : item.data,
    );
  }
  delete(): void {
    files.delete(this.uri);
  }
  moveSync(target: File, options?: { overwrite?: boolean }): void {
    const item = files.get(this.uri);
    if (!item) throw new Error("missing file");
    if (files.has(target.uri) && !options?.overwrite)
      throw new Error("target exists");
    files.set(target.uri, item);
    files.delete(this.uri);
  }
  copySync(target: File, options?: { overwrite?: boolean }): void {
    const item = files.get(this.uri);
    if (!item) throw new Error("missing file");
    if (files.has(target.uri) && !options?.overwrite)
      throw new Error("target exists");
    files.set(target.uri, { ...item });
  }
}

export const Paths = {
  cache: new Directory("file:///cache"),
  document: new Directory("file:///document"),
};
export const __files = files;
export const __directories = directories;
