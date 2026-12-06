import { describe, expect, it } from "vitest";
import { ExternalStore } from "./externalStore";

class Counter extends ExternalStore<{ count: number; label: string }> {
  constructor() {
    super({ count: 0, label: "start" });
  }

  increment(): void {
    this.set({ count: this.getSnapshot().count + 1 });
  }
}

describe("ExternalStore", () => {
  it("merges changes into a new snapshot and tells subscribed listeners", () => {
    const store = new Counter();
    const before = store.getSnapshot();
    let calls = 0;
    const unsubscribe = store.subscribe(() => {
      calls += 1;
    });
    store.increment();
    expect(store.getSnapshot()).toEqual({ count: 1, label: "start" });
    expect(store.getSnapshot()).not.toBe(before);
    expect(calls).toBe(1);

    unsubscribe();
    store.increment();
    expect(calls).toBe(1);
  });
});
