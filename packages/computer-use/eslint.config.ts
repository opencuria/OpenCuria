import { defineConfig } from "eslint/config";
import { packageConfigs } from "../../eslint.shared";

export default defineConfig(packageConfigs(import.meta.dirname, "node"));
