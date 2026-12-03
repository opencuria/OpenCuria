/** The repositories a new workspace clones. */

/** `repos` with `input` added; null when the input is empty or already listed. */
export function withRepository(repos: string[], input: string): string[] | null {
  const trimmed = input.trim()
  return trimmed && !repos.includes(trimmed) ? [...repos, trimmed] : null
}
