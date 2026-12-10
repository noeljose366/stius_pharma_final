"""A small bridge so forecast.py can keep using plain SQL.

The forecasting code reads a lot of sales history and groups it by week. That is easier to write and
faster to run as SQL than as ORM calls, so it talks to the same database through Django's own
connection. Rows can be read by column name (row["id"]) or by position (row[0]).
"""
from django.db import connection


class Row:
    __slots__ = ("_cols", "_vals")

    def __init__(self, cols, vals):
        self._cols, self._vals = cols, vals

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._vals[self._cols.index(key)]
        return self._vals[key]

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def keys(self):
        return list(self._cols)


class Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class SqlReader:
    def execute(self, sql, params=()):
        with connection.cursor() as cur:
            cur.execute(sql.replace("?", "%s"), list(params))
            cols = [c[0] for c in cur.description] if cur.description else []
            return Result([Row(cols, tuple(r)) for r in cur.fetchall()])


def reader():
    return SqlReader()
