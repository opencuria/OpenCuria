import { isRecord } from "@opencuria/chat-core/records";
import type { TokenPair } from "./types/account";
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
  tokens: TokenPair;
}

interface RefreshRejected {
  kind: "rejected";
  status: number;
}

interface RefreshUnavailable {
  kind: "unavailable";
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

function errorPayload(data: unknown): { detail: string; code: string } {
  const payload = isRecord(data) ? data : {};
  const { detail, message, code } = payload;
  return {
    detail:
      typeof detail === "string"
        ? detail
        : typeof message === "string"
          ? message
          : (validationDetail(detail) ?? "Unknown error"),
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

const UNAVAILABLE: RefreshUnavailable = { kind: "unavailable" };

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
        const error = errorPayload(result.data);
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

  private call(
    method: HttpMethod,
    path: string,
    options: UntypedCallOptions = {},
  ): Promise<unknown> {
    return this.request(
      this.spec(method, apiUrl(path, options), options),
      options.signal,
      options.timeoutMs,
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

  /** The response a 401 stands for after one refresh (or reuse) of the token. */
  private async afterUnauthorized(
    request: RequestSpec,
    attempt: UnauthorizedAttempt,
  ): Promise<Response> {
    const { context: initial, signal } = attempt;
    const current = this.getContext();
    if (!this.sameGenerationScope(initial, current)) return attempt.response;
    // Another concurrent request may already have refreshed the token. Retry this
    // original request once rather than starting a second refresh flight.
    if (initial.accessToken !== current.accessToken)
      return this.send(request, current, signal);
    const outcome = await this.refresh(initial);
    assertNotAborted(signal);
    if (outcome.kind === "refreshed")
      return this.retryRefreshed(request, attempt, outcome.tokens);
    if (outcome.kind === "rejected" && !attempt.preserveHttpErrors)
      this.expireIfCurrent(initial);
    return attempt.response;
  }

  /**
   * Retry with the rotated token. A protected endpoint's second 401 is an
   * error, but is not authority to clear a freshly rotated session. Only
   * refresh 401/403 expires auth.
   */
  private retryRefreshed(
    request: RequestSpec,
    attempt: UnauthorizedAttempt,
    tokens: TokenPair,
  ): Promise<Response> {
    const afterRefresh = this.getContext();
    if (!this.sameGenerationScope(attempt.context, afterRefresh))
      return Promise.resolve(attempt.response);
    return this.send(
      request,
      afterRefresh,
      attempt.signal,
      tokens.access_token,
    );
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
    if (!context.refreshToken) return UNAVAILABLE;
    const key = refreshKey(context);
    const existing = this.refreshFlights.get(key);
    if (existing) return existing;
    if (this.rejectedRefreshes.has(key))
      return { kind: "rejected", status: 401 };

    // Refresh is shared by REST and realtime. Give it its own deadline so a
    // stalled refresh cannot pin the single-flight entry for every future load.
    const flight = this.withRequestTimeout((signal) =>
      this.exchangeRefreshToken(context, key, signal),
    ).catch((): RefreshUnavailable => UNAVAILABLE);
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
    try {
      if (!this.sameScope(context, this.getContext())) return UNAVAILABLE;
      const response = await this.fetchImpl(
        `${context.baseUrl}/auth/refresh/`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: context.refreshToken }),
          credentials: this.options.credentials ?? "omit",
          signal,
        },
      );
      assertNotAborted(signal);
      if (response.status === 401 || response.status === 403) {
        this.rejectedRefreshes.add(key);
        return { kind: "rejected", status: response.status };
      }
      if (!response.ok) return UNAVAILABLE;
      const tokens = await readTokenPair(response);
      assertNotAborted(signal);
      return tokens ? await this.adoptTokens(context, tokens) : UNAVAILABLE;
    } catch {
      return UNAVAILABLE;
    }
  }

  /** Store rotated tokens unless the context changed while refreshing. */
  private async adoptTokens(
    context: ApiContext,
    tokens: TokenPair,
  ): Promise<RefreshOutcome> {
    if (!this.sameScope(context, this.getContext())) return UNAVAILABLE;
    await this.options.setTokens(tokens);
    const afterSet = this.getContext();
    if (
      afterSet.baseUrl !== context.baseUrl ||
      afterSet.organizationId !== context.organizationId ||
      afterSet.refreshToken !== tokens.refresh_token
    ) {
      return UNAVAILABLE;
    }
    return { kind: "refreshed", tokens };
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
    signal: AbortSignal | undefined,
    accessToken = context.accessToken,
  ): Promise<Response> {
    return this.fetchImpl(`${context.baseUrl}${request.path}`, {
      method: request.method,
      headers: {
        "Content-Type": "application/json",
        ...authHeaders(context, accessToken),
      },
      ...(request.body === undefined
        ? {}
        : { body: JSON.stringify(request.body) }),
      credentials: request.credentials,
      ...(signal ? { signal } : {}),
    });
  }

  private async toApiResponse<T>(response: Response): Promise<ApiResponse<T>> {
    if (response.status === 204) {
      return { ok: response.ok, status: response.status, data: undefined as T };
    }
    let data: unknown;
    try {
      data = await response.json();
    } catch {
      data = undefined;
    }
    return { ok: response.ok, status: response.status, data: data as T };
  }
}
