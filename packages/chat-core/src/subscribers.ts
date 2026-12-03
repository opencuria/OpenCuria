/** Change listeners of a store that clients observe (React, Vue). */
export class Subscribers {
  private readonly listeners = new Set<() => void>();

  /** Adds a listener; the returned function removes it again. */
  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  /** Calls the current listeners; one added meanwhile waits for the next change. */
  notify(): void {
    for (const listener of [...this.listeners]) listener();
  }

  clear(): void {
    this.listeners.clear();
  }
}
