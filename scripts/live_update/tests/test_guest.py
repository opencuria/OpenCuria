"""Tests for the image of the workspace."""

import re

from live_update.guest import EFFECTS, definition, effects, recipe
from live_update.tools import start, wait_for
from repo_rules.repository import run_program


def test_the_command_waits_for_its_file_and_writes_down_begin_and_end(tmp_path):
    script = (
        recipe("http://model").partition("<<'EFFECT'\n")[2].partition("EFFECT\n")[0]
    )
    log, go, program = tmp_path / "effects", tmp_path / "go", tmp_path / "effect"
    program.write_text(script.replace(EFFECTS, str(log)))

    running = start(["/bin/sh", str(program), "long", str(go)], tmp_path / "said")
    said = (tmp_path / "said").read_text
    wait_for("its first sign", lambda: said() == "tick 1\n", 20, every=0.01)
    assert effects(log.read_text()) == {"long": ["begin"]}
    run_program(["/bin/sh", str(program), "short"]).check_returncode()
    go.touch()
    assert running.wait(20) == 0

    assert said().splitlines()[-1] == "did long"
    assert effects(log.read_text()) == {
        "long": ["begin", "end"],
        "short": ["begin", "end"],
    }


def test_the_recipe_is_a_program_that_ends_before_the_desktop():
    script = recipe("http://10.0.0.1:80/v'1")

    run_program(["/bin/bash", "-n"], stdin=script.encode()).check_returncode()
    assert script.endswith("\nexit 0\n")
    line = next(line for line in script.splitlines() if "managed-settings" in line)
    command = re.sub(r">.*", "", line)
    shown = run_program(["/bin/sh", "-c", command]).stdout.decode()
    assert shown == '{"env": {"ANTHROPIC_BASE_URL": "http://10.0.0.1:80/v\'1"}}\n'


def test_the_definition_is_what_the_api_takes():
    order = definition("http://model")

    assert order["base_distro"] == "ubuntu:24.04"
    assert order["custom_init_script"] == recipe("http://model")
