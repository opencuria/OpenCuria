const { readFileSync } = require("node:fs");
const { join, dirname } = require("node:path");

const PACKAGE = "lucide-react-native";

let files;
/** The module of each icon by its name and aliases (`XIcon` -> `x`). */
function iconFiles() {
  if (files) return files;
  const index = join(
    dirname(require.resolve(PACKAGE)),
    "../esm/lucide-react-native.mjs",
  );
  files = new Map();
  for (const [, names, file] of readFileSync(index, "utf8").matchAll(
    /^export \{(.+)\} from '\.\/icons\/(.+)\.mjs';$/gm,
  ))
    for (const [, name] of names.matchAll(/default as (\w+)/g))
      files.set(name, file);
  return files;
}

/**
 * Imports each Lucide icon from its own module. Metro does not drop unused
 * modules, so `import { X } from "lucide-react-native"` would put all 1,900
 * icons into the app and run them at start.
 */
module.exports = function iconImports({ types: t }) {
  return {
    name: "opencuria-icon-imports",
    visitor: {
      ImportDeclaration(path) {
        const { source, specifiers, importKind } = path.node;
        if (source.value !== PACKAGE || importKind === "type") return;
        path.replaceWithMultiple(
          specifiers
            .filter((specifier) => specifier.importKind !== "type")
            .map((specifier) => {
              const name = specifier.imported?.name;
              const file = iconFiles().get(name);
              if (!file)
                throw path.buildCodeFrameError(
                  `${PACKAGE} has no icon "${name ?? "*"}"; import icons by name and types with "import type".`,
                );
              return t.importDeclaration(
                [t.importDefaultSpecifier(specifier.local)],
                t.stringLiteral(`${PACKAGE}/icons/${file}`),
              );
            }),
        );
      },
    },
  };
};
