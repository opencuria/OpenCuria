import { defineConfig } from "eslint/config";
import { packageConfigs } from "../../eslint.shared";

// The REST client is the only module that calls fetch.
export default defineConfig(
  packageConfigs(import.meta.dirname, "client", ["fetch"]),
);
