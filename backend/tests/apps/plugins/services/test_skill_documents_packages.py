"""SKILL.md frontmatter beyond name and description, and skill folders as packages.

``license``, ``compatibility``, ``allowed-tools`` and a one-level ``metadata``
mapping are read (bounded); a :class:`SkillPackage` names, hashes and sizes a
whole folder so engines rewrite it only when something in it changed.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from apps.plugins.services.skill_documents import (
    MAX_ALLOWED_TOOLS_LEN,
    MAX_COMPATIBILITY_LEN,
    MAX_LICENSE_LEN,
    MAX_METADATA_ENTRIES,
    MAX_METADATA_KEY_LEN,
    MAX_METADATA_VALUE_LEN,
    SkillFileRef,
    SkillPackage,
    as_skill_package,
    parse_skill_markdown,
)

# -- Frontmatter fields -----------------------------------------------------


def test_license_compatibility_allowed_tools_and_metadata_are_read():
    text = (
        "---\n"
        "name: pdf\n"
        "description: Read PDFs\n"
        "License: Apache-2.0\n"
        "compatibility: 'Needs poppler-utils'\n"
        "Allowed-Tools: Bash(pdftotext:*) Read\n"
        "metadata:\n"
        "  author: acme\n"
        '  version: "1.2"\n'
        "\n"
        "  - not a mapping entry\n"
        "  release.channel: 'stable'\n"
        "other: dropped\n"
        "---\n"
        "Body"
    )

    document = parse_skill_markdown(text)

    assert (document.name, document.description, document.body) == (
        "pdf",
        "Read PDFs",
        "Body",
    )
    assert document.license == "Apache-2.0"
    assert document.compatibility == "Needs poppler-utils"
    assert document.allowed_tools == "Bash(pdftotext:*) Read"
    assert document.metadata == {
        "author": "acme",
        "version": "1.2",
        "release.channel": "stable",
    }


def test_block_scalars_work_for_the_new_fields():
    text = "---\ncompatibility: >\n  Needs\n  LibreOffice\nname: x\n---\nBody"

    document = parse_skill_markdown(text)

    assert (document.compatibility, document.name) == ("Needs LibreOffice", "x")


def test_missing_fields_are_empty():
    document = parse_skill_markdown("---\nname: x\n---\nBody")

    assert (document.license, document.compatibility, document.allowed_tools) == (
        "",
        "",
        "",
    )
    assert document.metadata == {}


def test_metadata_written_on_one_line_is_not_a_mapping():
    document = parse_skill_markdown("---\nmetadata: author=acme\nname: x\n---\nB")

    assert (document.metadata, document.name) == ({}, "x")


def test_text_fields_are_capped():
    text = (
        "---\n"
        f"license: {'l' * (MAX_LICENSE_LEN + 5)}\n"
        f"compatibility: {'c' * (MAX_COMPATIBILITY_LEN + 5)}\n"
        f"allowed-tools: {'t' * (MAX_ALLOWED_TOOLS_LEN + 5)}\n"
        "---\n"
        "Body"
    )

    document = parse_skill_markdown(text)

    assert document.license == "l" * MAX_LICENSE_LEN
    assert document.compatibility == "c" * MAX_COMPATIBILITY_LEN
    assert document.allowed_tools == "t" * MAX_ALLOWED_TOOLS_LEN


def test_metadata_is_capped_in_entries_key_and_value_length():
    entries = "".join(f"  key{index}: {index}\n" for index in range(40))
    long_key = "k" * (MAX_METADATA_KEY_LEN + 6)
    long_value = "v" * (MAX_METADATA_VALUE_LEN + 6)
    text = (
        f"---\nmetadata:\n  {long_key}: {long_value}\n{entries}name: after\n---\nBody"
    )

    document = parse_skill_markdown(text)

    assert len(document.metadata) == MAX_METADATA_ENTRIES
    assert document.metadata["k" * MAX_METADATA_KEY_LEN] == "v" * MAX_METADATA_VALUE_LEN
    assert f"key{MAX_METADATA_ENTRIES - 2}" in document.metadata
    assert f"key{MAX_METADATA_ENTRIES - 1}" not in document.metadata
    assert document.name == "after"


# -- Packages ---------------------------------------------------------------

MARKDOWN = "---\nname: deploy\ndescription: Ships it\n---\n\nRun the script.\n"
FILES = (
    SkillFileRef("scripts/run.sh", "a" * 64, 12, executable=True),
    SkillFileRef("references/api.md", "b" * 64, 30),
)


def package() -> SkillPackage:
    return SkillPackage(markdown=MARKDOWN, files=FILES)


def test_a_package_is_named_by_its_frontmatter():
    assert package().name == "deploy"
    assert SkillPackage(markdown="Just a body").name == ""


def test_the_digest_is_stable_for_the_same_folder():
    digest = package().digest

    assert digest == SkillPackage(markdown=MARKDOWN, files=tuple(FILES)).digest
    assert len(digest) == 64
    assert digest != SkillPackage(markdown=MARKDOWN).digest


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("path", "scripts/deploy.sh"),
        ("sha256", "c" * 64),
        ("size", 13),
        ("executable", False),
    ],
)
def test_the_digest_changes_with_any_file_detail(field: str, value: object):
    changed = replace(FILES[0], **{field: value})

    assert SkillPackage(MARKDOWN, (changed, FILES[1])).digest != package().digest


def test_the_digest_changes_with_the_markdown():
    assert SkillPackage(MARKDOWN + "More.\n", FILES).digest != package().digest


def test_the_size_counts_markdown_bytes_and_every_file():
    assert package().size == len(MARKDOWN.encode()) + 12 + 30
    assert SkillPackage(markdown="é").size == 2


def test_bare_skill_md_text_becomes_a_package_without_files():
    existing = package()

    assert as_skill_package(MARKDOWN) == SkillPackage(markdown=MARKDOWN, files=())
    assert as_skill_package(existing) is existing


def test_file_refs_default_to_not_executable():
    ref = SkillFileRef("a.md", "d" * 64, 1)

    assert ref.executable is False
    assert ref == SkillFileRef("a.md", "d" * 64, 1, executable=False)
