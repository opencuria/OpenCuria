import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { getDefaultConfig } from "expo/metro-config";
import { describe, expect, it } from "vitest";
import { dig, pluginModule, records } from "./xcodeProject.fixtures";

const projectRoot = fileURLToPath(new URL("..", import.meta.url));
const iconImports = pluginModule("./babelIconImports.js");

type Transform = (file: {
  filename: string;
  src: string;
  options: Record<string, unknown>;
}) => unknown;

function isTransform(value: unknown): value is Transform {
  return typeof value === "function";
}

/** The transform Metro runs for each file of the app, with babel.config.cjs. */
function metroTransform(): Transform {
  const config: unknown = getDefaultConfig(projectRoot);
  const path = dig(config, "transformer", "babelTransformerPath");
  const transform: unknown = dig(
    createRequire(import.meta.url)(String(path)),
    "transform",
  );
  if (!isTransform(transform)) throw new Error("Metro has no transform");
  return transform;
}

/** `local name: module` of every import that is left in the app's code. */
function appImports(src: string): string[] {
  const result = metroTransform()({
    filename: `${projectRoot}/src/Icons.tsx`,
    src,
    options: {
      projectRoot,
      platform: "ios",
      dev: false,
      enableBabelRCLookup: true,
      experimentalImportSupport: true,
    },
  });
  return records(dig(result, "ast", "program", "body"))
    .filter((node) => node["type"] === "ImportDeclaration")
    .map((node) =>
      [
        records(node["specifiers"])
          .map((specifier) => dig(specifier, "local", "name"))
          .join(", "),
        dig(node, "source", "value"),
      ].join(": "),
    );
}

type BabelConfig = (api: { env: (name: string) => boolean }) => unknown;

function isBabelConfig(value: unknown): value is BabelConfig {
  return typeof value === "function";
}

/** The plugins babel.config.cjs adds to a build or a test run. */
function configuredPlugins(run: { test: boolean }): unknown {
  const config = pluginModule("../babel.config.cjs");
  if (!isBabelConfig(config)) throw new Error("No Babel config");
  return dig(config({ env: () => run.test }), "plugins");
}

describe("icon imports of the app", () => {
  it("changes builds only: tests mock the icon package as a whole", () => {
    expect(configuredPlugins({ test: false })).toEqual([iconImports]);
    expect(configuredPlugins({ test: true })).toEqual([]);
  });

  it("loads each icon from its own module, also under an alias", () => {
    expect(
      appImports(`
        import { FileCode2, X as Close, type LucideIcon } from "lucide-react-native";
        import type { LucideProps } from "lucide-react-native";
        import { View } from "react-native";
        export const icons: LucideIcon[] = [FileCode2, Close];
        export const size = (props: LucideProps) => [props.size, View];
      `),
    ).toEqual([
      "FileCode2: lucide-react-native/icons/file-code-corner",
      "Close: lucide-react-native/icons/x",
      "View: react-native",
    ]);
  });

  it.each([
    ['import { Nope } from "lucide-react-native"; export const a = Nope;'],
    ['import * as Nope from "lucide-react-native"; export const a = Nope;'],
  ])("rejects what would load every icon: %s", (src) => {
    expect(() => appImports(src)).toThrow("lucide-react-native has no icon");
  });
});
