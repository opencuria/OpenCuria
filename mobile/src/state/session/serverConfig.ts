export interface ServerConfig {
  serverUrl: string;
  apiBaseUrl: string;
  wsBaseUrl: string;
}

/**
 * Normalize a server origin/path, rejecting secrets and URL modifiers.
 *
 * `https://` is required except for local-network hosts (see
 * {@link isLocalNetworkHost}), which may use plain `http://`. A scheme-less
 * local host defaults to `http://`, everything else to `https://`.
 */
export function normalizeServerUrl(value: string): ServerConfig {
  const input = value.trim();
  if (!input) throw new Error("Enter your OpenCuria server URL.");
  if (/[?#]/.test(input))
    throw new Error("The server URL cannot contain a query or fragment.");
  const parsed = parseServerUrl(input);
  assertSafeServerUrl(parsed);
  const serverUrl = `${parsed.origin}${serverPath(parsed.pathname)}`;
  return { serverUrl, apiBaseUrl: `${serverUrl}/api/v1`, wsBaseUrl: serverUrl };
}

/** The URL; a scheme-less local host gets `http://`, everything else `https://`. */
function parseServerUrl(input: string): URL {
  try {
    if (input.includes("://")) return new URL(input);
    const secure = new URL(`https://${input}`);
    return isLocalNetworkHost(secure.hostname)
      ? new URL(`http://${input}`)
      : secure;
  } catch {
    throw new Error("Enter a valid server URL, such as https://curia.example.");
  }
}

/** HTTPS (plain HTTP only on the local network), no credentials, no query. */
function assertSafeServerUrl(parsed: URL): void {
  const localHttp =
    parsed.protocol === "http:" && isLocalNetworkHost(parsed.hostname);
  if (parsed.protocol !== "https:" && !localHttp)
    throw new Error(
      parsed.protocol === "http:"
        ? "Use https:// — plain http:// is only allowed for local network servers."
        : "Use an https:// server URL.",
    );
  if (!parsed.hostname || parsed.username || parsed.password)
    throw new Error("The server URL must not contain credentials.");
  if (parsed.search || parsed.hash)
    throw new Error("The server URL cannot contain a query or fragment.");
}

/** The server's base path, without trailing slashes and the API suffix. */
function serverPath(pathname: string): string {
  const path = pathname.replace(/\/+$/, "");
  if (path === "/api/v1") return "";
  return path.endsWith("/api/v1") ? path.slice(0, -7) : path;
}

/** Like {@link normalizeServerUrl}, but returns `null` instead of throwing. */
export function tryNormalizeServerUrl(value: string): ServerConfig | null {
  try {
    return normalizeServerUrl(value);
  } catch {
    return null;
  }
}

/** Short, human-readable server label: `https://` is implied and omitted. */
export function describeServerUrl(serverUrl: string): string {
  return serverUrl.replace(/^https:\/\//, "");
}

/**
 * Whether a host is reachable only inside a local network, so plain HTTP is
 * acceptable: loopback, private/link-local IP literals, `localhost`, `.local`
 * (mDNS) and unqualified names such as `http://nas:8000`. This is the same set
 * iOS allows through `NSAllowsLocalNetworking`. Android cannot scope cleartext
 * traffic to IP ranges, so this check is what keeps public hosts on HTTPS.
 * @internal Exported for its tests.
 */
export function isLocalNetworkHost(hostname: string): boolean {
  const host = hostname.toLowerCase();
  if (host.startsWith("[") && host.endsWith("]"))
    return isLocalIpv6(host.slice(1, -1));
  const ipv4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (ipv4) return isPrivateIpv4(Number(ipv4[1]), Number(ipv4[2]));
  return (
    !host.includes(".") ||
    host.endsWith(".local") ||
    host.endsWith(".localhost")
  );
}

/** Loopback, unique local (fc00::/7) and link-local (fe80::/10) IPv6. */
function isLocalIpv6(ipv6: string): boolean {
  return (
    ipv6 === "::1" || /^f[cd][0-9a-f]{2}:/.test(ipv6) || /^fe[89ab]/.test(ipv6)
  );
}

/** 10/8, 127/8, 169.254/16, 172.16/12 and 192.168/16, by the first two octets. */
function isPrivateIpv4(a: number, b: number): boolean {
  return (
    a === 10 ||
    a === 127 ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168)
  );
}
