import { createRequire } from "node:module";
import { expect, it } from "vitest";

// Resolve exactly the dependency used by this Expo Router installation.
it("decodes links with the router's CommonJS adapter and the ESM decoder", () => {
  const local = createRequire(import.meta.url);
  const router = createRequire(local.resolve("expo-router"));
  const query = router("query-string") as {
    parse: (text: string) => Record<string, string>;
    parseUrl: (
      text: string,
      options: { parseFragmentIdentifier: boolean },
    ) => {
      fragmentIdentifier: string;
    };
  };
  expect(query.parse("q=a+b%2Bc&name=%C3%A4&empty=&raw=%")).toEqual({
    q: "a b+c",
    name: "ä",
    empty: "",
    raw: "%",
  });
  const result = query.parseUrl("https://example.org/#a+b%2Bc", {
    parseFragmentIdentifier: true,
  });
  expect(result.fragmentIdentifier).toBe("a b+c");
});
