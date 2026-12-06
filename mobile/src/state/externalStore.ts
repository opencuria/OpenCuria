/**
 * State outside React that components read with `useSyncExternalStore`:
 * `set` merges a change and tells every listener.
 */
export class ExternalStore<S extends object> {
  private readonly listeners = new Set<() => void>();

  constructor(private state: S) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): S => this.state;

  protected set(change: Partial<S>): void {
    this.state = { ...this.state, ...change };
    for (const listener of [...this.listeners]) listener();
  }
}
