/** The uids of the open entries of an editor list after opening or closing one. */
export function withEntryOpen(expanded: readonly string[], uid: string, open: boolean): string[] {
  return open ? [...expanded, uid] : expanded.filter((entry) => entry !== uid)
}
