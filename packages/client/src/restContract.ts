/**
 * Typed access to the REST contract (`contracts/openapi.json`).
 *
 * Paths are relative to the API root (`/api/v1`). For every path and method
 * the generated types give the path and query parameters, the JSON body and
 * the success response; {@link ApiClient} methods accept exactly those.
 */
import type { paths } from "@opencuria/chat-core/generated/openapi";

type ApiRoot = "/api/v1";

type Paths = {
  [P in keyof paths as P extends `${ApiRoot}${infer Path}`
    ? Path
    : never]: paths[P];
};

export type HttpMethod = "get" | "put" | "post" | "patch" | "delete";

/** API paths (relative to the API root) that support `M`. */
export type ApiPath<M extends HttpMethod> = {
  [P in keyof Paths]: Paths[P] extends Record<M, unknown> ? P : never;
}[keyof Paths];

/** The operation behind `M` on `P`. */
export type Operation<M extends HttpMethod, P extends ApiPath<M>> =
  Paths[P] extends Record<M, infer O> ? O : never;

/**
 * The JSON body of a response; `unknown` where the REST contract leaves the
 * shape to another contract (a free-form object), so callers must narrow it.
 */
type JsonContent<R> = R extends { content: { "application/json": infer C } }
  ? string extends keyof C
    ? unknown
    : C
  : undefined;

type SuccessStatus = 200 | 201 | 202 | 204;

/** The JSON body of an operation's success response (`undefined` for 204). */
export type SuccessBody<O> = O extends { responses: infer R }
  ? { [S in keyof R & SuccessStatus]: JsonContent<R[S]> }[keyof R &
      SuccessStatus]
  : never;

/** The JSON request body of an operation. */
type RequestBody<O> = O extends { requestBody?: infer B }
  ? B extends { content: { "application/json": infer C } }
    ? C
    : never
  : never;

type PathOption<O> = O extends { parameters: { path: infer P } }
  ? { path: P }
  : unknown;

type QueryOption<O> = O extends { parameters: { query: infer Q } }
  ? { query: Q }
  : O extends { parameters: { query?: infer Q } }
    ? [Q] extends [never]
      ? unknown
      : { query?: Q }
    : unknown;

type BodyOption<O> = O extends { requestBody: unknown }
  ? { body: RequestBody<O> }
  : [RequestBody<O>] extends [never]
    ? unknown
    : { body?: RequestBody<O> };

interface TransportOptions {
  signal?: AbortSignal | undefined;
  /** Extends the deadline for actions the server holds open. */
  timeoutMs?: number | undefined;
  /**
   * Send the request again while it gets no answer. Only for requests that may
   * arrive twice, such as a message with its own id.
   */
  repeat?: boolean | undefined;
  /** Overrides the client's cookie policy (OAuth flows). */
  credentials?: RequestCredentials | undefined;
}

/** Parameters, body and transport options of one call of `O`. */
type CallOptions<O> = TransportOptions &
  PathOption<O> &
  QueryOption<O> &
  BodyOption<O>;

/** `[options]`, optional when the operation needs no parameters or body. */
export type CallArgs<O> =
  object extends CallOptions<O>
    ? [options?: CallOptions<O>]
    : [options: CallOptions<O>];

type ParamValue = string | number | boolean;

/** What an implementation sees of {@link CallOptions}. */
export interface UntypedCallOptions extends TransportOptions {
  path?: Record<string, ParamValue>;
  query?: Record<string, ParamValue | readonly ParamValue[] | null | undefined>;
  body?: unknown;
}

/**
 * Fill `{name}` segments (percent-encoded) and append the defined query
 * parameters form-encoded; list values repeat their key.
 */
export function apiUrl(path: string, options: UntypedCallOptions = {}): string {
  const filled = path.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = options.path?.[name];
    if (value === undefined) {
      throw new TypeError(`Missing path parameter "${name}" for ${path}`);
    }
    return encodeURIComponent(String(value));
  });
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value === undefined || value === null) continue;
    const items: readonly ParamValue[] =
      typeof value === "object" ? value : [value];
    for (const item of items) query.append(key, String(item));
  }
  const text = query.toString();
  return text ? `${filled}?${text}` : filled;
}
