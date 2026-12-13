import { describe, expect, it } from "vitest";
import { SerialQueue } from "./serialQueue";

describe("SerialQueue", () => {
  it("starts a task only after the one before it settled", async () => {
    const queue = new SerialQueue();
    const order: string[] = [];
    let releaseFirst = (): void => undefined;
    const first = queue.run(
      () =>
        new Promise<string>((resolve) => {
          order.push("first started");
          releaseFirst = () => {
            order.push("first done");
            resolve("one");
          };
        }),
    );
    const second = queue.run(() => {
      order.push("second started");
      return Promise.resolve("two");
    });
    await Promise.resolve();
    expect(order).toEqual(["first started"]);
    releaseFirst();
    await expect(first).resolves.toBe("one");
    await expect(second).resolves.toBe("two");
    expect(order).toEqual(["first started", "first done", "second started"]);
  });

  it("runs the next task after a failure and rejects only the failed one", async () => {
    const queue = new SerialQueue();
    const failed = queue.run(() => Promise.reject(new Error("broken")));
    const next = queue.run(() => Promise.resolve(2));
    await expect(failed).rejects.toThrow("broken");
    await expect(next).resolves.toBe(2);
  });
});
