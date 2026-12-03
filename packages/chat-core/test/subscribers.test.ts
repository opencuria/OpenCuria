import { describe, expect, it, vi } from "vitest";

import { Subscribers } from "../src/subscribers";

describe("Subscribers", () => {
  it("notifies current listeners until they unsubscribe or are cleared", () => {
    const subscribers = new Subscribers();
    const first = vi.fn();
    const late = vi.fn();
    const unsubscribe = subscribers.subscribe(() => {
      first();
      subscribers.subscribe(late);
    });
    subscribers.notify();
    expect(first).toHaveBeenCalledTimes(1);
    expect(late).not.toHaveBeenCalled();
    unsubscribe();
    subscribers.notify();
    expect(first).toHaveBeenCalledTimes(1);
    expect(late).toHaveBeenCalledTimes(1);
    subscribers.clear();
    subscribers.notify();
    expect(late).toHaveBeenCalledTimes(1);
  });
});
