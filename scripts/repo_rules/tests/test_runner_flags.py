import json

import pytest

from repo_rules.runner_flags import (
    argument_problems,
    commands,
    npm_run,
    problems,
    run_steps,
    runner_call,
)

ROOT = {
    "workspaces": ["webapp", "mobile", "packages/*"],
    "scripts": {
        "test:shared": "vitest run --config packages/client/vitest.config.ts",
        "test:coverage": "npm run test:coverage --workspaces && npm run check:coverage",
        "test:mutation": "stryker run stryker.client.config.mjs && npm run check:mutation",
        "check:coverage": "cd scripts && python3 -m repo_rules.coverage_floors_ts",
        "check:mutation": "cd scripts && python3 -m repo_rules.mutation_floors_ts",
    },
}
WEBAPP = {"scripts": {"test": "vitest run", "test:coverage": "vitest run --coverage"}}
MOBILE = {
    "scripts": {
        "start": "APP_VARIANT=development expo start --dev-client",
        "test": "npm run test:logic && npm run test:ui",
        "test:logic": "vitest run --config vitest.config.ts",
        "test:ui": "jest --runInBand",
        "test:coverage": (
            "vitest run --config vitest.config.ts --coverage && jest --maxWorkers=2 --coverage"
        ),
    }
}
WORKFLOW = ".github/workflows/ci.yml"
CI = """jobs:
  test:
    steps:
      - name: Run tests with coverage
        run: >-
          npm run test:coverage
          -w webapp -w mobile
      - run: npm run check:coverage -- webapp mobile-logic
      - name: Many lines
        run: |
          npm run lint
          npm run test -w mobile
"""


def _texts(changes: dict[str, str] | None = None) -> dict[str, str | None]:
    manifests = {
        "package.json": ROOT,
        "webapp/package.json": WEBAPP,
        "mobile/package.json": MOBILE,
    }
    texts: dict[str, str | None] = {
        path: json.dumps(data) for path, data in manifests.items()
    }
    texts[WORKFLOW] = CI
    texts.update(changes or {})
    return texts


def _with_script(manifest: str, name: str, command: str) -> dict[str, str | None]:
    texts = _texts()
    data = json.loads(texts[manifest] or "{}")
    data["scripts"][name] = command
    texts[manifest] = json.dumps(data)
    return texts


def test_the_committed_commands_pass():
    assert problems(_texts()) == []


@pytest.mark.parametrize(
    ("runner", "arguments"),
    [
        ("vitest", ["run", "--reporter=default"]),
        ("vitest", ["run", "--reporter", "dot"]),
        ("vitest", ["run", "--sequence.shuffle=false"]),
        ("vitest", ["run", "-t", "renders"]),
        ("vitest", ["run", "--project", "unit"]),
        ("vitest", ["run", "src/lib"]),
        ("vitest", ["run", "--passWithNoTests"]),
        ("vitest", ["run", "--coverage.enabled=false"]),
        ("vitest", ["run", "--config", "vitest.loose.config.ts"]),
        ("vitest", ["--coverage", "run"]),
        ("jest", ["--reporters=default"]),
        ("jest", ["--randomize=false"]),
        ("jest", ["--testNamePattern", "renders"]),
        ("jest", ["--selectProjects", "ios"]),
        ("jest", ["--config", "jest.loose.config.cjs"]),
        ("jest", ["--maxWorkers=all"]),
        ("stryker", ["run", "--thresholds.break", "0"]),
        ("stryker", ["run", "stryker.client.json"]),
    ],
)
def test_an_argument_that_changes_the_run_is_reported(runner, arguments):
    assert argument_problems(runner, arguments) != []


@pytest.mark.parametrize(
    ("runner", "arguments"),
    [
        ("vitest", ["run"]),
        ("vitest", ["run", "--coverage"]),
        ("vitest", ["run", "--config", "packages/chat-core/vitest.config.ts"]),
        ("vitest", ["run", "--config=vitest.config.ts"]),
        ("jest", ["--runInBand"]),
        ("jest", ["--maxWorkers=2", "--coverage"]),
        ("jest", ["--maxWorkers", "50%"]),
        ("stryker", ["run", "stryker.mobile.config.mjs"]),
    ],
)
def test_a_config_coverage_and_the_worker_count_pass(runner, arguments):
    assert argument_problems(runner, arguments) == []


@pytest.mark.parametrize(
    "command",
    [
        "vitest run -t renders",
        "npx vitest run -t renders",
        "npx --yes vitest run -t renders",
        "npm exec -- vitest run -t renders",
        "CI=true vitest run -t renders",
        "node node_modules/vitest/vitest.mjs run -t renders",
        "node ./node_modules/jest/bin/jest.js --reporters=default",
        "./node_modules/.bin/jest --reporters=default",
    ],
)
def test_every_way_to_start_a_runner_is_read(command):
    calls = [runner_call(tokens) for tokens in commands(command)]
    found = [call for call in calls if call is not None]
    assert len(found) == 1
    runner, arguments = found[0]
    assert argument_problems(runner, arguments) != []


def test_a_script_line_splits_at_every_shell_operator():
    split = list(
        commands("cd x && vitest run; jest --runInBand || stryker run a | tee b")
    )
    assert [tokens[:1] for tokens in split] == [
        ["cd"],
        ["vitest"],
        ["jest"],
        ["stryker"],
        ["tee"],
    ]


def test_a_script_of_any_manifest_is_checked():
    texts = _with_script(
        "webapp/package.json",
        "test:coverage",
        "vitest run --coverage --reporter=default",
    )
    found = problems(texts)
    assert len(found) == 1
    assert found[0].startswith("webapp/package.json test:coverage:")
    assert "`--reporter=default`" in found[0]


def test_a_script_flag_after_another_command_is_checked():
    texts = _with_script(
        "mobile/package.json",
        "test:coverage",
        "vitest run --config vitest.config.ts --coverage && jest --coverage --randomize=false",
    )
    assert len(problems(texts)) == 1


def test_npm_run_reads_its_script_workspaces_and_forwarded_words():
    run = npm_run(
        ["npm", "run", "-w", "webapp", "test:coverage", "--", "--reporter=dot"]
    )
    assert run is not None
    assert (run.script, run.workspaces, run.forwarded) == (
        "test:coverage",
        ("webapp",),
        ("--reporter=dot",),
    )
    every = npm_run(["npm", "run", "test:coverage", "--workspaces"])
    assert every is not None
    assert every.workspaces is None
    assert npm_run(["npm", "test", "--", "src"]) is not None
    assert npm_run(["npm", "ci"]) is None


@pytest.mark.parametrize(
    "step",
    [
        "npm run test:coverage -w webapp -- --reporter=default",
        "npm run test:coverage -w webapp src/lib",
        "npm test -w mobile -- -t renders",
        "npm run test:coverage -- --sequence.shuffle=false",
        "npm run test:logic --workspace=mobile -- --reporter=dot",
    ],
)
def test_arguments_forwarded_to_a_script_that_starts_a_runner_are_reported(step):
    ci = CI + f"      - run: {step}\n"
    found = problems(_texts({WORKFLOW: ci}))
    assert len(found) == 1
    assert "starts a test runner" in found[0]


def test_arguments_forwarded_to_other_scripts_pass():
    ci = CI + "      - run: npm run check:coverage -- client\n"
    assert problems(_texts({WORKFLOW: ci})) == []


def test_a_forwarding_script_in_a_manifest_is_checked():
    texts = _with_script(
        "package.json", "test:web", "npm run test -w webapp -- -t renders"
    )
    found = problems(texts)
    assert len(found) == 1
    assert found[0].startswith("package.json test:web:")


def test_a_workflow_runs_every_block_and_folded_step():
    steps = list(run_steps(CI))
    assert steps == [
        "npm run test:coverage -w webapp -w mobile",
        "npm run check:coverage -- webapp mobile-logic",
        "npm run lint\nnpm run test -w mobile",
    ]
    action = "runs:\n  steps:\n    - run: npx vitest run --reporter=dot\n"
    found = problems(_texts({".github/actions/node/action.yml": action}))
    assert [line.split(":")[0] for line in found] == [".github/actions/node/action.yml"]


def test_a_command_the_lexer_cannot_split_fails_when_it_names_a_runner():
    ci = CI + "      - run: npx vitest run 'unbalanced\n"
    found = problems(_texts({WORKFLOW: ci}))
    assert len(found) == 1
    assert "cannot split" in found[0]
    quiet = CI + "      - run: echo 'unbalanced\n"
    assert problems(_texts({WORKFLOW: quiet})) == []
