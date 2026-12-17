"""Importing skill folders from GitHub sources and ZIP archives, in memory.

Archives are built in memory; GitHub downloads go through a fake
``egress.get``, so no test reaches the network.
"""

from __future__ import annotations

import io
import stat
import tarfile
import zipfile
from dataclasses import dataclass, field

import pytest

from apps.plugins.services import egress, skill_folders, skill_imports
from apps.plugins.services.egress import EgressResponse, PublicFetchError
from apps.plugins.services.skill_imports import (
    ARCHIVE_SECONDS,
    MAX_ARCHIVE_BYTES,
    GitSource,
    SkillImportError,
    Tree,
    download_repository,
    folder_skill,
    import_from_git,
    import_from_zip,
    parse_source,
    read_tar,
    read_zip,
    skill_dirs,
    skills_from_tree,
)

COMMIT = "0123456789abcdef0123456789abcdef01234567"
PDF_SKILL = (
    b"---\n"
    b"name: pdf\n"
    b"description: Read PDFs\n"
    b"license: MIT\n"
    b"compatibility: Needs poppler\n"
    b"allowed-tools: Bash Read\n"
    b"metadata:\n"
    b"  author: acme\n"
    b"---\n"
    b"Use pdftotext.\n"
)

# -- Sources ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://github.com/acme/skills", GitSource("acme", "skills")),
        ("http://www.github.com/acme/skills.git/", GitSource("acme", "skills")),
        (
            "https://github.com/acme/skills/tree/main/skills/pdf",
            GitSource("acme", "skills", ref="main", path="skills/pdf"),
        ),
        ("https://github.com/acme/skills/tree/v1", GitSource("acme", "skills", "v1")),
        (
            "https://github.com/acme/skills/blob/main/skills/pdf/SKILL.md",
            GitSource("acme", "skills", ref="main", path="skills/pdf"),
        ),
        (
            "https://github.com/acme/skills/blob/" + COMMIT + "/SKILL.md",
            GitSource("acme", "skills", ref=COMMIT, path=""),
        ),
        ("https://skills.sh/acme/skills/pdf", GitSource("acme", "skills", skill="pdf")),
        ("https://www.skills.sh/acme/skills", GitSource("acme", "skills")),
        ("acme/skills", GitSource("acme", "skills")),
        (
            "  acme/agent.skills/pdf-tools  ",
            GitSource("acme", "agent.skills", skill="pdf-tools"),
        ),
        ("acme/skills/plugins/pdf", GitSource("acme", "skills", path="plugins/pdf")),
        ("acme/skills/a/b/", GitSource("acme", "skills", path="a/b")),
    ],
)
def test_sources_are_read_from_links_and_short_names(text: str, expected: GitSource):
    assert parse_source(text) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "owner/repo"),
        ("acme", "owner/repo"),
        ("acme skills/pdf", "owner/repo"),
        ("ftp://github.com/acme/skills", "owner/repo"),
        ("https://gitlab.com/acme/skills", "GitHub or skills.sh link"),
        ("https://github.com/acme", "GitHub or skills.sh link"),
        ("https://skills.sh/acme", "GitHub or skills.sh link"),
        ("https://github.com/acme/skills/issues/1", "repository or a folder"),
        ("https://github.com/acme/skills/tree", "repository or a folder"),
    ],
)
def test_other_sources_are_refused(text: str, message: str):
    with pytest.raises(SkillImportError, match=message):
        parse_source(text)


# -- Tarballs ---------------------------------------------------------------


@dataclass
class TarEntry:
    name: str
    data: bytes = b""
    mode: int = 0o644
    kind: bytes = tarfile.REGTYPE
    link: str = ""


def tarball(entries: list[TarEntry], commit: str = COMMIT) -> bytes:
    """A gzipped tarball like GitHub's: a pax ``comment`` holds the commit."""
    buffer = io.BytesIO()
    headers = {"comment": commit} if commit else {}
    with tarfile.open(
        fileobj=buffer, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers=headers
    ) as archive:
        for entry in entries:
            info = tarfile.TarInfo(entry.name)
            info.type, info.mode, info.linkname = entry.kind, entry.mode, entry.link
            info.size = len(entry.data) if entry.kind == tarfile.REGTYPE else 0
            archive.addfile(info, io.BytesIO(entry.data))
    return buffer.getvalue()


REPOSITORY = [
    TarEntry("acme-skills-0123/", kind=tarfile.DIRTYPE, mode=0o755),
    TarEntry("acme-skills-0123/README.md", b"# Skills\n"),
    TarEntry("acme-skills-0123/skills/pdf/SKILL.md", PDF_SKILL),
    TarEntry("acme-skills-0123/skills/pdf/scripts/run.sh", b"#!/bin/sh\n", 0o755),
    TarEntry(
        "acme-skills-0123/skills/pdf/escape", kind=tarfile.SYMTYPE, link="/etc/passwd"
    ),
    TarEntry("pax_global_header_like", b"no top folder"),
]


def test_tarballs_keep_regular_files_below_the_top_folder():
    tree = read_tar(tarball(REPOSITORY))

    assert tree == Tree(
        files={
            "README.md": (b"# Skills\n", False),
            "skills/pdf/SKILL.md": (PDF_SKILL, False),
            "skills/pdf/scripts/run.sh": (b"#!/bin/sh\n", True),
        },
        commit=COMMIT,
    )


@pytest.mark.parametrize("within", ["skills/pdf", "/skills/pdf/"])
def test_tarballs_are_read_only_within_a_folder(within: str):
    tree = read_tar(tarball(REPOSITORY), within=within)

    assert set(tree.files) == {"skills/pdf/SKILL.md", "skills/pdf/scripts/run.sh"}


@pytest.mark.parametrize("comment", ["", "main", COMMIT.upper(), COMMIT[:12]])
def test_a_comment_that_is_no_commit_id_is_dropped(comment: str):
    assert read_tar(tarball(REPOSITORY[:2], commit=comment)).commit == ""


def test_unreadable_tarballs_are_refused():
    with pytest.raises(SkillImportError, match="cannot be read"):
        read_tar(b"not a tarball")


def test_tarballs_are_bounded(monkeypatch: pytest.MonkeyPatch):
    data = tarball(REPOSITORY)
    monkeypatch.setattr(skill_imports, "MAX_ARCHIVE_ENTRIES", 2)
    with pytest.raises(SkillImportError, match="too many files"):
        read_tar(data)
    monkeypatch.setattr(skill_imports, "MAX_ARCHIVE_ENTRIES", 100)
    monkeypatch.setattr(skill_imports, "MAX_UNPACKED_BYTES", 20)
    with pytest.raises(SkillImportError, match="too large"):
        read_tar(data)


# -- ZIP archives -----------------------------------------------------------


MS_DOS_ARCHIVE = 0x20


@dataclass
class ZipEntry:
    name: str
    data: bytes = b""
    #: Unix mode in the external attributes; 0 stores only an MS-DOS flag
    #: (archives written on Windows carry no mode).
    mode: int = stat.S_IFREG | 0o644


def archive(entries: list[ZipEntry]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zip_file:
        for entry in entries:
            info = zipfile.ZipInfo(entry.name)
            info.external_attr = entry.mode << 16 or MS_DOS_ARCHIVE
            zip_file.writestr(info, entry.data)
    return buffer.getvalue()


def test_zip_archives_keep_regular_files_and_their_modes():
    data = archive(
        [
            ZipEntry("pdf/", mode=stat.S_IFDIR | 0o755),
            ZipEntry("pdf/SKILL.md", PDF_SKILL),
            ZipEntry("pdf/run.sh", b"echo\n", stat.S_IFREG | 0o755),
            ZipEntry("pdf/guess.sh", b"#!/bin/sh\n", 0),
            ZipEntry("pdf/notes.txt", b"plain", 0),
            ZipEntry("pdf/link", b"/etc/passwd", stat.S_IFLNK | 0o777),
            ZipEntry("__MACOSX/pdf/._SKILL.md", b"resource fork"),
            ZipEntry("/abs/file.md", b"abs"),
        ]
    )

    assert read_zip(data) == Tree(
        files={
            "pdf/SKILL.md": (PDF_SKILL, False),
            "pdf/run.sh": (b"echo\n", True),
            "pdf/guess.sh": (b"#!/bin/sh\n", True),
            "pdf/notes.txt": (b"plain", False),
            "abs/file.md": (b"abs", False),
        }
    )


def test_non_zip_files_are_refused():
    with pytest.raises(SkillImportError, match="not a ZIP archive"):
        read_zip(b"PK\x03\x04 truncated")


def test_zip_archives_are_bounded(monkeypatch: pytest.MonkeyPatch):
    data = archive([ZipEntry("a/SKILL.md", b"x" * 30), ZipEntry("a/b.md", b"y")])
    monkeypatch.setattr(skill_imports, "MAX_ARCHIVE_ENTRIES", 1)
    with pytest.raises(SkillImportError, match="too many files"):
        read_zip(data)
    monkeypatch.setattr(skill_imports, "MAX_ARCHIVE_ENTRIES", 10)
    monkeypatch.setattr(skill_imports, "MAX_UNPACKED_BYTES", 30)
    with pytest.raises(SkillImportError, match="too large"):
        read_zip(data)


# -- Skill folders ----------------------------------------------------------


@pytest.mark.parametrize(
    ("paths", "within", "expected"),
    [
        (
            [
                "a/SKILL.md",
                "a/sub/SKILL.md",
                "ab/SKILL.md",
                "b/readme.md",
                "x/b/SKILL.md",
                "x/b/SKILL.md.bak",
            ],
            "",
            ["a", "ab", "x/b"],
        ),
        (["SKILL.md", "a/SKILL.md"], "", [""]),
        (["a/SKILL.md", "ab/SKILL.md", "x/b/SKILL.md"], "a", ["a"]),
        (["a/SKILL.md", "x/b/SKILL.md", "x/c/SKILL.md"], "/x/", ["x/b", "x/c"]),
        (["a/readme.md"], "", []),
    ],
)
def test_skill_folders_are_found_outermost_first(
    paths: list[str], within: str, expected: list[str]
):
    assert skill_dirs(paths, within) == expected


def tree(commit: str = COMMIT) -> Tree:
    return Tree(
        files={
            "skills/pdf/SKILL.md": (PDF_SKILL, False),
            "skills/pdf/scripts/run.sh": (b"#!/bin/sh\n", True),
            "skills/pdf/bad:name.txt": (b"x", False),
            "skills/pdf/inner/SKILL.md": (b"nested", False),
            "skills/word/SKILL.md": (b"---\nname: docx\n---\nEdit documents.\n", False),
            "skills/my notes/SKILL.md": (b"# Notes\nTake notes.\n", False),
            "README.md": (b"# Repo\n", False),
        },
        commit=commit,
    )


def test_a_folder_becomes_a_skill_with_frontmatter_and_files():
    notices: list[str] = []

    skill = folder_skill(tree(), "skills/pdf", source_url="https://x", notices=notices)

    assert (skill.name, skill.description, skill.body) == (
        "pdf",
        "Read PDFs",
        "Use pdftotext.",
    )
    assert (skill.license, skill.compatibility, skill.allowed_tools) == (
        "MIT",
        "Needs poppler",
        "Bash Read",
    )
    assert skill.metadata == {"author": "acme"}
    assert skill.source_url == "https://x"
    assert [(f.path, f.data, f.executable) for f in skill.files] == [
        ("inner/SKILL.md", b"nested", False),
        ("scripts/run.sh", b"#!/bin/sh\n", True),
    ]
    assert notices == ["pdf: left out 'bad:name.txt' (unsupported file name)"]


def test_a_folder_without_frontmatter_is_named_after_the_folder():
    skill = folder_skill(tree(), "skills/my notes", source_url="", notices=[])

    assert (skill.name, skill.description, skill.body) == (
        "my notes",
        "Notes",
        "# Notes\nTake notes.",
    )


def test_folders_over_the_limits_or_not_utf8_are_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    broken = Tree(files={"x/SKILL.md": (b"\xff\xfe\x00", False)})
    with pytest.raises(SkillImportError, match=r"x/SKILL\.md is not UTF-8 text"):
        folder_skill(broken, "x", source_url="", notices=[])
    monkeypatch.setattr(skill_folders, "MAX_SKILL_FILES", 1)
    with pytest.raises(SkillImportError, match="pdf: A skill holds at most 1 files"):
        folder_skill(tree(), "skills/pdf", source_url="", notices=[])


def test_skills_of_a_tree_link_to_the_imported_commit():
    result = skills_from_tree(tree(), source=GitSource("acme", "skills"))

    assert [skill.name for skill in result.skills] == ["my notes", "pdf", "docx"]
    assert [skill.source_url for skill in result.skills] == [
        f"https://github.com/acme/skills/tree/{COMMIT}/skills/my%20notes",
        f"https://github.com/acme/skills/tree/{COMMIT}/skills/pdf",
        f"https://github.com/acme/skills/tree/{COMMIT}/skills/word",
    ]
    assert result.notices == ["pdf: left out 'bad:name.txt' (unsupported file name)"]


def test_skills_without_a_known_commit_or_source_have_no_link():
    unpinned = skills_from_tree(tree(commit=""), source=GitSource("acme", "skills"))
    unknown = skills_from_tree(tree())

    assert {skill.source_url for skill in unpinned.skills} == {""}
    assert {skill.source_url for skill in unknown.skills} == {""}


def test_a_skill_at_the_repository_root_links_to_the_commit():
    root = Tree(files={"SKILL.md": (b"Just instructions.", False)}, commit=COMMIT)

    result = skills_from_tree(root, source=GitSource("acme", "solo"))

    assert [(s.name, s.body) for s in result.skills] == [
        ("skill", "Just instructions.")
    ]
    assert result.skills[0].source_url == f"https://github.com/acme/solo/tree/{COMMIT}"


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ("PDF", ["pdf"]),
        ("docx", ["docx"]),
        ("word", ["docx"]),
        (" My Notes ", ["my notes"]),
    ],
)
def test_a_wanted_skill_is_picked_by_folder_or_frontmatter_name(
    wanted: str, expected: list[str]
):
    result = skills_from_tree(tree(), wanted=wanted)

    assert [skill.name for skill in result.skills] == expected


def test_trees_without_the_wanted_skill_or_any_skill_are_refused():
    with pytest.raises(SkillImportError, match="No skill named 'zzz' found"):
        skills_from_tree(tree(), wanted="zzz")
    with pytest.raises(SkillImportError, match=r"No SKILL\.md found"):
        skills_from_tree(Tree(files={"README.md": (b"x", False)}))
    with pytest.raises(SkillImportError, match=r"No SKILL\.md found"):
        skills_from_tree(tree(), within="docs")


def test_imports_stop_at_the_skill_limit(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(skill_imports, "MAX_IMPORTED_SKILLS", 2)

    result = skills_from_tree(tree())

    assert len(result.skills) == 2
    assert result.notices[-1] == "Only the first 2 skills were imported"


# -- Downloads --------------------------------------------------------------


@dataclass
class FakeGitHub:
    """Answers ``egress.get`` with one response or error; records requests."""

    answer: EgressResponse | PublicFetchError
    requests: list[tuple[str, int, float]] = field(
        default_factory=list[tuple[str, int, float]]
    )

    def get(self, url: str, *, max_bytes: int, seconds: float) -> EgressResponse:
        self.requests.append((url, max_bytes, seconds))
        if isinstance(self.answer, PublicFetchError):
            raise self.answer
        return self.answer


def github(
    monkeypatch: pytest.MonkeyPatch, answer: EgressResponse | PublicFetchError
) -> FakeGitHub:
    fake = FakeGitHub(answer)
    monkeypatch.setattr(egress, "get", fake.get)
    return fake


def test_repositories_are_downloaded_from_codeload_at_their_ref(
    monkeypatch: pytest.MonkeyPatch,
):
    fake = github(monkeypatch, EgressResponse(200, "x", tarball(REPOSITORY)))

    tree_at_head = download_repository(GitSource("acme", "skills"))
    download_repository(GitSource("acme", "skills", ref="release/1.0", path="skills"))

    assert tree_at_head.commit == COMMIT
    assert "README.md" in tree_at_head.files
    assert fake.requests == [
        (
            "https://codeload.github.com/acme/skills/tar.gz/HEAD",
            MAX_ARCHIVE_BYTES,
            ARCHIVE_SECONDS,
        ),
        (
            "https://codeload.github.com/acme/skills/tar.gz/release%2F1.0",
            MAX_ARCHIVE_BYTES,
            ARCHIVE_SECONDS,
        ),
    ]


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (EgressResponse(404, "x"), "Repository or branch not found"),
        (EgressResponse(500, "x"), "GitHub answered 500"),
        (PublicFetchError("The request failed"), "could not be reached: The request"),
    ],
)
def test_failed_downloads_are_refused(
    monkeypatch: pytest.MonkeyPatch,
    answer: EgressResponse | PublicFetchError,
    message: str,
):
    github(monkeypatch, answer)

    with pytest.raises(SkillImportError, match=message):
        download_repository(GitSource("acme", "skills"))


def test_git_imports_read_the_named_folder(monkeypatch: pytest.MonkeyPatch):
    github(monkeypatch, EgressResponse(200, "x", tarball(REPOSITORY)))

    result = import_from_git("https://github.com/acme/skills/tree/main/skills/pdf")

    assert [skill.name for skill in result.skills] == ["pdf"]
    assert result.skills[0].source_url == (
        f"https://github.com/acme/skills/tree/{COMMIT}/skills/pdf"
    )
    assert [file.path for file in result.skills[0].files] == ["scripts/run.sh"]


def test_git_imports_pick_a_skills_sh_name(monkeypatch: pytest.MonkeyPatch):
    entries = [
        *REPOSITORY,
        TarEntry("acme-skills-0123/skills/docx/SKILL.md", b"---\nname: docx\n---\nB"),
    ]
    github(monkeypatch, EgressResponse(200, "x", tarball(entries)))

    result = import_from_git("acme/skills/docx")

    assert [skill.name for skill in result.skills] == ["docx"]


# -- Uploads ----------------------------------------------------------------


def test_zip_uploads_become_skills():
    data = archive(
        [ZipEntry("pdf/SKILL.md", PDF_SKILL), ZipEntry("pdf/run.sh", b"#!/bin/sh", 0)]
    )

    result = import_from_zip(data)

    assert [(s.name, s.source_url) for s in result.skills] == [("pdf", "")]
    assert [(f.path, f.executable) for f in result.skills[0].files] == [
        ("run.sh", True)
    ]


def test_a_zip_with_skill_md_at_its_root_is_one_skill():
    result = import_from_zip(archive([ZipEntry("SKILL.md", PDF_SKILL)]))

    assert [skill.name for skill in result.skills] == ["pdf"]


def test_zip_uploads_without_skill_md_or_too_large_are_refused(
    monkeypatch: pytest.MonkeyPatch,
):
    with pytest.raises(SkillImportError, match=r"holds no SKILL\.md"):
        import_from_zip(archive([ZipEntry("docs/README.md", b"x")]))
    monkeypatch.setattr(skill_imports, "MAX_ARCHIVE_BYTES", 10)
    with pytest.raises(SkillImportError, match="archive is too large"):
        import_from_zip(archive([ZipEntry("SKILL.md", PDF_SKILL)]))
