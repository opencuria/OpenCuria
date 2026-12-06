import { describe, expect, it } from "vitest";
import { RemoteList } from "./remoteList";

function deferred<T>() {
  let resolve: (value: T) => void = () => undefined;
  let reject: (cause: unknown) => void = () => undefined;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

const failure = (cause: unknown) =>
  cause instanceof Error ? cause.message : "Failed";

describe("RemoteList", () => {
  it("loads the items and reports loading to its listeners", async () => {
    const answer = deferred<string[]>();
    const list = new RemoteList("scope", () => answer.promise, failure);
    const seen: boolean[] = [];
    list.subscribe(() => {
      seen.push(list.getSnapshot().loading);
    });

    const refresh = list.refresh();
    expect(list.getSnapshot()).toMatchObject({ loading: true, loaded: false });
    answer.resolve(["a", "b"]);
    await refresh;

    expect(list.getSnapshot()).toEqual({
      items: ["a", "b"],
      loaded: true,
      loading: false,
      error: null,
    });
    expect(seen).toEqual([true, true, false]);
  });

  it("drops an answer that a local change or invalidate superseded", async () => {
    const answer = deferred<string[]>();
    const list = new RemoteList("scope", () => answer.promise, failure);
    const refresh = list.refresh();
    list.supersede((items) => [...items, "local"]);
    answer.resolve(["stale"]);
    await refresh;
    expect(list.getSnapshot()).toMatchObject({
      items: ["local"],
      loading: false,
      loaded: false,
    });

    const failed = deferred<string[]>();
    const next = new RemoteList("scope", () => failed.promise, failure);
    const pending = next.refresh();
    next.invalidate();
    failed.reject(new Error("Offline"));
    await pending;
    // The superseded request owns neither the error nor the spinner.
    expect(next.getSnapshot()).toMatchObject({ error: null, loading: true });
  });

  it("keeps a request in flight across an update and reports failures", async () => {
    const answer = deferred<string[]>();
    const list = new RemoteList("scope", () => answer.promise, failure);
    const refresh = list.refresh();
    list.update((items) => [...items, "kept"]);
    answer.reject(new Error("Server error"));
    await refresh;
    expect(list.getSnapshot()).toEqual({
      items: ["kept"],
      loaded: false,
      loading: false,
      error: "Server error",
    });
  });

  it("stays empty without a way to load", async () => {
    const list = new RemoteList<string>("scope", null, failure);
    await list.refresh();
    expect(list.getSnapshot()).toMatchObject({ items: [], loading: false });
  });
});
