/** Files an app serves next to itself, outside the REST API. */

/**
 * The parsed JSON of a static file such as the webapp's runtime `config.json`,
 * or null when the server answers with an error status. Rejects on network
 * and parse errors.
 */
export async function readStaticJson(url: string): Promise<unknown> {
  const response = await globalThis.fetch(url);
  if (!response.ok) return null;
  return (await response.json()) as unknown;
}
