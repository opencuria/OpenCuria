import { packageConfig } from "../../vitest.shared";

export default packageConfig(import.meta.url, {
  include: ["test/**/*.{test,spec}.ts"],
});
