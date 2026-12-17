"""Tests for parsing and rendering SKILL.md documents."""

from __future__ import annotations

import pytest

from apps.plugins.services.skill_documents import (
    MAX_DESCRIPTION_LEN,
    MAX_SKILL_NAME_LEN,
    SkillDocument,
    default_description,
    parse_skill_markdown,
    render_skill_markdown,
    skill_identifier,
)


def test_frontmatter_name_and_description_are_read() -> None:
    """Quoted scalars are unquoted; known fields are kept, other keys dropped."""
    text = (
        "---\n"
        "name: 'release-notes'\n"
        'description: "Write release notes"\n'
        "license: MIT\n"
        "version: 2\n"
        "---\n\n"
        "# Release notes\nSteps.\n"
    )

    assert parse_skill_markdown(text) == SkillDocument(
        name="release-notes",
        description="Write release notes",
        body="# Release notes\nSteps.",
        license="MIT",
    )


@pytest.mark.parametrize(
    ("indicator", "expected"),
    [("|", "First line\nSecond line"), (">-", "First line Second line")],
)
def test_block_scalar_descriptions_keep_or_fold_lines(
    indicator: str, expected: str
) -> None:
    """Literal blocks keep line breaks; folded blocks join them."""
    text = (
        "---\r\n"
        f"description: {indicator}\r\n"
        "  First line\r\n"
        "\r\n"
        "  Second line\r\n"
        "name: x\r\n"
        "---\r\n"
        "Body"
    )

    document = parse_skill_markdown(text)

    assert document.description == expected
    assert (document.name, document.body) == ("x", "Body")


@pytest.mark.parametrize("text", ["# Just a body\n", "--- not frontmatter\n", ""])
def test_text_without_frontmatter_is_the_body(text: str) -> None:
    """No frontmatter means no name and no description."""
    assert parse_skill_markdown(text) == SkillDocument("", "", text.strip())


def test_default_descriptions_use_the_first_prose_line() -> None:
    """Headings lose their hashes; rules and fences are skipped; length is capped."""
    assert default_description("\n---\n```python\n## Deploy the app\nmore") == (
        "Deploy the app"
    )
    assert default_description("x" * 2000) == "x" * MAX_DESCRIPTION_LEN
    assert default_description("") == ""


@pytest.mark.parametrize(
    ("slug", "expected"),
    [
        ("Release Notes!", "release-notes"),
        ("--a__b--", "a-b"),
        ("", "skill"),
        ("!!!", "skill"),
        ("a" * 70, "a" * MAX_SKILL_NAME_LEN),
        ("a" * 63 + "-b", "a" * 63),
    ],
)
def test_skill_identifiers_follow_the_agent_skills_rules(
    slug: str, expected: str
) -> None:
    """Lowercase letters, digits and single hyphens, at most 64 characters."""
    assert skill_identifier(slug) == expected


def test_rendered_skills_round_trip_and_escape_the_description() -> None:
    """Quotes and backslashes survive; a missing description is derived."""
    rendered = render_skill_markdown(
        identifier="My Skill",
        description='Say "hi"\\now\nplease',
        body="\n# Greeting\nWave.\n",
    )

    assert rendered.startswith("---\nname: my-skill\n")
    parsed = parse_skill_markdown(rendered)
    assert parsed.name == "my-skill"
    assert parsed.body == "# Greeting\nWave."
    assert '\\"hi\\"' in rendered
    derived = render_skill_markdown(identifier="x", description="", body="# Wave\n")
    assert parse_skill_markdown(derived).description == "Wave"
