"""Skill folders the catalog vendors from Git repositories, and their setups.

Skills have no registry; they live as folders in Git repositories. The
allowlist names each source by repository, pinned commit and folders
(:class:`GitSkills`). ``manage.py sync_mcp_catalog`` copies the folders into
``bundled/skills/`` and records every file's hash in the lock, so each change
shows up as a reviewable diff and installs need no network.

A catalog plugin may combine sources: an MCP server from the MCP Registry
plus the vendor's skills (Sentry), or skills only (Documents). Skills that
need software come with a setup script (:class:`CatalogSetup`).
"""

from __future__ import annotations

import fnmatch
import uuid
from dataclasses import dataclass

from apps.plugins.bundled import SKILLS_DIR
from apps.plugins.repositories.catalog import FileSeed, SkillSeed
from apps.plugins.services.catalog_lock import (
    CatalogLockError,
    LockedFolder,
    LockedSkillSource,
    source_key,
)
from apps.plugins.services.skill_documents import (
    SKILL_FILE,
    default_description,
    parse_skill_markdown,
    skill_identifier,
)

#: Namespace of the ids of skills-only catalog plugins.
SKILL_PLUGIN_NAMESPACE = uuid.UUID("5b0f8a0e-4d2c-4c6a-9f1e-2a7c3b9d6e41")


@dataclass(frozen=True)
class GitSkills:
    """Skill folders of a GitHub repository at a pinned commit.

    ``paths`` are folders holding a SKILL.md, or ``dir/*`` for every such
    folder below ``dir``. ``license`` is the SPDX id the sync must find in
    the folder's or the repository's license file. ``exclude`` drops files
    agents do not need (glob patterns relative to the skill folder).
    """

    repository: str
    commit: str
    paths: tuple[str, ...]
    license: str
    exclude: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        """The lock key of this source."""
        return source_key(self.repository, self.commit)

    @property
    def vendor_dir(self) -> str:
        """Where its folders lie below ``bundled/skills``."""
        return self.repository.replace("/", "-")

    def excluded(self, path: str) -> bool:
        """Whether a file (relative to its skill folder) is left out."""
        return any(fnmatch.fnmatch(path, pattern) for pattern in self.exclude)

    def wants(self, folder: str) -> bool:
        """Whether a skill folder of the repository belongs to this source."""
        for pattern in self.paths:
            if pattern.endswith("/*"):
                parent = pattern[:-2]
                if (
                    folder.startswith(parent + "/")
                    and "/" not in folder[len(parent) + 1 :]
                ):
                    return True
            elif folder == pattern.strip("/"):
                return True
        return False


@dataclass(frozen=True)
class CatalogSetup:
    """A catalog plugin's setup scripts (idempotent, exit 0 means ready)."""

    linux: str = ""
    windows: str = ""
    timeout_seconds: int = 900


@dataclass(frozen=True)
class SkillsPlugin:
    """A catalog plugin made of vendored skills only (no MCP server)."""

    slug: str
    title: str
    description: str
    category: str
    skills: tuple[GitSkills, ...]
    setup: CatalogSetup | None = None
    #: Bundled icon file (in ``bundled/icons``).
    icon: str = ""
    website_url: str = ""
    repository_url: str = ""

    @property
    def id(self) -> uuid.UUID:
        """The plugin id, derived from its slug."""
        return uuid.uuid5(SKILL_PLUGIN_NAMESPACE, self.slug)


def _folder_seed(
    source: GitSkills, path: str, folder: LockedFolder, position: int
) -> SkillSeed:
    markdown = folder.read(SKILL_FILE, SKILLS_DIR).decode("utf-8-sig")
    document = parse_skill_markdown(markdown)
    name = document.name or path.rsplit("/", 1)[-1]
    files = tuple(
        FileSeed(
            path=name_, data=folder.read(name_, SKILLS_DIR), executable=item.executable
        )
        for name_, item in sorted(folder.files.items())
        if name_ != SKILL_FILE
    )
    return SkillSeed(
        slug=skill_identifier(name),
        name=name,
        description=document.description or default_description(document.body),
        body=document.body,
        position=position,
        license=source.license,
        compatibility=document.compatibility,
        metadata=dict(document.metadata),
        allowed_tools=document.allowed_tools,
        source_url=f"https://github.com/{source.repository}/tree/{source.commit}/{path}",
        files=files,
    )


def vendored_skills(
    sources: tuple[GitSkills, ...],
    locked: dict[str, LockedSkillSource],
    *,
    first_position: int = 0,
) -> tuple[SkillSeed, ...]:
    """Return the skills of *sources* from the lock and the vendored files.

    Raises:
        CatalogLockError: When a source is not locked at its commit or a
            vendored file is missing or was changed.
    """
    seeds: list[SkillSeed] = []
    for source in sources:
        lock = locked.get(source.key)
        if lock is None or lock.license != source.license:
            raise CatalogLockError(
                f"{source.repository}@{source.commit[:12]} is not in the lock; "
                "run sync_mcp_catalog"
            )
        for path, folder in sorted(lock.folders.items()):
            if source.wants(path):
                seeds.append(
                    _folder_seed(source, path, folder, first_position + len(seeds))
                )
    return tuple(seeds)


ANTHROPIC_SKILLS = "anthropics/skills"
ANTHROPIC_SKILLS_COMMIT = "c82f95bc9d46711013adb11f692bcd915f559ce0"
SENTRY_SKILLS = GitSkills(
    "getsentry/plugin-claude",
    "d2388177a1d6b2726d55befcb829908bda149ed8",
    paths=("skills/*",),
    license="MIT",
)

DOCUMENTS_SETUP_LINUX = r"""#!/usr/bin/env bash
# What Anthropic's document skills (docx, xlsx, pptx, pdf) expect to find.
# Idempotent: installs only what is missing.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo -n"; fi

packages=()
command -v soffice >/dev/null 2>&1 || packages+=(libreoffice-writer libreoffice-calc libreoffice-impress)
command -v pdftoppm >/dev/null 2>&1 || packages+=(poppler-utils)
command -v qpdf >/dev/null 2>&1 || packages+=(qpdf)
command -v pandoc >/dev/null 2>&1 || packages+=(pandoc)
command -v tesseract >/dev/null 2>&1 || packages+=(tesseract-ocr)
python3 -m pip --version >/dev/null 2>&1 || packages+=(python3-pip)
command -v npm >/dev/null 2>&1 || packages+=(nodejs npm)
if [ "${#packages[@]}" -gt 0 ]; then
  echo "Installing system packages: ${packages[*]}"
  $SUDO apt-get update -qq
  $SUDO apt-get install -y -qq --no-install-recommends "${packages[@]}"
fi

installed=$(python3 -m pip list --format=freeze 2>/dev/null | cut -d= -f1 | tr 'A-Z_' 'a-z-')
missing=""
for dist in pypdf pdfplumber pypdfium2 pdf2image pytesseract reportlab openpyxl \
  pandas lxml defusedxml pillow python-pptx python-docx markitdown; do
  echo "$installed" | grep -qx "$dist" || missing="$missing $dist"
done
# markitdown converts Office files only with its extras.
missing=${missing/markitdown/markitdown[pptx,docx,xlsx,pdf]}
if [ -n "$missing" ]; then
  echo "Installing Python packages:$missing"
  # shellcheck disable=SC2086
  $SUDO python3 -m pip install --quiet --break-system-packages $missing
fi

root=$(npm root -g)
need=()
for module in docx pptxgenjs react react-dom react-icons sharp; do
  [ -d "$root/$module" ] || need+=("$module")
done
if [ "${#need[@]}" -gt 0 ]; then
  echo "Installing npm packages: ${need[*]}"
  $SUDO npm install -g --silent --no-fund --no-audit "${need[@]}"
fi
# Scripts the skills write require() these globally installed modules.
if [ ! -f /etc/profile.d/opencuria-node-path.sh ]; then
  echo "export NODE_PATH=\"$root\"" | $SUDO tee /etc/profile.d/opencuria-node-path.sh >/dev/null
fi
echo "Documents are ready."
"""

#: Catalog plugins made of vendored skills only.
SKILL_PLUGINS = (
    SkillsPlugin(
        slug="documents",
        title="Documents",
        description=(
            "Create, edit and analyze Word documents, Excel spreadsheets, "
            "PowerPoint decks and PDFs (Anthropic's document skills). Sets up "
            "LibreOffice, Poppler and the Python and npm libraries they use."
        ),
        category="documents",
        skills=(
            GitSkills(
                ANTHROPIC_SKILLS,
                ANTHROPIC_SKILLS_COMMIT,
                paths=("skills/docx", "skills/xlsx", "skills/pptx", "skills/pdf"),
                license="Apache-2.0",
            ),
        ),
        setup=CatalogSetup(linux=DOCUMENTS_SETUP_LINUX, timeout_seconds=1800),
        icon="documents.svg",
        repository_url="https://github.com/anthropics/skills",
    ),
)
