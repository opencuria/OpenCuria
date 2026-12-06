import { CryptoDigestAlgorithm, digestStringAsync } from "expo-crypto";
import * as SecureStore from "expo-secure-store";
import { SerialQueue } from "./serialQueue";
import type { SecureStoreAdapter } from "./storage";

/** Last repository path per server/organization/workspace; no Git contents. */
export class NativeGitSelectionStorage {
  private readonly queue = new SerialQueue();

  constructor(private readonly store: SecureStoreAdapter = SecureStore) {}

  load(scope: string): Promise<string | null> {
    return this.queue.run(async () => {
      const saved = await this.store.getItemAsync(await this.key(scope));
      // An empty saved path counts as none.
      return saved === "" ? null : saved;
    });
  }

  save(scope: string, path: string): Promise<void> {
    return this.queue.run(async () => {
      await this.store.setItemAsync(await this.key(scope), path);
    });
  }

  private async key(scope: string): Promise<string> {
    const digest = await digestStringAsync(CryptoDigestAlgorithm.SHA256, scope);
    return `opencuria.git-selection.v1.${digest}`;
  }
}
