"""New migrations leave the release that still runs working."""

from __future__ import annotations

import importlib
import os
import shutil
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.apps import apps
from django.db import connection
from psycopg2.sql import SQL, Identifier

from tests.support.migration_rules import Schema, breaking_migrations

TYPES = {("run", "state"): "character varying(16)", ("run", "count"): "integer"}


@pytest.fixture
def empty_schema() -> Iterator[None]:
    """Give the connection an empty schema of its own in the test database."""
    name = Identifier("migrated_by_test")
    with connection.cursor() as cursor:
        cursor.execute(SQL("CREATE SCHEMA {}").format(name))
        cursor.execute(SQL("SET search_path TO {}").format(name))
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET search_path")
            cursor.execute(SQL("DROP SCHEMA {} CASCADE").format(name))


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("empty_schema")
def test_the_new_migrations_leave_the_last_release_working():
    """CI names the migrations of that release (``python3 -m release migrations``)."""
    released = os.environ.get("RELEASED_MIGRATIONS", "").split()
    may_remove = os.environ.get("MAJOR_CHANGED") == "true"

    assert breaking_migrations(released, may_remove=may_remove) == {}


# --- The rules for SQL as Django writes it --------------------------------------------


def problems(*statements: str) -> list[str]:
    schema = Schema(lambda table, column: TYPES.get((table, column), ""))
    return schema.problems(statements)


NEW_TABLE = 'CREATE TABLE "fresh" ("id" uuid NOT NULL PRIMARY KEY, "run_id" uuid NULL);'
NEW_COLUMN = 'ALTER TABLE "run" ADD COLUMN "worker" uuid NULL;'

HARMLESS = {
    "comments and transactions": ("BEGIN;", "--", "-- Add field to run", "COMMIT;"),
    "everything about a new table": (
        NEW_TABLE,
        'ALTER TABLE "fresh" ADD COLUMN "mood" integer NOT NULL;',
        'ALTER TABLE "fresh" ALTER COLUMN "mood" TYPE bigint;',
        'ALTER TABLE "fresh" ADD CONSTRAINT "u" UNIQUE ("mood");',
        'CREATE UNIQUE INDEX "i" ON "fresh" ("mood");',
    ),
    "a nullable column": (NEW_COLUMN,),
    "a default the database knows": (
        """ALTER TABLE "run" ADD COLUMN "mood" varchar(64) DEFAULT '' NOT NULL;""",
        'ALTER TABLE "run" ADD COLUMN "n" integer DEFAULT 0 NOT NULL CHECK ("n" >= 0);',
    ),
    "a text that only looks like a rule": (
        """ALTER TABLE "run" ADD COLUMN "mood" text DEFAULT 'NOT NULL ''UNIQUE' NULL;""",
    ),
    "a longer text": ('ALTER TABLE "run" ALTER COLUMN "state" TYPE varchar(32);',),
    "a text without a limit": (
        'ALTER TABLE "run" ALTER COLUMN "state" TYPE text USING "state"::text;',
    ),
    "a unique column that stays empty": (
        'ALTER TABLE "run" ADD COLUMN "client" uuid NULL UNIQUE;',
    ),
    "a unique pair with a column that stays empty": (
        NEW_COLUMN,
        'ALTER TABLE "run" ADD CONSTRAINT "u" UNIQUE ("session_id", "worker");',
        """CREATE UNIQUE INDEX "i" ON "run" ("worker") WHERE "state" = 'x';""",
    ),
    "a check of new columns": (
        NEW_COLUMN,
        'ALTER TABLE "run" ADD CONSTRAINT "c" CHECK (("run"."worker" IS NOT NULL));',
    ),
    "a link from a new column": (
        NEW_COLUMN,
        'ALTER TABLE "run" ADD CONSTRAINT "f" FOREIGN KEY ("worker") REFERENCES "x" ("y");',
    ),
    "a rule that goes away": (
        'ALTER TABLE "run" ALTER COLUMN "state" DROP NOT NULL;',
        'ALTER TABLE "run" DROP CONSTRAINT "u";',
        """ALTER TABLE "run" ALTER COLUMN "state" SET DEFAULT 'new';""",
    ),
}

NO_VALUE = "run.mood: the old version leaves it out (db_default)"

BREAKING = {
    "a default only Django knows": (
        (
            'ALTER TABLE "run" ADD COLUMN "mood" integer DEFAULT 0 NOT NULL;',
            'ALTER TABLE "run" ALTER COLUMN "mood" DROP DEFAULT;',
            'ALTER TABLE "run" ADD COLUMN "good" integer DEFAULT 0 NOT NULL;',
        ),
        NO_VALUE,
    ),
    "a required column": (
        ('ALTER TABLE "run" ADD COLUMN "mood" integer NOT NULL;',),
        NO_VALUE,
    ),
    "a new column that becomes required": (
        (
            'ALTER TABLE "run" ADD COLUMN "mood" integer NULL;',
            'ALTER TABLE "run" ALTER COLUMN "mood" SET NOT NULL;',
        ),
        NO_VALUE,
    ),
    "a column that becomes required": (
        ('ALTER TABLE "run" ALTER COLUMN "state" SET NOT NULL;',),
        "run.state: the old version may still write null",
    ),
    "a default that goes away": (
        ('ALTER TABLE "run" ALTER COLUMN "state" DROP DEFAULT;',),
        "run.state: the old version may rely on the default",
    ),
    "a shorter text": (
        ('ALTER TABLE "run" ALTER COLUMN "state" TYPE varchar(8);',),
        "run.state: becomes varchar(8)",
    ),
    "another type": (
        ('ALTER TABLE "run" ALTER COLUMN "count" TYPE uuid USING "count"::uuid;',),
        "run.count: becomes uuid",
    ),
    "a unique column with one value": (
        ("""ALTER TABLE "run" ADD COLUMN "mood" text DEFAULT '' NOT NULL UNIQUE;""",),
        "run.mood: unique, but all rows of the old version are alike",
    ),
    "a unique pair of columns in use": (
        ('ALTER TABLE "run" ADD CONSTRAINT "u" UNIQUE ("session_id", "count");',),
        "run: UNIQUE (session_id, count) may refuse what the old version writes",
    ),
    "a unique index": (
        ('CREATE UNIQUE INDEX "i" ON "run" ("state") WHERE "count" = 1;',),
        "run: UNIQUE (state) may refuse what the old version writes",
    ),
    "a unique column for which null is a value": (
        (
            NEW_COLUMN,
            'ALTER TABLE "run" ADD CONSTRAINT "u" UNIQUE NULLS NOT DISTINCT ("worker");',
        ),
        "run: UNIQUE (worker) may refuse what the old version writes",
    ),
    "a check of a column in use": (
        (
            NEW_COLUMN,
            """ALTER TABLE "run" ADD CONSTRAINT "c" CHECK (("worker" = "state"));""",
        ),
        "run: CHECK (worker, state) may refuse what the old version writes",
    ),
    "a link from a column in use": (
        (
            'ALTER TABLE "run" ADD CONSTRAINT "f" FOREIGN KEY ("count") REFERENCES "x" ("y");',
        ),
        "run: FOREIGN KEY (count) may refuse what the old version writes",
    ),
}


USED = "dropped while a release uses it"
DROPS = {
    'ALTER TABLE "run" DROP COLUMN "state" CASCADE;': [f"run.state: {USED}"],
    'ALTER TABLE "run" DROP COLUMN "gone" CASCADE;': [],
    'ALTER TABLE "run" DROP COLUMN "gone", DROP COLUMN IF EXISTS "count";': [
        f"run.count: {USED}"
    ],
    "ALTER TABLE run DROP COLUMN gone;": [f".?: {USED}"],
    'ALTER TABLE "lost" DROP COLUMN "state";': [],
    'DROP TABLE "run" CASCADE;': [f"run: {USED}"],
    'DROP TABLE IF EXISTS "lost" CASCADE;': [],
    'DROP TABLE "lost", "run";': [f"run: {USED}"],
    "DROP TABLE lost;": [f"lost;: {USED}"],
}


@pytest.mark.parametrize("statement", DROPS)
def test_a_new_major_version_drops_only_what_nothing_uses(statement: str):
    schema = Schema(lambda table, column: "", {"run": {"state", "count"}})

    assert schema.problems([statement]) == DROPS[statement]


@pytest.mark.parametrize("statement", DROPS)
def test_within_a_major_version_nothing_is_dropped(statement: str):
    assert problems(statement)


@pytest.mark.parametrize("name", HARMLESS)
def test_what_the_old_version_does_not_notice_passes(name: str):
    assert problems(*HARMLESS[name]) == []


@pytest.mark.parametrize("name", BREAKING)
def test_what_breaks_the_old_version_is_named(name: str):
    statements, finding = BREAKING[name]

    assert problems(*statements) == [finding]


def test_a_column_of_an_earlier_new_migration_is_still_new():
    schema = Schema(lambda table, column: "")
    unique = 'ALTER TABLE "run" ADD CONSTRAINT "u" UNIQUE ("worker");'

    assert schema.problems([NEW_COLUMN]) == []
    assert schema.problems([unique]) == []
    assert Schema(lambda table, column: "").problems([unique]) != []


# --- Real migrations ------------------------------------------------------------------

MIGRATIONS = {
    "0003_good": """
        migrations.AddField("user", "seat", models.IntegerField(null=True, unique=True)),
        migrations.AddField(
            "user", "mood", models.CharField(max_length=8, default="", db_default="")
        ),
        migrations.AlterField("user", "mood", models.CharField(max_length=9)),
        """,
    "0004_required": """
        migrations.AddField("user", "level", models.IntegerField(default=0)),
        migrations.AddField(
            "user", "rank", models.IntegerField(default=0, db_default=0)
        ),
        """,
    "0005_renamed": 'migrations.RenameField("user", "seat", "chair"),',
    "0006_removed": 'migrations.RemoveField("user", "password"),',
    "0007_locked": """
        migrations.AddField("user", "late", models.IntegerField(null=True)),
        migrations.AddIndex("user", models.Index(fields=["email"], name="slow")),
        """,
    "0008_import": "migrations.RunPython(touch, migrations.RunPython.noop),",
}
#: The two steps of a removal: the models forget it first, the tables later.
REMOVAL = {
    "0003_unused": """
        migrations.SeparateDatabaseAndState(state_operations=[
            migrations.RemoveField("user", "last_login"),
            migrations.DeleteModel("LoginSession"),
        ]),
        """,
    "0004_dropped": """
        migrations.RunSQL('ALTER TABLE "accounts_user" DROP COLUMN "last_login"'),
        migrations.RunSQL('DROP TABLE "accounts_loginsession"'),
        """,
}


@pytest.fixture
def own_migrations() -> dict[str, str]:
    """Return what ``accounts`` gets after its real migrations."""
    return MIGRATIONS


@pytest.fixture
def migrations_of_accounts(
    tmp_path: Path, settings, monkeypatch, own_migrations: dict[str, str]
) -> str:
    """Give ``accounts`` the migrations above; the other apps have none."""
    package = tmp_path / "synthetic_migrations"
    real = importlib.import_module("apps.accounts.migrations").__path__[0]
    shutil.copytree(real, package, ignore=shutil.ignore_patterns("__pycache__"))
    previous = "0002_login_sessions"
    for name, operations in own_migrations.items():
        (package / f"{name}.py").write_text(
            "from django.db import migrations, models\n"
            "from apps.accounts.models import User\n"
            "def touch(apps, schema_editor):\n    User.objects.count()\n"
            "class Migration(migrations.Migration):\n"
            f"    dependencies = [('accounts', '{previous}')]\n"
            f"    operations = [\n{textwrap.dedent(operations)}\n]\n",
            encoding="utf-8",
        )
        previous = name
    monkeypatch.syspath_prepend(str(tmp_path))
    modules: dict[str, str | None] = {
        config.label: None for config in apps.get_app_configs()
    }
    del modules["auth"], modules["contenttypes"]
    settings.MIGRATION_MODULES = {**modules, "accounts": package.name}
    return package.name


WRONG_IMPORT = (
    "'touch': Could not find an 'apps.get_model(\"...\", \"User\")' call."
    " Importing the model directly is incorrect for data migrations."
)
EXPECTED = {
    "accounts.0004_required": [
        "accounts_user.level: the old version leaves it out (db_default)"
    ],
    "accounts.0005_renamed": ["accounts_user.seat: RENAMING columns"],
    "accounts.0006_removed": [f"accounts_user.password: {USED}"],
    "accounts.0007_locked": [
        "CREATE INDEX prolongs transaction, delaying lock release"
    ],
    "accounts.0008_import": [WRONG_IMPORT],
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("empty_schema", "migrations_of_accounts")
@pytest.mark.parametrize("may_remove", [False, True])
def test_real_migrations_are_judged_on_the_schema_they_find(may_remove: bool):
    """The last release uses the column, so a new major version keeps it as well."""
    assert breaking_migrations(may_remove=may_remove) == EXPECTED


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("empty_schema", "migrations_of_accounts")
def test_the_migrations_of_the_last_release_are_not_judged_again():
    released = [f"accounts.{name}" for name in MIGRATIONS]

    assert breaking_migrations(released) == {}
    assert breaking_migrations(released[:-1]).keys() == {released[-1]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("empty_schema", "migrations_of_accounts")
@pytest.mark.parametrize("own_migrations", [REMOVAL])
@pytest.mark.parametrize(
    ("released", "may_remove", "passes"),
    [
        ([], True, False),
        (["accounts.0003_unused"], False, False),
        (["accounts.0003_unused"], True, True),
    ],
    ids=["still used", "within a major version", "both steps"],
)
def test_a_removal_takes_a_release_and_a_new_major_version(
    released: list[str], may_remove: bool, passes: bool
):
    """The models of the last release have to be without it before the tables are."""
    dropped = [
        f"accounts_user.last_login: {USED}",
        f"accounts_loginsession: {USED}",
    ]

    found = breaking_migrations(released, may_remove=may_remove)

    assert found == ({} if passes else {"accounts.0004_dropped": dropped})


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("empty_schema")
def test_a_released_migration_stays():
    gone = "runners.0009_of_a_withdrawn_release"

    assert breaking_migrations([gone, "runners.0001_initial"]) == {
        gone: ["released, so it can neither go nor change its name"]
    }
