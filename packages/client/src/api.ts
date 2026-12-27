import { isRecord } from "@opencuria/chat-core/records";
import type { TokenPair } from "./types/account";
import {
  READ_TRIES_OFFLINE,
  REPEAT_MESSAGE,
  REPEAT_READ,
  repeatRequest,
} from "./repeat";
import {
  apiUrl,
  type ApiPath,
  type CallArgs,
  type HttpMethod,
  type Operation,
  type SuccessBody,
  type UntypedCallOptions,
} from "./restContract";

export type FetchLike = typeof fetch;

export class ApiRequestError extends Error {
  readonly status: number;
  readonly code: string;
  readonly data: unknown;

  constructor(status: number, detail: string, code = "error", data?: unknown) {
    super(detail);
    this.name = "ApiRequestError";
    this.status = status;
    this.code = code;
    this.data = data;
  }
}

/** What a gateway answers while the server behind it is away. */
const GATEWAY_STATUSES: ReadonlySet<number> = new Set([502, 503, 504]);

/** `fetch` found no server. (By name: a runtime may have several realms.) */
function isNetworkError(error: unknown): boolean {
  return error instanceof Error && error.name === "TypeError";
}

/**
 * The request got no answer that says what became of it: the server may have
 * carried it out, now or later.
 */
export function isUnanswered(error: unknown): boolean {
  if (error instanceof ApiRequestError)
    return error.code === "timeout" || GATEWAY_STATUSES.has(error.status);
  return isNetworkError(error);
}

/** The answer to a repeated message; null when the server has taken it since. */
export async function unlessSent<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (
      error instanceof ApiRequestError &&
      error.code === "message_already_sent"
    )
      return null;
    throw error;
  }
}

/** The server does not have what was asked for (any more). */
export function isGone(error: unknown): boolean {
  return error instanceof ApiRequestError && error.status === 404;
}

/** The server answered that everything stays as it is. */
export function isRefused(error: unknown): boolean {
  return (
    error instanceof ApiRequestError &&
    error.status < 500 &&
    !isGone(error) &&
    !isUnanswered(error)
  );
}

/** The run ended before the message could join it. */
export function isNoActiveRun(error: unknown): boolean {
  return error instanceof ApiRequestError && error.code === "no_active_run";
}

/** The request did not reach the server; its own refusals carry a code. */
export function isUnreached(error: unknown): boolean {
  if (error instanceof ApiRequestError)
    return error.code === "error" && GATEWAY_STATUSES.has(error.status);
  return isNetworkError(error);
}

/** A read is worth another try while the server restarts, not for long offline. */
function mayReadAgain(error: unknown, tries: number): boolean {
  return (
    isUnreached(error) && (!isNetworkError(error) || tries < READ_TRIES_OFFLINE)
  );
}

export interface ApiClientOptions {
  apiBaseUrl: string;
  getAccessToken: () => string | null;
  getRefreshToken: () => string | null;
  setTokens: (tokens: TokenPair) => Promise<void> | void;
  getOrganizationId: () => string | null;
  onAuthenticationExpired: () => void;
  fetch?: FetchLike | undefined;
  /** Ambient cookie policy: browser clients use same-origin; native clients omit cookies. */
  credentials?: RequestCredentials | undefined;
  /** Deadline for a full request (including body/auth retry); defaults to 30s. */
  requestTimeoutMs?: number | undefined;
}

export interface ApiContext {
  baseUrl: string;
  organizationId: string | null;
  accessToken: string | null;
  refreshToken: string | null;
  generation: number;
}

export interface ApiResponse<T> {
  ok: boolean;
  status: number;
  data: T;
}

interface RefreshSuccess {
  kind: "refreshed";
}

interface RefreshRejected {
  kind: "rejected";
}

interface RefreshUnavailable {
  kind: "unavailable";
  /** Why nobody knows whether the session goes on. */
  error: unknown;
}

type RefreshOutcome = RefreshSuccess | RefreshRejected | RefreshUnavailable;

/**
 * Sign-in endpoints: a 401 there means wrong credentials, not an expired
 * token, so it never triggers a refresh. Every other endpoint (also the own
 * account's under /auth/: profile, sessions, password, logout) refreshes.
 */
const SIGN_IN_PATHS: ReadonlySet<string> = new Set([
  "/auth/login/",
  "/auth/refresh/",
  "/auth/sso/callback/",
]);

function signsIn(path: string): boolean {
  return SIGN_IN_PATHS.has(path.split("?", 1)[0] ?? path);
}
const DEFAULT_REQUEST_TIMEOUT_MS = 30_000;

/** The reason the caller aborted with; an AbortError when it gave none. */
function abortReason(signal: AbortSignal): Error {
  const reason: unknown = signal.reason;
  if (reason instanceof Error) return reason;
  const error = new Error("Request aborted");
  error.name = "AbortError";
  return error;
}

function assertNotAborted(signal: AbortSignal): void {
  if (signal.aborted) throw abortReason(signal);
}

function normalizeBaseUrl(value: string): string {
  return value.replace(/\/+$/, "");
}

function safeApiPath(path: string): string {
  // API methods intentionally accept paths relative to the configured API root.
  // Never allow caller-provided absolute/protocol-relative URLs to receive auth:
  // a path starts with exactly one slash, so it names no scheme and no host.
  if (!path.startsWith("/") || path.startsWith("//")) {
    throw new ApiRequestError(
      0,
      "API path must be a same-origin absolute path",
      "invalid_path",
    );
  }
  return path;
}

/** The first schema error of a 422, which Django Ninja lists as Pydantic errors. */
function validationDetail(detail: unknown): string | null {
  const first: unknown = Array.isArray(detail) ? detail[0] : null;
  if (!isRecord(first)) return null;
  const loc = first["loc"];
  const msg = first["msg"];
  if (typeof msg !== "string" || !msg) return null;
  // `["body", "payload", "pointers", 0, "t_ms"]` names `pointers.0.t_ms`.
  const field = Array.isArray(loc) ? loc.slice(loc[0] === "body" ? 2 : 1) : [];
  return field.length ? `${field.join(".")}: ${msg}` : msg;
}

function errorPayload({ data, status }: ApiResponse<unknown>): {
  detail: string;
  code: string;
} {
  const payload = isRecord(data) ? data : {};
  const { detail, message, code } = payload;
  return {
    detail:
      typeof detail === "string"
        ? detail
        : typeof message === "string"
          ? message
          : (validationDetail(detail) ??
            `The server answered with error ${String(status)}.`),
    code: typeof code === "string" && code ? code : "error",
  };
}

/** The token pair of a refresh response, or null when it lacks one. */
async function readTokenPair(response: Response): Promise<TokenPair | null> {
  const data: unknown = await response.json();
  if (!isRecord(data)) return null;
  const { access_token, refresh_token } = data;
  return typeof access_token === "string" &&
    access_token &&
    typeof refresh_token === "string" &&
    refresh_token
    ? { access_token, refresh_token }
    : null;
}

/** One HTTP request as the client sends it (path relative to the API root). */
interface RequestSpec {
  method: string;
  path: string;
  body: unknown;
  credentials: RequestCredentials;
}

/** A first attempt that the server answered with 401. */
interface UnauthorizedAttempt {
  context: ApiContext;
  response: Response;
  signal: AbortSignal;
  /** Keep the 401 instead of expiring the session when refresh fails. */
  preserveHttpErrors: boolean;
}

/** A request that was refused while the server could not renew its token. */
function sessionUnverified(): ApiRequestError {
  return new ApiRequestError(
    503,
    "The server could not confirm your sign-in. Try again.",
  );
}

/** An answer that broke off, as when the server is stopped while it sends. */
function answerLost(): ApiRequestError {
  return new ApiRequestError(502, "The server's answer broke off. Try again.");
}

/** A refresh that failed says nothing about the session. */
function unavailable(error?: unknown): RefreshUnavailable {
  return {
    kind: "unavailable",
    error: isUnanswered(error) ? error : sessionUnverified(),
  };
}

/** Bearer and organization headers of an API context. */
export function authHeaders(
  context: Pick<ApiContext, "organizationId">,
  accessToken: string | null,
): Record<string, string> {
  const headers: Record<string, string> = {};
  if (accessToken) headers["Authorization"] = `Bearer ${accessToken}`;
  if (context.organizationId)
    headers["X-Organization-Id"] = context.organizationId;
  return headers;
}

/** Single-flight identity of a refresh: context generation, scope and token. */
function refreshKey(context: ApiContext): string {
  return [
    String(context.generation),
    context.baseUrl,
    context.organizationId ?? "",
    context.refreshToken ?? "",
  ].join(":");
}

/** Framework-neutral REST client with context-safe single-flight token refresh. */
export class ApiClient {
  private readonly fetchImpl: FetchLike;
  private readonly requestTimeoutMs: number;
  private generation = 0;
  private observedContext = "";
  private contextListeners = new Set<() => void>();
  private refreshFlights = new Map<string, Promise<RefreshOutcome>>();
  private rejectedRefreshes = new Set<string>();
  private expiredGenerations = new Set<number>();

  constructor(private readonly options: ApiClientOptions) {
    // Resolved per request, so polyfills and test doubles installed after the
    // client exists are used.
    this.fetchImpl =
      options.fetch ?? ((input, init) => globalThis.fetch(input, init));
    this.requestTimeoutMs = Math.max(
      1,
      options.requestTimeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS,
    );
    this.request = this.request.bind(this);
    this.requestWithStatus = this.requestWithStatus.bind(this);
    this.get = this.get.bind(this);
    this.post = this.post.bind(this);
    this.put = this.put.bind(this);
    this.patch = this.patch.bind(this);
    this.delete = this.delete.bind(this);
    this.getWithStatus = this.getWithStatus.bind(this);
  }

  /** The API base URL of the current context. */
  get baseUrl(): string {
    return this.getContext().baseUrl;
  }

  /** Current auth/org/base context; also advances generation on external context changes. */
  getContext(): ApiContext {
    const baseUrl = normalizeBaseUrl(this.options.apiBaseUrl);
    const organizationId = this.options.getOrganizationId();
    const accessToken = this.options.getAccessToken();
    const refreshToken = this.options.getRefreshToken();
    const hasAuth = Boolean(accessToken) || Boolean(refreshToken);
    const key = JSON.stringify([baseUrl, organizationId, hasAuth]);
    const changed =
      Boolean(this.observedContext) && this.observedContext !== key;
    if (changed) this.generation += 1;
    this.observedContext = key;
    if (changed) {
      for (const listener of [...this.contextListeners]) listener();
    }
    return {
      baseUrl,
      organizationId,
      accessToken,
      refreshToken,
      generation: this.generation,
    };
  }

  /** Request with the client's cookie policy, overridable for OAuth actions. */
  private spec(
    method: string,
    path: string,
    options: Pick<UntypedCallOptions, "body" | "credentials">,
  ): RequestSpec {
    return {
      method,
      path,
      body: options.body,
      credentials: options.credentials ?? this.options.credentials ?? "omit",
    };
  }

  /** `timeoutMs` extends the deadline for actions the server holds open. */
  private request<T>(
    spec: RequestSpec,
    signal?: AbortSignal,
    timeoutMs: number = this.requestTimeoutMs,
  ): Promise<T> {
    return this.withRequestTimeout(
      (requestSignal) => this.performRequest<T>(spec, requestSignal),
      signal,
      timeoutMs,
    ).then((result) => {
      if (!result.ok) {
        const error = errorPayload(result);
        throw new ApiRequestError(
          result.status,
          error.detail,
          error.code,
          result.data,
        );
      }
      return result.data;
    });
  }

  /** Execute with the same auth/retry behavior but preserve non-2xx payloads. */
  private requestWithStatus<T>(
    spec: RequestSpec,
    signal?: AbortSignal,
  ): Promise<ApiResponse<T>> {
    return this.withRequestTimeout(
      (requestSignal) => this.performRequest<T>(spec, requestSignal, true),
      signal,
    );
  }

  /** Settle even if a native fetch/body reader fails to react to abort. */
  private async withRequestTimeout<T>(
    operation: (signal: AbortSignal) => Promise<T>,
    signal?: AbortSignal,
    timeoutMs: number = this.requestTimeoutMs,
  ): Promise<T> {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let onAbort: (() => void) | undefined;
    try {
      return await new Promise<T>((resolve, reject) => {
        const abort = (reason: Error) => {
          reject(reason);
          controller.abort(reason);
        };
        if (signal) {
          onAbort = () => {
            abort(abortReason(signal));
          };
          if (signal.aborted) {
            onAbort();
            return;
          }
          signal.addEventListener("abort", onAbort, { once: true });
        }
        timer = setTimeout(() => {
          abort(
            new ApiRequestError(
              0,
              "The server request timed out. Check your connection and retry.",
              "timeout",
            ),
          );
        }, timeoutMs);
        operation(controller.signal).then(resolve, reject);
      });
    } finally {
      if (timer !== undefined) clearTimeout(timer);
      if (onAbort) signal?.removeEventListener("abort", onAbort);
    }
  }

  /** GET a contract path; parameters and response follow `contracts/openapi.json`. */
  get<P extends ApiPath<"get">>(
    path: P,
    ...options: CallArgs<Operation<"get", P>>
  ): Promise<SuccessBody<Operation<"get", P>>>;
  get(path: string, options?: UntypedCallOptions): Promise<unknown> {
    return this.call("get", path, options);
  }

  /** POST to a contract path. */
  post<P extends ApiPath<"post">>(
    path: P,
    ...options: CallArgs<Operation<"post", P>>
  ): Promise<SuccessBody<Operation<"post", P>>>;
  post(path: string, options?: UntypedCallOptions): Promise<unknown> {
    return this.call("post", path, options);
  }

  /** PUT to a contract path. */
  put<P extends ApiPath<"put">>(
    path: P,
    ...options: CallArgs<Operation<"put", P>>
  ): Promise<SuccessBody<Operation<"put", P>>>;
  put(path: string, options?: UntypedCallOptions): Promise<unknown> {
    return this.call("put", path, options);
  }

  /** PATCH a contract path. */
  patch<P extends ApiPath<"patch">>(
    path: P,
    ...options: CallArgs<Operation<"patch", P>>
  ): Promise<SuccessBody<Operation<"patch", P>>>;
  patch(path: string, options?: UntypedCallOptions): Promise<unknown> {
    return this.call("patch", path, options);
  }

  /** DELETE a contract path. */
  delete<P extends ApiPath<"delete">>(
    path: P,
    ...options: CallArgs<Operation<"delete", P>>
  ): Promise<SuccessBody<Operation<"delete", P>>>;
  delete(path: string, options?: UntypedCallOptions): Promise<unknown> {
    return this.call("delete", path, options);
  }

  /** {@link get} that keeps non-2xx payloads instead of throwing. */
  getWithStatus<P extends ApiPath<"get">>(
    path: P,
    ...options: CallArgs<Operation<"get", P>>
  ): Promise<ApiResponse<SuccessBody<Operation<"get", P>> | undefined>>;
  getWithStatus(
    path: string,
    options: UntypedCallOptions = {},
  ): Promise<ApiResponse<unknown>> {
    return this.requestWithStatus(
      this.spec("GET", apiUrl(path, options), {
        credentials: options.credentials,
      }),
      options.signal,
    );
  }

  /**
   * Reads are tried again while the server is unreachable, and so are the
   * requests that ask for it (`repeat`) while they get no answer; never for
   * another user, organization or server than the first try.
   */
  private call(
    method: HttpMethod,
    path: string,
    options: UntypedCallOptions = {},
  ): Promise<unknown> {
    const spec = this.spec(method, apiUrl(path, options), options);
    const { signal, timeoutMs } = options;
    const send = () => this.request(spec, signal, timeoutMs);
    if (method !== "get" && !options.repeat) return send();
    const [policy, isLost] = options.repeat
      ? [REPEAT_MESSAGE, isUnanswered]
      : [REPEAT_READ, mayReadAgain];
    const { generation } = this.getContext();
    return repeatRequest(
      send,
      policy,
      (error, tries) =>
        isLost(error, tries) && this.getContext().generation === generation,
      signal,
    );
  }

  /** Call after a caller changes tokens outside this client's refresh/login flows. */
  notifyTokensChanged(): void {
    this.generation += 1;
    for (const listener of [...this.contextListeners]) listener();
  }

  /** Notify dependent transports when logout, org, API base, or explicit token context changes. */
  onContextChange(callback: () => void): () => void {
    this.contextListeners.add(callback);
    return () => this.contextListeners.delete(callback);
  }

  /** Share the same safe refresh flow with realtime Socket.IO auth recovery. */
  async refreshAccessToken(): Promise<boolean> {
    const context = this.getContext();
    const outcome = await this.refresh(context);
    if (outcome.kind === "rejected") this.expireIfCurrent(context);
    return outcome.kind === "refreshed";
  }

  private async performRequest<T>(
    spec: RequestSpec,
    signal: AbortSignal,
    preserveHttpErrors = false,
  ): Promise<ApiResponse<T>> {
    const request: RequestSpec = {
      ...spec,
      method: spec.method.toUpperCase(),
      path: safeApiPath(spec.path),
    };
    const context = this.getContext();
    const response = await this.send(request, context, signal);
    assertNotAborted(signal);
    if (response.status !== 401 || signsIn(request.path))
      return this.toApiResponse<T>(response);
    return this.toApiResponse<T>(
      await this.afterUnauthorized(request, {
        context,
        response,
        signal,
        preserveHttpErrors,
      }),
    );
  }

  /**
   * The response a 401 stands for: once more with a token that was renewed, by
   * this request, another one or another tab. The 401 itself remains only for a
   * session that is over; while nobody could tell, there is no answer.
   */
  private async afterUnauthorized(
    request: RequestSpec,
    attempt: UnauthorizedAttempt,
  ): Promise<Response> {
    const { context: initial, signal } = attempt;
    let renewal: RefreshOutcome = unavailable();
    if (this.sameScope(initial, this.getContext())) {
      if (!initial.refreshToken) return attempt.response;
      renewal = await this.refresh(initial);
      assertNotAborted(signal);
    }
    const current = this.getContext();
    // Another user, organization or server: the request was not made for it.
    if (!this.sameGenerationScope(initial, current)) throw sessionUnverified();
    if (
      renewal.kind === "refreshed" ||
      current.accessToken !== initial.accessToken
    )
      return this.send(request, current, signal);
    if (renewal.kind === "unavailable") throw renewal.error;
    if (!attempt.preserveHttpErrors) this.expireIfCurrent(initial);
    return attempt.response;
  }

  private sameGenerationScope(left: ApiContext, right: ApiContext): boolean {
    return (
      left.generation === right.generation &&
      left.baseUrl === right.baseUrl &&
      left.organizationId === right.organizationId
    );
  }

  private sameScope(left: ApiContext, right: ApiContext): boolean {
    return (
      this.sameGenerationScope(left, right) &&
      left.accessToken === right.accessToken &&
      left.refreshToken === right.refreshToken
    );
  }

  private async refresh(context: ApiContext): Promise<RefreshOutcome> {
    if (!context.refreshToken) return unavailable();
    const key = refreshKey(context);
    const existing = this.refreshFlights.get(key);
    if (existing) return existing;
    if (this.rejectedRefreshes.has(key)) return { kind: "rejected" };

    // Refresh is shared by REST and realtime. Give it its own deadline so a
    // stalled refresh cannot pin the single-flight entry for every future load.
    const flight = this.withRequestTimeout((signal) =>
      this.exchangeRefreshToken(context, key, signal),
    ).catch(unavailable);
    this.refreshFlights.set(key, flight);
    try {
      return await flight;
    } finally {
      if (this.refreshFlights.get(key) === flight)
        this.refreshFlights.delete(key);
      const currentKey = refreshKey(this.getContext());
      for (const rejectedKey of this.rejectedRefreshes) {
        if (rejectedKey !== currentKey)
          this.rejectedRefreshes.delete(rejectedKey);
      }
    }
  }

  /** POST the refresh token; a 401/403 rejects it for this context. */
  private async exchangeRefreshToken(
    context: ApiContext,
    key: string,
    signal: AbortSignal,
  ): Promise<RefreshOutcome> {
    const response = await this.fetchImpl(`${context.baseUrl}/auth/refresh/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: context.refreshToken }),
      credentials: this.options.credentials ?? "omit",
      signal,
    });
    assertNotAborted(signal);
    if (response.status === 401 || response.status === 403) {
      this.rejectedRefreshes.add(key);
      return { kind: "rejected" };
    }
    if (!response.ok) return unavailable();
    const tokens = await readTokenPair(response);
    assertNotAborted(signal);
    return tokens ? await this.adoptTokens(context, tokens) : unavailable();
  }

  /** Store rotated tokens unless the context changed while refreshing. */
  private async adoptTokens(
    context: ApiContext,
    tokens: TokenPair,
  ): Promise<RefreshOutcome> {
    if (!this.sameScope(context, this.getContext())) return unavailable();
    await this.options.setTokens(tokens);
    const afterSet = this.getContext();
    if (
      afterSet.baseUrl !== context.baseUrl ||
      afterSet.organizationId !== context.organizationId ||
      afterSet.refreshToken !== tokens.refresh_token
    ) {
      return unavailable();
    }
    return { kind: "refreshed" };
  }

  private expireIfCurrent(context: ApiContext): void {
    const current = this.getContext();
    if (
      !this.sameScope(context, current) ||
      this.expiredGenerations.has(context.generation)
    )
      return;
    this.expiredGenerations.add(context.generation);
    this.options.onAuthenticationExpired();
  }

  private async send(
    request: RequestSpec,
    context: ApiContext,
    signal: AbortSignal,
  ): Promise<Response> {
    return this.fetchImpl(`${context.baseUrl}${request.path}`, {
      method: request.method,
      headers: {
        "Content-Type": "application/json",
        ...authHeaders(context, context.accessToken),
      },
      ...(request.body === undefined
        ? {}
        : { body: JSON.stringify(request.body) }),
      credentials: request.credentials,
      signal,
    });
  }

  private async toApiResponse<T>(response: Response): Promise<ApiResponse<T>> {
    const { ok, status } = response;
    if (status === 204) return { ok, status, data: undefined as T };
    let data: unknown;
    try {
      data = await response.json();
    } catch {
      // Cut off: the server carried the request out and nobody learned the result.
      if (ok) throw answerLost();
    }
    return { ok, status, data: data as T };
  }
}
