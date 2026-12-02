import { defineConfig } from "eslint/config";
import { packageConfigs } from "../../eslint.shared";

// Pure chat rules shared by the web and native clients.
export default defineConfig(packageConfigs(import.meta.dirname, "logic"));
