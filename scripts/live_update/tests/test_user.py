"""Tests for what a user does through the API."""

import pytest

from live_update.guest import definition
from live_update.model.script import Call, Script, Step, find
from live_update.tools import CheckError
from live_update.user import User, answers_of

SCRIPT = Script("one", (Step(calls=(Call("effect", "one"),)),))


@pytest.fixture
def user(api):
    user = User(api)
    user.workspace = "w"
    return user


def bodies(web, method="POST"):
    prefix = "/api/v1"
    return {
        asked.path.removeprefix(prefix): asked.body
        for asked in web.asked
        if asked.method == method
    }


def test_an_organization_uses_the_stand_in_for_every_engine(web, user):
    web.answers["POST", "/api/v1/organizations/"] = [(201, {"id": "o"})]
    for provider in ("openrouter", "claude-agent"):
        path = f"/api/v1/provider-config/accounts/{provider}/"
        web.answers["POST", path] = [(201, {"id": f"of-{provider}"})]

    user.settle("http://model")

    account = bodies(web)["/provider-config/accounts/openrouter/"]
    assert account["base_url"] == "http://model/v1"
    assert bodies(web, "PUT") == {
        "/provider-config/selection/openrouter/": {"account_id": "of-openrouter"},
        "/provider-config/selection/claude-agent/": {"account_id": "of-claude-agent"},
    }
    assert user.api.account.organization == "o"


def test_an_image_is_built_on_the_runner_that_is_online(web, user, clock):
    runners = [{"id": "r", "status": "online"}, {"id": "q", "status": "offline"}]
    web.answers["GET", "/api/v1/runners/"] = [(200, []), (200, runners)]
    web.answers["POST", "/api/v1/image-definitions/"] = [(201, {"id": "d"})]
    builds = "/api/v1/image-definitions/d/runner-builds/"
    web.answers["GET", builds] = [
        (200, [{"status": "building", "image_instance_id": None}]),
        (200, [{"status": "active", "image_instance_id": "i"}]),
    ]

    assert user.image("http://model") == "i"
    assert bodies(web)["/image-definitions/"] == definition("http://model")
    order = bodies(web)["/image-definitions/d/runner-builds/"]
    assert order == {"runner_id": "r", "activate": True}


def test_a_build_that_fails_ends_with_its_log(web, user):
    online = [{"id": "r", "status": "online"}]
    web.answers["GET", "/api/v1/runners/"] = [(200, online)]
    web.answers["POST", "/api/v1/image-definitions/"] = [(201, {"id": "d"})]
    builds = "/api/v1/image-definitions/d/runner-builds/"
    failed = [{"status": "failed", "image_instance_id": None}]
    web.answers["GET", builds] = [(200, failed)]
    web.answers["GET", f"{builds}r/log/"] = [(200, {"log": "no space"})]

    with pytest.raises(CheckError, match="no space"):
        user.image("http://model")


def test_a_workspace_is_there_when_nothing_is_done_to_it_any_more(web, user, clock):
    online = [{"id": "r", "status": "online"}]
    web.answers["GET", "/api/v1/runners/"] = [(200, online)]
    web.answers["POST", "/api/v1/workspaces/"] = [(202, {"workspace_id": "new"})]
    runs = {"status": "running", "active_operation": None, "lifecycle_diagnostic": ""}
    web.answers["GET", "/api/v1/workspaces/new/"] = [
        (200, {**runs, "status": "creating"}),
        (200, {**runs, "active_operation": "starting"}),
        (200, runs),
    ]

    assert user.create_workspace("i") == "new"
    assert user.workspace == "new"
    assert bodies(web)["/workspaces/"]["image_instance_id"] == "i"


def test_a_workspace_that_fails_is_not_waited_for(web, user):
    failed = {"status": "failed"}
    web.answers["GET", "/api/v1/workspaces/w/"] = [(200, failed)]

    with pytest.raises(CheckError, match="failed"):
        user.wait_for_workspace()


def test_a_workspace_is_stopped_and_started_by_a_click(web, user, clock):
    stopped = {"status": "stopped", "active_operation": None}
    unclear = {**stopped, "lifecycle_diagnostic": "The runner is asked."}
    clear = {**stopped, "lifecycle_diagnostic": "It was interrupted."}
    web.answers["GET", "/api/v1/workspaces/w/"] = [(200, unclear), (200, clear)]

    user.click("stop")

    assert user.wait_for_workspace("stopped", told="interrupted") == clear
    assert web.asked[0].path == "/api/v1/workspaces/w/stop/"


def test_messages_carry_the_script_and_a_key(web, user):
    sessions = "/api/v1/workspaces/w/harness/sessions/"
    web.answers["POST", sessions] = [(201, {"id": "s"})]

    assert user.chat("codex", SCRIPT, mode="plan", key="k") == "s"
    user.say("s", SCRIPT, "l")

    order = bodies(web)["/workspaces/w/harness/sessions/"]
    assert find(order["prompt"]) == SCRIPT
    assert (order["harness_id"], order["mode"]) == ("codex", "plan")
    assert order["client_message_id"] == "k"
    assert bodies(web)["/harness/sessions/s/message"]["client_message_id"] == "l"


def test_the_user_interferes_with_a_run(web, user):
    user.steer("s", "word")
    user.abort("s")
    user.allow("s", "p")
    user.answer("s", "q", "Yes")

    sent = bodies(web)
    assert sent["/harness/sessions/s/steer"]["prompt"] == "STEER word"
    assert "/harness/sessions/s/abort" in sent
    assert sent["/harness/sessions/s/permissions/p"] == {"response": "once"}
    assert sent["/harness/sessions/s/questions/q"] == {"answers": ["Yes"]}


def test_a_scheduled_prompt_runs_every_minute_until_it_is_stopped(web, user):
    web.answers["POST", "/api/v1/scheduled-tasks/"] = [(201, {"id": "t"})]
    web.answers["GET", "/api/v1/scheduled-tasks/t/runs/"] = [(200, [{"id": 1}])]

    assert user.schedule("native", SCRIPT) == "t"
    assert user.occurrences("t") == [{"id": 1}]
    user.stop_schedule("t")

    order = bodies(web)["/scheduled-tasks/"]
    assert (order["cron_expression"], order["workspace_id"]) == ("* * * * *", "w")
    assert bodies(web, "PATCH") == {"/scheduled-tasks/t/": {"enabled": False}}


def test_only_messages_of_the_agent_are_answers():
    asked, said = {"role": "user", "parts": []}, {"role": "assistant", "parts": []}

    assert answers_of({"messages": [asked, said]}) == [said]
