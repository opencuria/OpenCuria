"""Bring the test database back to its first rows after a transactional test.

Django truncates every table, which writes each of their indexes to disk, and
seeds the permissions, catalog plugins and image definitions again: over a
second per test. A copy of the seeded rows within the database takes a fraction.
"""

from __future__ import annotations

from collections.abc import Callable

from django.db import connection, transaction
from django.test import TransactionTestCase
from psycopg2.sql import SQL, Composed, Identifier


def keep_seeded_rows(
    schema: str = "seeded",
) -> Callable[[TransactionTestCase], None]:
    """Copy the rows of the migrated database to a new *schema*.

    Returns a ``TransactionTestCase._fixture_teardown`` that restores them.
    """
    deletes: list[Composed] = []
    inserts: list[Composed] = []
    with connection.cursor() as cursor:
        cursor.execute(SQL("CREATE SCHEMA {}").format(Identifier(schema)))
        for name in connection.introspection.django_table_names(
            only_existing=True, include_views=False
        ):
            table, copy = Identifier(name), Identifier(schema, name)
            deletes.append(SQL("DELETE FROM {};").format(table))
            cursor.execute(SQL("CREATE TABLE {} AS TABLE {}").format(copy, table))
            if cursor.rowcount:
                inserts.append(SQL("INSERT INTO {} TABLE {};").format(table, copy))
    statements = SQL("").join([*deletes, *inserts])

    def restore(_test: TransactionTestCase) -> None:
        # Foreign keys are checked at commit, so the tables' order is free.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statements)

    return restore
