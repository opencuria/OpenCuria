from repo_rules.eslint_owners import exemption_problems, exemptions

WEBAPP = """\
export default defineConfigWithVueTs(
  { name: 'app/files-to-lint', files: ['**/*.{vue,ts}'] },
  {
    name: 'app/ui-library',
    files: ['src/components/ui/**'],
    rules: {
      ...restrictedSyntax({ allowReExports: true }),
      'vue/multi-word-component-names': 'off',
    },
  },
  {
    // The single owner of browser storage.
    name: 'app/browser-storage-owner',
    files: ['src/lib/browserStorage.ts'],
    rules: restrictedGlobals(['localStorage', 'sessionStorage']),
  },
  {
    name: 'app/markdown-renderer-owner',
    files: ['src/components/chat/Markdown.vue'],
    rules: { 'vue/no-v-html': 'off' },
  },
)
"""
WEB = "webapp/eslint.config.ts"
CLIENT = 'export default defineConfig(packageConfigs(import.meta.dirname, "client", ["fetch"]));\n'

TREE: dict[str, str | None] = {
    "webapp/src/components/ui/button/index.ts": "export { default as Button } from './Button.vue'\n",
    "webapp/src/components/ui/button/Button.vue": "<template><button /></template>\n",
    "webapp/src/lib/browserStorage.ts": "localStorage.getItem(k); sessionStorage.clear()\n",
    "webapp/src/components/chat/Markdown.vue": '<div v-html="safe" />\n',
    "packages/client/src/api.ts": "await fetch(url)\n",
}


def _problems(tree: dict[str, str | None]) -> list[str]:
    found = exemptions("webapp/eslint.config.ts", WEBAPP) + exemptions(
        "packages/client/eslint.config.ts", CLIENT
    )
    return exemption_problems(found, tree)


def test_owner_blocks_and_package_owners_are_read_from_the_configs():
    found = exemptions("webapp/eslint.config.ts", WEBAPP)

    assert [(e.files, e.allows) for e in found] == [
        (("src/components/ui/**",), "rule vue/multi-word-component-names off"),
        (("src/components/ui/**",), "re-exports"),
        (("src/lib/browserStorage.ts",), "global localStorage"),
        (("src/lib/browserStorage.ts",), "global sessionStorage"),
        (("src/components/chat/Markdown.vue",), "rule vue/no-v-html off"),
    ]
    client = exemptions("packages/client/eslint.config.ts", CLIENT)
    assert [(e.files, e.allows) for e in client] == [(("src/**",), "global fetch")]


def test_owners_that_use_what_they_own_pass():
    assert _problems(TREE) == []


def test_exemptions_of_missing_or_idle_owners_fail():
    tree = {
        **TREE,
        "webapp/src/components/ui/button/index.ts": "import Button from './Button.vue'\n",
        "webapp/src/components/ui/button/Button.vue": None,
        "webapp/src/components/ui/button/ButtonGroup.vue": "<template />\n",
        "webapp/src/lib/browserStorage.ts": "localStorage.getItem(k)\n",
        "packages/client/src/api.ts": "await request(url)\n",
    }
    del tree["webapp/src/components/chat/Markdown.vue"]

    idle, missing = "is used by none of its files", "matches no tracked file"
    ui, storage = "'src/components/ui/**'", "'src/lib/browserStorage.ts'"
    assert _problems(tree) == [
        f"{WEB}: rule vue/multi-word-component-names off for {ui} {idle}",
        f"{WEB}: re-exports for {ui} {idle}",
        f"{WEB}: global sessionStorage for {storage} {idle}",
        f"{WEB}: rule vue/no-v-html off for 'src/components/chat/Markdown.vue' "
        + missing,
        f"packages/client/eslint.config.ts: global fetch for 'src/**' {idle}",
    ]


def test_every_file_an_owner_block_lists_must_use_the_exemption():
    config = (
        "export default [{\n"
        "  files: ['src/components/chat/Markdown.vue', 'src/components/List.vue'],\n"
        "  rules: { 'vue/no-v-html': 'off' },\n"
        "}]\n"
    )
    tree: dict[str, str | None] = {
        "webapp/src/components/chat/Markdown.vue": '<div v-html="safe" />\n',
        "webapp/src/components/List.vue": "<ul />\n",
    }

    assert exemption_problems(exemptions(WEB, config), tree) == [
        (
            f"{WEB}: rule vue/no-v-html off for 'src/components/List.vue' is used "
            "by none of its files"
        )
    ]


def test_a_vue_entry_point_may_pass_its_component_on_unchecked():
    config = (
        "export default [{ files: ['src/main.ts'], rules: "
        "{ '@typescript-eslint/no-unsafe-argument': 'off' } }]\n"
    )
    found = exemptions(WEB, config)
    entry = "import App from './App.vue'\ncreateApp(App)\n"

    assert exemption_problems(found, {"webapp/src/main.ts": entry}) == []
    assert exemption_problems(found, {"webapp/src/main.ts": "createApp({})\n"}) == [
        (
            f"{WEB}: rule @typescript-eslint/no-unsafe-argument off for "
            "'src/main.ts' is used by none of its files"
        )
    ]


def test_a_lifted_rule_without_a_use_check_fails():
    config = "export default [{ files: ['src/a.ts'], rules: { 'no-eval': 'off' } }]\n"

    found = exemptions("eslint.config.ts", config)

    unchecked = "no use check; add one to repo_rules.eslint_owners"
    assert exemption_problems(found, {"src/a.ts": ""}) == [
        f"eslint.config.ts: rule no-eval off for ['src/a.ts']: {unchecked}"
    ]
