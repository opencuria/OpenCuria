"""Tests for publishing: the whole way, every interruption and every rerun."""

import hashlib
import io
import json
import tarfile

import pytest

from release.claim import claim
from release.publish import Build, publish, read_digests
from release.registry import IMAGES
from release.signatures import create_key, signer, trusted_keys
from release.tests.conftest import git, resume
from release.tests.fakes import CutError, FakeGitHub, digest_of
from release.tools import ReleaseError
from release.versions import required

V1 = required("1.0")


def assets(world, tag):
    """Return the files of a release as an installation downloads them."""
    return {
        asset["name"]: world.github.contents[asset["id"]]
        for asset in world.visible()[tag]["assets"]
    }


def assert_consistent(world):
    """Nothing visible is half done, whatever happened."""
    for tag, release in world.visible().items():
        files = assets(world, tag)
        version = tag.removeprefix("v")
        assert set(files) == {
            "release.json",
            "release.json.sig",
            f"opencuria-{version}.tar.gz",
        }
        manifest = json.loads(files["release.json"])
        archive = files[f"opencuria-{version}.tar.gz"]
        listed = manifest["files"][f"opencuria-{version}.tar.gz"]
        assert listed["sha256"] == hashlib.sha256(archive).hexdigest()
        assert git(world.origin, "rev-parse", tag) == manifest["commit"]
        assert release["prerelease"] == ("dev" in tag)
        for name in IMAGES:
            assert manifest["images"][name].partition("@")[2] in world.registry.images
    for channel in ("main", "dev"):
        pointer = world.pointer(channel)
        if pointer:
            assert f"v{pointer['version']}" in world.visible()


def assert_finished(world, version, commit):
    """The release is complete, and everything of its channel names it."""
    assert_consistent(world)
    assert f"v{version}" in world.visible()
    assert world.pointer(version.channel)["version"] == str(version)
    tags = {"main": ["latest", "main"], "dev": ["dev"]}[version.channel]
    for name in IMAGES:
        for tag in [*tags, str(version), commit[:7]]:
            assert world.tagged(name, tag) == str(version)


def test_a_release_is_signed_complete_and_pointed_to(world, tmp_path):
    commit = world.commit()

    assert world.release("main", commit) == V1

    assert_finished(world, V1, commit)
    assert world.latest == "v1.0"
    files = assets(world, "v1.0")
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    keys = trusted_keys(world.root)
    assert signer(tmp_path / "release.json", tmp_path / "release.json.sig", keys)
    images = json.loads(files["release.json"])["images"]
    assert set(images) == {*IMAGES, "postgres", "redis", "caddy"}
    with tarfile.open(fileobj=io.BytesIO(files["opencuria-1.0.tar.gz"])) as tar:
        assert "opencuria-1.0/runner/VERSION" in tar.getnames()
    assert world.key not in "".join(world.programs.changes)


def test_everything_visible_happens_after_everything_was_checked(world):
    commit = world.commit()
    build = world.build("dev", commit, claim(world.project, "dev", 1, commit))
    world.programs.changes.clear()

    publish(world.project, build, world.key)

    steps = [
        next(
            step
            for step, text in {
                "upload": "uploads.github.com",
                "tag": "refs/tags/v1.0-dev.1",
                "publish": "--method PATCH",
                "images": "imagetools create",
                "pointer": "refs/heads/releases",
            }.items()
            if text in change
        )
        for change in world.programs.changes
    ]
    assert steps == [
        *["upload"] * 3,
        "tag",
        "publish",
        *["images"] * 3,
        "pointer",
        *["images"] * 3,
    ]


def test_releases_of_both_channels_follow_each_other(world):
    numbers = [
        str(world.release(channel, major=major))
        for channel, major in [
            *[("dev", 1), ("dev", 1), ("main", 1), ("dev", 1), ("main", 1)],
            *[("dev", 2), ("main", 2), ("dev", 2)],
        ]
    ]

    assert numbers == [
        *["1.0-dev.1", "1.0-dev.2", "1.0", "1.1-dev.1", "1.1"],
        *["2.0-dev.1", "2.0", "2.1-dev.1"],
    ]
    assert world.pointer("main")["version"] == "2.0"
    assert world.pointer("main")["stops"] == ["1.1"]
    assert world.tagged("webapp", "latest") == "2.0"
    assert world.tagged("webapp", "dev") == "2.1-dev.1"
    assert_consistent(world)


#: Three uploads, tag, publish, three image tags, the pointer, three channel tags.
CHANGES = 12


@pytest.fixture(scope="module")
def prepared(prepare):
    """Publish a release and claim the number of the next one."""

    def steps(world):
        world.release("main")
        claim(world.project, "main", 1, world.commit())

    return prepare(steps)


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("number", range(CHANGES))
def test_a_cancelled_job_leaves_a_clear_state_and_its_rerun_finishes(
    prepared, tmp_path, monkeypatch, number, after
):
    world = resume(prepared, tmp_path / "world", monkeypatch)
    commit, version = world.head, required("1.1")
    build = world.build("main", commit, version)
    world.programs.cut_at, world.programs.cut_after = number, after

    with pytest.raises(CutError):
        publish(world.project, build, world.key)

    assert_consistent(world)
    world.programs.cut_at = None
    assert claim(world.project, "main", 1, commit) == version
    publish(world.project, build, world.key)
    assert_finished(world, version, commit)
    assert len(world.github.releases) == 2


def test_the_interruptions_above_cover_every_change(world):
    world.release("main")
    commit = world.commit()
    build = world.build("main", commit, claim(world.project, "main", 1, commit))
    world.programs.changes.clear()

    publish(world.project, build, world.key)

    assert len(world.programs.changes) == CHANGES


def test_a_short_outage_is_survived(world):
    commit = world.commit()
    build = world.build("main", commit, claim(world.project, "main", 1, commit))
    world.programs.failing = {
        "releases?per_page": 1,
        "imagetools create": 2,
        "ls-remote": 1,
        "refs/tags/v1.0": 1,
        "--method PATCH": 2,
    }

    publish(world.project, build, world.key)

    assert_finished(world, V1, commit)


def test_an_interrupted_release_is_no_obstacle_for_the_next_one(world):
    old = world.commit()
    claim(world.project, "dev", 1, old)
    new = world.commit()

    version = world.release("dev", new)

    assert version == required("1.0-dev.2")
    publish(world.project, world.build("dev", old, required("1.0-dev.1")), world.key)
    assert_finished(world, version, new)
    assert list(world.visible()) == ["v1.0-dev.2"]


def test_a_rerun_keeps_the_published_files_and_images(world):
    commit = world.commit()
    world.release("main", commit)
    before = assets(world, "v1.0")
    build = world.build("main", commit, V1)
    other = {name: digest_of(f"rebuilt {name}") for name in IMAGES}

    publish(world.project, Build("main", commit, V1, other), world.key)

    assert assets(world, "v1.0") == before
    assert world.registry.tags["backend:latest"] == build.digests["backend"]


def test_leftover_files_of_a_draft_are_replaced(world):
    commit = world.commit()
    version = claim(world.project, "main", 1, commit)
    (draft,) = world.project.github.releases()
    for name in ("release.json", "foreign.txt"):
        path = world.folder / name
        path.write_text("half")
        world.project.github.replace_files(draft, {name: path})

    publish(world.project, world.build("main", commit, version), world.key)

    assert_finished(world, version, commit)


@pytest.mark.parametrize("damage", ["size", "digest", "state", "foreign", "missing"])
def test_an_upload_github_did_not_keep_stops_the_release(world, monkeypatch, damage):
    commit = world.commit()
    build = world.build("main", commit, claim(world.project, "main", 1, commit))
    upload = FakeGitHub._upload

    def broken(self, number, *, body, query):
        answer = upload(self, number, body=body, query=query)
        held = self.releases[int(number)]["assets"]
        if damage == "missing":
            held.pop()
        elif damage == "foreign":
            held.append({**held[-1], "id": self.number(), "name": f"other{len(held)}"})
        else:
            held[-1][damage] = {"size": 1, "digest": digest_of("?"), "state": "new"}[
                damage
            ]
        return answer

    routes = tuple((r, broken if h is upload else h) for r, h in FakeGitHub.ROUTES)
    monkeypatch.setattr(FakeGitHub, "ROUTES", routes)

    with pytest.raises(ReleaseError, match=r"incomplete|unexpected files"):
        publish(world.project, build, world.key)
    assert world.visible() == {}
    assert world.project.git.released() == {}


@pytest.mark.parametrize("wrong", ["version", "commit", "gone", "missing"])
def test_images_of_something_else_are_never_released(world, wrong):
    commit = world.commit()
    version = claim(world.project, "main", 1, commit)
    build = world.build("main", commit, version)
    if wrong == "version":
        build = world.build("main", commit, required("1.7"))
        build = Build("main", commit, version, build.digests)
    elif wrong == "commit":
        build = Build("main", commit, version, world.build("main", "0", V1).digests)
    elif wrong == "gone":
        world.registry.images.clear()
    else:
        build = Build("main", commit, version, {"backend": digest_of("x")})

    with pytest.raises(
        ReleaseError, match=r"is not the backend image|but a release needs"
    ):
        publish(world.project, build, world.key)
    assert world.visible() == {}
    assert world.registry.tags == {}


def test_a_key_no_installation_trusts_publishes_nothing(world, tmp_path):
    (tmp_path / "x/release-keys").mkdir(parents=True)
    create_key("stranger", tmp_path / "stranger.key", tmp_path / "x")
    commit = world.commit()
    build = world.build("main", commit, claim(world.project, "main", 1, commit))

    for key in ((tmp_path / "stranger.key").read_text(), ""):
        with pytest.raises(ReleaseError):
            publish(world.project, build, key)
    assert world.visible() == {}
    assert world.registry.tags == {}
    assert world.pointer("main") == {}


def test_a_number_whose_tag_names_another_commit_is_never_published(world):
    commit = world.commit()
    version = claim(world.project, "main", 1, commit)
    git(world.root, "push", "-q", "origin", "HEAD~1:refs/tags/v1.0")

    with pytest.raises(ReleaseError, match="push"):
        publish(world.project, world.build("main", commit, version), world.key)
    assert world.visible() == {}


def test_a_draft_somebody_deleted_needs_a_new_run(world):
    commit = world.commit()
    build = world.build("main", commit, claim(world.project, "main", 1, commit))
    world.github.releases.clear()

    with pytest.raises(ReleaseError, match="run the whole workflow again"):
        publish(world.project, build, world.key)


def test_a_list_that_lacks_the_new_release_points_to_it_anyway(world, monkeypatch):
    world.release("main")
    stale = world.github.releases.copy()
    commit = world.commit()
    build = world.build("main", commit, claim(world.project, "main", 1, commit))
    listing, change = FakeGitHub._list, FakeGitHub._change
    published = []

    def lagging(self, *, body, query):
        if published:
            return self._page(list(stale.values()), query)
        return listing(self, body=body, query=query)

    def noted(self, number, *, body, query):
        published.append(number)
        return change(self, number, body=body, query=query)

    routes = tuple(
        (r, lagging if h is listing else noted if h is change else h)
        for r, h in FakeGitHub.ROUTES
    )
    monkeypatch.setattr(FakeGitHub, "ROUTES", routes)

    publish(world.project, build, world.key)

    assert_finished(world, required("1.1"), commit)


# -- without a key --------------------------------------------------------------------


def test_without_a_version_only_the_image_tags_move(world):
    commit = world.commit()

    publish(world.project, world.build("main", commit, None), "")
    publish(world.project, world.build("dev", commit, None), "")

    assert set(world.registry.tags) == {
        f"{name}:{tag}"
        for name in IMAGES
        for tag in ("latest", "main", "dev", commit[:7])
    }
    assert world.github.releases == {}
    assert world.pointer("main") == {}


def test_a_rerun_of_an_old_build_moves_no_channel_back(world):
    old, new = world.commit(), world.commit()
    for commit in (new, old):
        publish(world.project, world.build("dev", commit, None), "")

    dev = world.registry.images[world.registry.tags["backend:dev"]]
    assert dev["labels"]["org.opencontainers.image.revision"] == new
    assert f"backend:{old[:7]}" in world.registry.tags


def test_images_from_before_releases_are_replaced(world):
    old = world.build("dev", "f" * 40, None)
    for name in IMAGES:
        world.registry.tags[f"{name}:dev"] = old.digests[name]
    commit = world.commit()

    build = world.build("dev", commit, None)
    publish(world.project, build, "")

    assert world.registry.tags["webapp:dev"] == build.digests["webapp"]


def test_a_channel_with_releases_never_goes_back_to_unsigned_images(world):
    world.release("main")

    publish(world.project, world.build("main", world.commit(), None), "")

    assert world.tagged("backend", "latest") == "1.0"
    assert world.pointer("main")["version"] == "1.0"


def test_the_digests_of_the_image_jobs_are_files(tmp_path):
    (tmp_path / "backend").write_text(f"{digest_of('x')}\n")

    assert read_digests(tmp_path) == {"backend": digest_of("x")}
