import { createClient, type OpenCuriaClient } from "@opencuria/client/client";

/** Where the uploads of {@link uploadServer} send their bytes. */
export const UPLOAD_URL = "https://curia.test/api/v1/files/upload/token";

/** What the server signed an upload for. */
interface SignedUpload {
  workspaceId: string | undefined;
  directory: string;
  filename: string;
  size: number;
  conflict: string;
}

/**
 * The client of a server that signs every upload. `signed` holds what was asked
 * for; the bytes go to the mock of expo-file-system (`__setUpload`).
 */
export function uploadServer(): {
  client: OpenCuriaClient;
  signed: SignedUpload[];
} {
  const signed: SignedUpload[] = [];
  const client = createClient({
    apiBaseUrl: "https://curia.test/api/v1",
    wsBaseUrl: "https://curia.test",
    getAccessToken: () => "access",
    getRefreshToken: () => "refresh",
    setTokens: () => undefined,
    getOrganizationId: () => "org",
    onAuthenticationExpired: () => undefined,
    fetch: (input, init) => {
      const url = input as string;
      signed.push({
        workspaceId: /workspaces\/([^/]+)\//.exec(url)?.[1],
        ...(JSON.parse(init?.body as string) as Omit<
          SignedUpload,
          "workspaceId"
        >),
      });
      return Promise.resolve(
        new Response(
          JSON.stringify({
            upload_url: "/files/upload/token",
            expires_at: 4_000_000_000,
            max_bytes: 1_000_000,
          }),
          { headers: { "Content-Type": "application/json" } },
        ),
      );
    },
  });
  return { client, signed };
}
