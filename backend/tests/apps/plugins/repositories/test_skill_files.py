"""Skill blobs are stored once per hash; skill folders are replaced by path.

Replacing a skill's files keeps rows whose path stays (updating blob and
mode in place), deletes the others and creates new ones; the blobs must be
stored first. Unused blobs are pruned only once they are older than the
grace period, so an open editor's uploads survive.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.plugins.models import Plugin, PluginSkill, PluginSkillFile, SkillBlob
from apps.plugins.repositories.skill_files import (
    FileRow,
    PluginSkillFileRepository,
    SkillBlobRepository,
    StoredFile,
)

pytestmark = pytest.mark.django_db


def _blob(data: bytes) -> SkillBlob:
    return SkillBlobRepository.store(sha256=hashlib.sha256(data).hexdigest(), data=data)


@pytest.fixture
def skill() -> PluginSkill:
    plugin = Plugin.objects.create(name="Files", slug="skill-files-repository")
    return PluginSkill.objects.create(
        plugin=plugin, name="Guide", slug="guide", body="b"
    )


def test_store_keeps_the_first_bytes_of_a_hash() -> None:
    first = _blob(b"content")
    again = SkillBlobRepository.store(sha256=first.sha256, data=b"other bytes")

    assert again.id == first.id
    assert (again.size, bytes(again.data)) == (7, b"content")
    assert SkillBlob.objects.filter(sha256=first.sha256).count() == 1


def test_sizes_and_read_return_only_stored_blobs() -> None:
    small, large = _blob(b"ab"), _blob(b"abcdef")
    unknown = "f" * 64

    assert SkillBlobRepository.sizes([small.sha256, large.sha256, unknown]) == {
        small.sha256: 2,
        large.sha256: 6,
    }
    assert SkillBlobRepository.read(iter([large.sha256, unknown])) == {
        large.sha256: b"abcdef"
    }
    assert SkillBlobRepository.sizes([]) == SkillBlobRepository.read([]) == {}


def test_replace_for_skill_updates_rows_in_place(skill: PluginSkill) -> None:
    one, two, three = _blob(b"one"), _blob(b"two"), _blob(b"three")
    PluginSkillFileRepository.replace_for_skill(
        skill,
        [FileRow("run.sh", one.sha256, executable=True), FileRow("old.md", two.sha256)],
    )
    kept_id = PluginSkillFile.objects.get(skill=skill, path="run.sh").id

    PluginSkillFileRepository.replace_for_skill(
        skill, [FileRow("run.sh", two.sha256), FileRow("new.md", three.sha256)]
    )

    assert PluginSkillFileRepository.list_for_skills([skill.id]) == [
        StoredFile(skill.id, "new.md", three.sha256, 5, False),
        StoredFile(skill.id, "run.sh", two.sha256, 3, False),
    ]
    assert PluginSkillFile.objects.get(skill=skill, path="run.sh").id == kept_id
    blob = PluginSkillFileRepository.get_blob(skill.id, "new.md")
    assert blob is not None
    assert bytes(blob.data) == b"three"
    assert PluginSkillFileRepository.get_blob(skill.id, "old.md") is None
    assert PluginSkillFileRepository.list_for_skills([]) == []


def test_replace_for_skill_needs_stored_blobs(skill: PluginSkill) -> None:
    with pytest.raises(KeyError):
        PluginSkillFileRepository.replace_for_skill(skill, [FileRow("a.md", "0" * 64)])
    assert not PluginSkillFile.objects.filter(skill=skill).exists()


def test_prune_unused_deletes_only_old_unused_blobs(skill: PluginSkill) -> None:
    old_used, old_unused, fresh_unused = _blob(b"u"), _blob(b"o"), _blob(b"f")
    PluginSkillFileRepository.replace_for_skill(skill, [FileRow("u", old_used.sha256)])
    two_days_ago = timezone.now() - timedelta(days=2)
    SkillBlob.objects.filter(id__in=[old_used.id, old_unused.id]).update(
        created_at=two_days_ago
    )

    deleted = SkillBlobRepository.prune_unused(
        created_before=timezone.now() - timedelta(days=1)
    )

    assert deleted == 1
    remaining = set(
        SkillBlob.objects.filter(
            id__in=[old_used.id, old_unused.id, fresh_unused.id]
        ).values_list("id", flat=True)
    )
    assert remaining == {old_used.id, fresh_unused.id}
