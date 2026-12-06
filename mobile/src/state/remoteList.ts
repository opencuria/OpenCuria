/** A list the server owns, as a screen shows it. */
export interface RemoteListState<T> {
  items: T[];
  /** Fetched once for this scope. */
  loaded: boolean;
  loading: boolean;
  error: string | null;
}

/**
 * A server list of one scope (account, organization), read by React as an
 * external store (`useSyncExternalStore`). Answers to requests made before
 * `invalidate` or a local change are dropped. Without `load` (offline or
 * signed out) it stays empty.
 */
export class RemoteList<T> {
  private state: RemoteListState<T> = {
    items: [],
    loaded: false,
    loading: false,
    error: null,
  };
  private generation = 0;
  private readonly listeners = new Set<() => void>();

  constructor(
    readonly scope: string,
    private readonly load: (() => Promise<T[]>) | null,
    /** The message for a failed load. */
    private readonly failure: (cause: unknown) => string,
  ) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): RemoteListState<T> => this.state;

  async refresh(): Promise<void> {
    if (!this.load) return;
    const request = ++this.generation;
    this.set({ loading: true });
    try {
      const items = await this.load();
      if (request !== this.generation) return;
      this.set({ items, loaded: true, error: null });
    } catch (cause) {
      if (request === this.generation) this.set({ error: this.failure(cause) });
    } finally {
      if (request === this.generation) this.set({ loading: false });
    }
  }

  /** Answers to the requests made so far no longer count. */
  invalidate(): void {
    this.generation += 1;
  }

  /** Changes the items as they are; a request in flight still applies. */
  update(change: (items: T[]) => T[]): void {
    this.set({ items: change(this.state.items) });
  }

  /** A local change that supersedes the requests in flight. */
  supersede(change: (items: T[]) => T[]): void {
    this.invalidate();
    this.set({ items: change(this.state.items), loading: false });
  }

  private set(change: Partial<RemoteListState<T>>): void {
    this.state = { ...this.state, ...change };
    for (const listener of [...this.listeners]) listener();
  }
}
