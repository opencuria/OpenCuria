/**
 * Architecture rules for the TypeScript workspaces (webapp, mobile, packages).
 * Run: `npm run lint:deps`. Every rule is an error; fix the code, never the rule.
 *
 * Layers point down only (tests are exempt, they may reach any layer of their
 * own app):
 * - webapp: main/App > router > views > components > composables > stores >
 *   services > lib/types/assets; shadcn-vue `components/ui` is a leaf.
 * - mobile: index.ts > app (expo-router routes, render screens only) > screens >
 *   features > components > ui > state > platform.
 * - packages: client > chat-core; computer-use stands alone. A workspace only
 *   imports the workspace packages its package.json declares, through their
 *   `exports`.
 */
const fs = require("node:fs");
const path = require("node:path");

const TESTS = [
  String.raw`\.(test|fixtures)\.[cm]?[jt]sx?$`,
  "(^|/)test/",
  "/test-mocks/",
  String.raw`/testUtils\.tsx?$`,
  String.raw`/test-vite\.config\.ts$`,
];
/**
 * The published-app inspector: native code injects it into apps as text, so
 * nothing imports it (no-orphans exempts it; a rename or removal fails here).
 */
const APP_INSPECTOR =
  "mobile/modules/opencuria-app-runtime/inspector/app-inspector.js";
if (!fs.existsSync(path.join(__dirname, APP_INSPECTOR)))
  throw new Error(`${APP_INSPECTOR} is gone: drop its no-orphans exemption`);
/** Build and lint tooling that runs in Node, not in a shipped app or package. */
const TOOLING = [
  String.raw`(^|/)[^/]+\.config\.[cm]?[jt]s$`,
  String.raw`^eslint\.shared\.ts$`,
  "^webapp/build/",
  "^mobile/scripts/",
  String.raw`^packages/computer-use/build\.mjs$`,
];
const NOT_SHIPPED = [...TESTS, ...TOOLING];

/** Workspace directory to package manifest, read from the root package.json. */
const WORKSPACES = Object.fromEntries(
  [
    "webapp",
    "mobile",
    "packages/chat-core",
    "packages/client",
    "packages/computer-use",
  ].map((dir) => [
    dir,
    JSON.parse(
      fs.readFileSync(path.join(__dirname, dir, "package.json"), "utf8"),
    ),
  ]),
);

const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** One rule per workspace: it may only reach the workspace packages it declares. */
const declaredWorkspaceRules = Object.entries(WORKSPACES).map(
  ([dir, manifest]) => {
    const declared = new Set(
      ["dependencies", "devDependencies", "peerDependencies"].flatMap((field) =>
        Object.keys(manifest[field] ?? {}),
      ),
    );
    const undeclared = Object.entries(WORKSPACES)
      .filter(
        ([other, otherManifest]) =>
          other !== dir && !declared.has(otherManifest.name),
      )
      .map(([other]) => `^${escape(other)}/`);
    return {
      name: "only-declared-workspace-packages",
      comment: `${dir} imports only the workspace packages its package.json declares.`,
      severity: "error",
      from: { path: `^${escape(dir)}/` },
      to: { path: undeclared.length > 0 ? undeclared : ["^$^"] },
    };
  },
);

/** Forbids every layer from importing a layer above it (`layers` top to bottom). */
function layerRules(name, layers) {
  return layers.slice(1).map((layer, index) => ({
    name,
    comment: `${layer.label} never imports ${layers
      .slice(0, index + 1)
      .map((above) => above.label)
      .join(", ")}.`,
    severity: "error",
    from: { path: layer.path, pathNot: TESTS },
    to: { path: layers.slice(0, index + 1).map((above) => above.path) },
  }));
}

/**
 * Every module below `root` (tests aside) lies in one of `layers`, so a new
 * folder joins a layer instead of escaping every layer rule: nothing outside
 * the layers imports or is imported (no-orphans catches the rest).
 */
function layerMembershipRules(name, root, layers) {
  const outside = {
    path: root,
    pathNot: [...layers.map((layer) => layer.path), ...TESTS],
  };
  const comment = `Every module below ${root} belongs to a layer of ${name}.`;
  return [
    { name, comment, severity: "error", from: outside, to: {} },
    { name, comment, severity: "error", from: {}, to: outside },
  ];
}

const WEBAPP_LAYERS = [
  { label: "main/App", path: String.raw`^webapp/src/(main\.ts|App\.vue)$` },
  { label: "router", path: "^webapp/src/router/" },
  { label: "views", path: "^webapp/src/views/" },
  { label: "components", path: "^webapp/src/components/" },
  { label: "composables", path: "^webapp/src/composables/" },
  { label: "stores", path: "^webapp/src/stores/" },
  { label: "services", path: "^webapp/src/services/" },
  { label: "lib/types/assets", path: "^webapp/src/(lib|types|assets)/" },
];

const MOBILE_LAYERS = [
  { label: "index.ts", path: String.raw`^mobile/index\.ts$` },
  { label: "routes", path: "^mobile/app/" },
  { label: "screens", path: "^mobile/src/screens/" },
  {
    label: "features",
    path: "^mobile/src/(apps|scheduledTasks|settings|tools|widgets|workspaces|workspaceChat)/",
  },
  { label: "components", path: "^mobile/src/components/" },
  { label: "ui", path: "^mobile/src/ui/" },
  { label: "state", path: "^mobile/src/(state|notifications|offline|voice)/" },
  { label: "platform", path: "^mobile/src/platform/" },
];

/** All files below `dir` (repository-relative), recursively. */
function filesBelow(dir) {
  return fs
    .readdirSync(path.join(__dirname, dir), { withFileTypes: true })
    .flatMap((entry) =>
      entry.isDirectory()
        ? filesBelow(`${dir}/${entry.name}`)
        : [`${dir}/${entry.name}`],
    );
}

/**
 * Default files of mobile platform pairs (`X.tsx` next to `X.android.tsx`):
 * Metro bundles them on iOS only, so they are iOS code like `X.ios.tsx`.
 */
const IOS_DEFAULT_FILES = (() => {
  const files = new Set(filesBelow("mobile/src"));
  return [...files]
    .map((file) => /^(.+)\.android\.(tsx?)$/.exec(file))
    .filter(Boolean)
    .flatMap(([, base]) => [`${base}.tsx`, `${base}.ts`])
    .filter((file) => files.has(file))
    .map((file) => `^${escape(file)}$`);
})();

/** UI frameworks and DOM-only libraries: chat-core and client run in the browser and on Hermes. */
const UI_AND_DOM_LIBRARIES = String.raw`^node_modules/(vue|@vue|pinia|vue-router|@vueuse|reka-ui|vue-sonner|react|react-dom|react-native|react-native-[^/]+|@react-native[^/]*|expo|expo-[^/]+|@expo|@lucide|lucide-react-native|dompurify|monaco-editor|@xterm|class-variance-authority|tailwind-merge|clsx)/`;

/** @type {import('dependency-cruiser').IConfiguration} */
module.exports = {
  forbidden: [
    {
      name: "no-circular",
      comment: "No import cycles, type-only imports included.",
      severity: "error",
      from: {},
      to: { circular: true },
    },
    {
      name: "no-orphans",
      comment:
        "Every module is imported or imports something. Exempt: tool configs, " +
        "ambient declarations, the published-app inspector (native code injects " +
        "it as text) and the vitest module mocks (aliased by path in test-vite.config.ts).",
      severity: "error",
      from: {
        orphan: true,
        pathNot: [
          String.raw`(^|/)[^/]+\.config\.[cm]?[jt]s$`,
          String.raw`\.d\.ts$`,
          `^${escape(APP_INSPECTOR)}$`,
          "^mobile/src/platform/test-mocks/",
        ],
      },
      to: {},
    },
    {
      name: "not-to-unresolvable",
      comment: "Every import resolves.",
      severity: "error",
      from: {},
      to: { couldNotResolve: true },
    },
    {
      name: "no-non-package-json",
      comment:
        "Every imported package is declared in the importing workspace's package.json.",
      severity: "error",
      from: {},
      to: { dependencyTypes: ["npm-no-pkg", "npm-unknown"] },
    },
    {
      name: "not-to-dev-dep",
      comment: "Shipped code never needs a devDependency at runtime.",
      severity: "error",
      from: { path: "^(webapp|mobile|packages/[^/]+)/", pathNot: NOT_SHIPPED },
      to: {
        dependencyTypes: ["npm-dev"],
        // Types vanish at build time (`import type`, `/// <reference types>`).
        dependencyTypesNot: ["type-only", "triple-slash-type-reference"],
      },
    },
    {
      name: "no-duplicate-dep-types",
      comment:
        "A package is declared once per workspace (dependencies or devDependencies).",
      severity: "error",
      from: {},
      to: {
        moreThanOneDependencyType: true,
        dependencyTypesNot: ["type-only"],
      },
    },
    {
      name: "not-to-test",
      comment: "Shipped code never imports tests, fixtures or test support.",
      severity: "error",
      from: { pathNot: NOT_SHIPPED },
      to: { path: TESTS },
    },
    {
      name: "no-barrel-re-exports",
      comment:
        "No barrel files and no re-exports (`export … from`): import from the " +
        "defining module. Only the shadcn-vue library folders re-export.",
      severity: "error",
      from: { pathNot: "^webapp/src/components/ui/" },
      to: { dependencyTypes: ["export"] },
    },
    {
      name: "apps-stay-apart",
      comment: "webapp and mobile never import each other.",
      severity: "error",
      from: { path: "^(webapp|mobile)/" },
      to: { path: "^(webapp|mobile)/", pathNot: "^$1/" },
    },
    {
      name: "packages-never-import-apps",
      comment: "Shared packages never import an app.",
      severity: "error",
      from: { path: "^packages/" },
      to: { path: "^(webapp|mobile)/" },
    },
    ...declaredWorkspaceRules,
    {
      name: "workspace-packages-through-exports",
      comment:
        "Another workspace is reached through its package name and `exports`, " +
        "never by a relative path into its files.",
      severity: "error",
      from: { path: "^(webapp|mobile|packages/[^/]+)/" },
      to: {
        path: "^(webapp|mobile|packages/[^/]+)/",
        pathNot: "^$1/",
        dependencyTypes: ["local"],
      },
    },
    {
      name: "shared-packages-framework-free",
      comment:
        "chat-core and client run unchanged in the browser and on Hermes: no UI " +
        "framework, no DOM-only library, no Node built-in.",
      severity: "error",
      from: { path: "^packages/(chat-core|client)/src/" },
      to: { path: UI_AND_DOM_LIBRARIES },
    },
    {
      name: "shared-packages-no-node-builtins",
      comment:
        "chat-core and client also run in browsers and on Hermes: no Node built-ins.",
      severity: "error",
      from: { path: "^packages/(chat-core|client)/src/" },
      to: { dependencyTypes: ["core"] },
    },
    {
      name: "computer-use-is-a-node-program",
      comment:
        "computer-use is a Node program for the workspace desktop: no UI framework.",
      severity: "error",
      from: { path: "^packages/computer-use/src/" },
      to: { path: UI_AND_DOM_LIBRARIES },
    },
    {
      name: "apps-no-node-builtins",
      comment:
        "Browser and React Native code has no Node built-ins (tests and tooling run in Node).",
      severity: "error",
      from: {
        path: "^(webapp/src|mobile/(src|app)|mobile/index\\.ts)",
        pathNot: NOT_SHIPPED,
      },
      to: { dependencyTypes: ["core"] },
    },
    ...layerRules("webapp-layers", WEBAPP_LAYERS),
    ...layerMembershipRules(
      "webapp-layer-members",
      "^webapp/src/",
      WEBAPP_LAYERS,
    ),
    {
      name: "webapp-ui-library-is-a-leaf",
      comment: "shadcn-vue components only use each other and lib/utils.",
      severity: "error",
      from: { path: "^webapp/src/components/ui/" },
      to: {
        path: "^webapp/",
        pathNot: [
          "/node_modules/",
          String.raw`^webapp/src/components/ui/`,
          String.raw`^webapp/src/lib/utils\.ts$`,
        ],
      },
    },
    ...layerRules("mobile-layers", MOBILE_LAYERS),
    ...layerMembershipRules(
      "mobile-layer-members",
      String.raw`^mobile/(src/|app/|index\.ts$)`,
      MOBILE_LAYERS,
    ),
    {
      name: "mobile-ios-code-stays-on-ios",
      comment:
        "`.ios` modules are imported only by iOS code; shared code imports the " +
        "default `./X`, which Metro resolves per platform. An `X.ios.test.tsx` " +
        "is iOS code too: it tests a module that exists only on iOS.",
      severity: "error",
      from: {
        path: "^mobile/",
        pathNot: [
          String.raw`\.ios\.tsx?$`,
          String.raw`\.ios\.test\.tsx?$`,
          ...IOS_DEFAULT_FILES,
        ],
      },
      to: { path: String.raw`^mobile/.+\.ios\.tsx?$` },
    },
    {
      name: "mobile-android-code-stays-on-android",
      comment:
        "`.android` modules are imported only by other `.android` modules; " +
        "shared code imports the default `./X`, which Metro resolves per platform. " +
        "An `X.android.test.tsx` is Android code too: it tests a module that " +
        "exists only on Android.",
      severity: "error",
      from: {
        path: "^mobile/",
        pathNot: [
          String.raw`\.android\.tsx?$`,
          String.raw`\.android\.test\.tsx?$`,
        ],
      },
      to: { path: String.raw`^mobile/.+\.android\.tsx?$` },
    },
    {
      name: "mobile-routes-render-screens",
      comment:
        "expo-router routes (app/) only render screens; screens live in src/screens (AGENTS.md).",
      severity: "error",
      from: { path: "^mobile/app/" },
      to: { path: "^mobile/", pathNot: "^mobile/src/screens/" },
    },
    {
      name: "mobile-no-src-app",
      comment:
        "There is no mobile/src/app: routes live in mobile/app, screens in mobile/src/screens.",
      severity: "error",
      from: {},
      to: { path: "^mobile/src/app/" },
    },
    {
      name: "mobile-no-src-app-modules",
      comment:
        "No module lives in mobile/src/app (modules without imports are orphans).",
      severity: "error",
      from: { path: "^mobile/src/app/" },
      to: {},
    },
  ],
  options: {
    doNotFollow: { path: "(^|/)node_modules/" },
    exclude: {
      path: [
        String.raw`^(webapp|mobile|packages/[^/]+)/(dist|coverage|\.expo)/`,
        "^mobile/(android|ios)/",
        "^mobile/modules/[^/]+/(android|ios|Vendor|cpp|scripts)/",
        "^packages/computer-use/(native|third_party)/",
        // git-ignored Python venvs (setup-dev.sh creates packages/computer-use/.venv,
        // whose pip pyright ships JavaScript).
        String.raw`(^|/)\.venv/`,
      ],
    },
    tsPreCompilationDeps: true,
    // webapp's `@/` alias; other workspaces have no path aliases.
    tsConfig: { fileName: "webapp/tsconfig.app.json" },
    enhancedResolveOptions: {
      exportsFields: ["exports"],
      conditionNames: [
        "import",
        "require",
        "node",
        "react-native",
        "default",
        "types",
      ],
      mainFields: ["module", "main", "types", "typings"],
      // React Native platform files: `./X` resolves to the default `X.tsx` as
      // Metro does on iOS; `X.android.tsx` is cruised as a file of its own.
      extensions: [
        ".ts",
        ".tsx",
        ".d.ts",
        ".vue",
        ".mjs",
        ".cjs",
        ".js",
        ".json",
      ],
    },
    skipAnalysisNotInRules: true,
    reporterOptions: {
      text: { highlightFocused: true },
    },
  },
};
