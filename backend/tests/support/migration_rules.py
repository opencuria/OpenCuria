"""Find what a new migration breaks for the release that still runs.

An update migrates while the old version works, and a rollback leaves it on the new
schema. Its code must therefore keep reading and writing every table; only a new major
version drops something, and only what the last release before it no longer uses.
django-migration-linter judges what is renamed and which locks a migration holds. Its
rules for new columns, constraints and types look at a whole migration at once and the
one for removals does not know what is in use; here each of them is judged on its own.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from django.apps import apps
from django.db import connection
from django.db.migrations import Migration
from django.db.migrations.executor import MigrationExecutor
from django_migration_linter.migration_linter import MigrationLinter
from django_migration_linter.sql_analyser.analyser import analyse_sql_statements
from django_migration_linter.sql_analyser.postgresql import PostgresqlAnalyser

#: Migrations of before live updates, which ran while nothing else did.
OLDER = frozenset(
    {
        *("accounts.0001_initial", "accounts.0002_login_sessions"),
        *("credentials.0001_initial", "credentials.0002_website_logins"),
        *("harness.0001_initial", "harness.0002_pending_gate_indexes"),
        "harness.0003_message_skill_context",
        *("licensing.0001_initial", "mobile_apps.0001_initial"),
        "notifications.0001_initial",
        "notifications.0002_live_activity_start",
        "notifications.0003_activity_reconcile",
        "oauth_server.0001_initial",
        *("organizations.0001_initial", "organizations.0002_invitations"),
        *("plugins.0001_initial", "plugins.0002_plugin_origins"),
        "plugins.0003_skill_folders_settings_setup",
        *("runners.0001_initial", "runners.0002_process_previews"),
        *("runners.0003_workspace_sharing", "runners.0004_instance_runners"),
        "runners.0005_remove_workspace_repos",
        "scheduled_tasks.0001_initial",
        "scheduled_tasks.0002_remove_scheduler_lease",
    }
)

#: Judged below, column by column.
_OWN_RULES = ("NOT_NULL", "ADD_UNIQUE", "ALTER_COLUMN", "DROP_COLUMN", "DROP_TABLE")
#: Of the linter's warnings: these lock a table for reads as well. An index alone
#: only delays writes; built concurrently, a failure would leave a broken one behind.
_LOCKS = frozenset({"CREATE_INDEX_EXCLUSIVE", "REINDEX"})

_TEXT = re.compile(r"'(?:[^']|'')*'")
_NAME = re.compile(r'"([^"]+)"')
_CREATE = re.compile(r'CREATE TABLE "([^"]+)"')
_ADD_COLUMN = re.compile(r'ALTER TABLE "([^"]+)" ADD COLUMN "([^"]+)" (.*)')
_ALTER_COLUMN = re.compile(r'ALTER TABLE "([^"]+)" ALTER COLUMN "([^"]+)" (.*)')
_CONSTRAINT = re.compile(
    r'ALTER TABLE "([^"]+)" ADD CONSTRAINT "[^"]+" (UNIQUE|CHECK|FOREIGN KEY|EXCLUDE)(.*)'
)
_UNIQUE_INDEX = re.compile(
    r'CREATE UNIQUE INDEX (?:CONCURRENTLY )?"[^"]+" ON "([^"]+)" (.*)'
)
_VARCHAR = re.compile(r"(?:varchar|character varying)\((\d+)\)")
_DROP_TABLE = re.compile(r"DROP TABLE (?:IF EXISTS )?(.*)")
_DROP_COLUMN = re.compile(r'DROP COLUMN (?:IF EXISTS )?(?:"([^"]+)")?')

ColumnType = Callable[[str, str], str]
#: The columns of every table a release uses.
Tables = Mapping[str, Collection[str]]


@dataclass
class _Column:
    """What a row gets in a column the old version does not know."""

    required: bool
    default: bool
    reported: bool = False


@dataclass
class Schema:
    """What the new migrations added so far; everything else is in use."""

    #: The type of a column before the migration.
    column_type: ColumnType
    #: What the last release uses, when anything else may go; None: nothing may.
    in_use: Tables | None = None
    _tables: set[str] = field(default_factory=set[str])
    _columns: dict[tuple[str, str], _Column] = field(
        default_factory=dict[tuple[str, str], _Column]
    )

    def problems(self, statements: Iterable[str]) -> list[str]:
        """Apply a migration's SQL; return what breaks code that ignores its columns."""
        found: list[str] = []
        for statement in statements:
            # Texts may hold anything, also names in quotes.
            found += self._apply(_TEXT.sub("''", statement))
        for (table, name), column in self._columns.items():
            if column.required and not column.default and not column.reported:
                column.reported = True
                found.append(
                    f"{table}.{name}: the old version leaves it out (db_default)"
                )
        return found

    def _apply(self, sql: str) -> Iterator[str]:
        yield from self._drop(sql)
        if created := _CREATE.match(sql):
            self._tables.add(created[1])
        elif added := _ADD_COLUMN.match(sql):
            yield from self._add_column(added[1], added[2], added[3])
        elif altered := _ALTER_COLUMN.match(sql):
            yield from self._alter_column(altered[1], altered[2], altered[3])
        elif constraint := _CONSTRAINT.match(sql):
            yield from self._constrain(constraint[1], constraint[2], constraint[3])
        elif index := _UNIQUE_INDEX.match(sql):
            yield from self._constrain(index[1], "UNIQUE", index[2])

    def _drop(self, sql: str) -> Iterator[str]:
        """Judge every table and column a statement drops."""
        tables = _DROP_TABLE.match(sql)
        if tables is not None:
            for name in _NAME.findall(tables[1]) or [tables[1]]:
                if self.in_use is None or name in self.in_use or '"' not in tables[1]:
                    yield f"{name}: dropped while a release uses it"
            return
        (table,) = _NAME.findall(sql)[:1] or [""]
        for column in _DROP_COLUMN.findall(sql):
            used = None if self.in_use is None else self.in_use.get(table, ())
            if used is None or not column or column in used:
                yield f"{table}.{column or '?'}: dropped while a release uses it"

    def _add_column(self, table: str, name: str, definition: str) -> Iterator[str]:
        if table in self._tables:
            return
        column = _Column("NOT NULL" in definition, " DEFAULT " in f" {definition}")
        self._columns[table, name] = column
        if " UNIQUE" in definition and (column.required or column.default):
            yield f"{table}.{name}: unique, but all rows of the old version are alike"

    def _alter_column(self, table: str, name: str, change: str) -> Iterator[str]:
        column = self._columns.get((table, name))
        if table in self._tables:
            return
        if column is not None:
            column.required |= change.startswith("SET NOT NULL")
            column.default |= change.startswith("SET DEFAULT")
            column.default &= not change.startswith("DROP DEFAULT")
        elif change.startswith("TYPE "):
            before, after = self.column_type(table, name), change.removeprefix("TYPE ")
            if not _widens(before, after):
                yield f"{table}.{name}: becomes {after.split(' USING')[0].rstrip(';')}"
        elif change.startswith("SET NOT NULL"):
            yield f"{table}.{name}: the old version may still write null"
        elif change.startswith("DROP DEFAULT"):
            yield f"{table}.{name}: the old version may rely on the default"

    def _constrain(self, table: str, kind: str, rule: str) -> Iterator[str]:
        """Judge a constraint by the columns it names."""
        if table in self._tables:
            return
        if kind == "UNIQUE":
            columns = _NAME.findall(rule.partition(" WHERE ")[0])
            empty = [self._stays_empty(table, name) for name in columns]
            # One null makes a row differ from all others.
            if any(empty) and "NULLS NOT DISTINCT" not in rule:
                return
        else:
            columns = _NAME.findall(rule.partition(" REFERENCES ")[0])
            if all((table, name) in self._columns for name in columns if name != table):
                return
        listed = ", ".join(name for name in dict.fromkeys(columns) if name != table)
        yield f"{table}: {kind} ({listed}) may refuse what the old version writes"

    def _stays_empty(self, table: str, name: str) -> bool:
        """Whether every row of the old version has null in a column."""
        column = self._columns.get((table, name))
        return column is not None and not column.required and not column.default


def _widens(before: str, after: str) -> bool:
    """Whether a text column only holds more than before."""
    old = _VARCHAR.match(before)
    if old is None:
        return False
    new = _VARCHAR.match(after)
    return after.startswith("text") if new is None else int(new[1]) >= int(old[1])


def _column_type(table: str, column: str) -> str:
    """Return the type of an existing column."""
    query = (
        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute"
        " WHERE attrelid = to_regclass(%s) AND attname = %s"
    )
    with connection.cursor() as cursor:
        cursor.execute(query, [connection.ops.quote_name(table), column])
        row = cursor.fetchone()
    return str(row[0]) if row else ""


def _tables(executor: MigrationExecutor, plan: Iterable[Migration]) -> Tables:
    """Return what the models use after the migrations of *plan*."""
    nodes = [(migration.app_label, migration.name) for migration in plan]
    models = executor.loader.project_state(nodes).apps.get_models(
        include_auto_created=True
    )
    return {
        model._meta.db_table: {
            field.column for field in model._meta.local_concrete_fields
        }
        for model in models
    }


def _linted(linter: MigrationLinter, migration: Migration, sql: list[str]) -> list[str]:
    """Return what django-migration-linter objects to."""
    errors, _, warnings = analyse_sql_statements(PostgresqlAnalyser, sql, _OWN_RULES)
    data_errors, _, _ = linter.analyse_data_migration(migration)
    issues = errors + data_errors + [w for w in warnings if w.code in _LOCKS]
    found: list[str] = []
    for issue in issues:
        place = ".".join(filter(None, (issue.table, issue.column)))
        found.append(f"{place}: {issue.message}" if place else issue.message)
    return found


def breaking_migrations(
    released: Iterable[str] = (), *, may_remove: bool = False
) -> dict[str, list[str]]:
    """Return what the new migrations break, by migration (``app.name``).

    New is what is neither *released* nor older than live updates. The connection's
    schema must be empty: every migration is judged on the schema it will find, where
    it is applied afterwards. *may_remove* is for a new major version: it drops what
    the models of the last release before it no longer have.
    """
    executor = MigrationExecutor(connection)
    everything = executor.loader.graph.leaf_nodes()
    plan = [migration for migration, _ in executor.migration_plan(everything)]
    # Installations have the released ones, also when their release was withdrawn.
    gone = set(released) - {_name(migration) for migration in plan}
    found = {
        name: ["released, so it can neither go nor change its name"] for name in gone
    }
    known = OLDER | set(released)
    new = [
        migration
        for migration in plan
        if _is_ours(migration) and _name(migration) not in known
    ]
    if not new:
        return found
    older = [migration for migration in plan if migration not in new]
    executor.migrate(None, [(migration, False) for migration in older])

    linter = MigrationLinter(no_cache=True, exclude_migration_tests=_OWN_RULES)
    schema = Schema(_column_type, _tables(executor, older) if may_remove else None)
    for migration in new:
        sql = linter.get_sql(migration.app_label, migration.name)
        problems = _linted(linter, migration, sql)
        problems += schema.problems(sql)
        if problems:
            found[_name(migration)] = problems
        MigrationExecutor(connection).migrate(None, [(migration, False)])
    return found


def _name(migration: Migration) -> str:
    return f"{migration.app_label}.{migration.name}"


def _is_ours(migration: Migration) -> bool:
    return apps.get_app_config(migration.app_label).name.startswith("apps.")
