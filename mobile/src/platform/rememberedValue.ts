import { CryptoDigestAlgorithm, digestStringAsync } from "expo-crypto";
import * as SecureStore from "expo-secure-store";
import { nonEmpty } from "@opencuria/chat-core/text";
import { SerialQueue } from "./serialQueue";
import type { SecureStoreAdapter } from "./storage";

/**
 * One short value per scope that outlives the app's process, such as the
 * repository shown last in a workspace. `name` separates the kinds.
 */
export class RememberedValue {
  private readonly queue = new SerialQueue();

  constructor(
    private readonly name: string,
    private readonly store: SecureStoreAdapter = SecureStore,
  ) {}

  load(scope: string): Promise<string | null> {
    return this.queue.run(async () => {
      const saved = await this.store.getItemAsync(await this.key(scope));
      // An empty saved value counts as none.
      return nonEmpty(saved) ?? null;
    });
  }

  save(scope: string, value: string): Promise<void> {
    return this.queue.run(async () => {
      await this.store.setItemAsync(await this.key(scope), value);
    });
  }

  forget(scope: string): Promise<void> {
    return this.queue.run(async () => {
      await this.store.deleteItemAsync(await this.key(scope));
    });
  }

  private async key(scope: string): Promise<string> {
    const digest = await digestStringAsync(CryptoDigestAlgorithm.SHA256, scope);
    return `opencuria.${this.name}.v1.${digest}`;
  }
}
