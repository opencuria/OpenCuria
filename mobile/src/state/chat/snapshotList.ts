/** The immutable copy of a list that changes one item at a time. */

import { sameItems } from "../same";
import { freezeTree, frozenEmpty } from "./chatSnapshot";

/**
 * The frozen copies a snapshot has of one list. A changed item is replaced
 * by a new object, never changed in place, so an unchanged one keeps its copy
 * and an unchanged list its array: a streamed token neither copies every
 * session again nor looks like a change to what shows them.
 */
export class SnapshotList<T extends object> {
  private readonly copies = new WeakMap<T, T>();
  private source: readonly T[] = [];
  private list = frozenEmpty<T>();

  constructor(private readonly clone: (item: T) => T) {}

  /** The copies of `source`. */
  of(source: readonly T[]): T[] {
    if (!sameItems(this.source, source)) {
      this.source = source;
      this.list = source.map((item) => this.copy(item));
      Object.freeze(this.list);
    }
    return this.list;
  }

  /** The copy of one item, the same as in the list. */
  copy(item: T): T {
    const known = this.copies.get(item);
    if (known) return known;
    const copy = freezeTree(this.clone(item));
    this.copies.set(item, copy);
    return copy;
  }
}
