"""Run the shared Agent repository operations under a SQLite writer transaction."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import re

from .postgres_agent_structure_loop import PostgresAgentStructureLoopRepository
from .postgres_agent_structure_proposals import PostgresAgentStructureProposalRepository
from .postgres_agent_structure_steers import PostgresAgentStructureSteerRepository
from .postgres_agent_table_materializations import PostgresAgentTableMaterializationRepository


# Only the repositories in this module use these fixed SQL conversions. Their
# PostgreSQL locks are represented by BEGIN IMMEDIATE on the same connection.
_ROW_LOCK = re.compile(r"\bFOR UPDATE(?: SKIP LOCKED)?\b")
_ADVISORY_LOCK = re.compile(r"SELECT pg_advisory_xact_lock\(hashtext(?:extended)?\((?:%s|\?)(?:, [0-9]+)?\)\)")
_TIMESTAMPS = {"created_at", "updated_at", "expires_at", "applied_at", "occurred_at"}
_NOW = "strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')"


class _AgentCursor:
    def __init__(self, cursor) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def fetchone(self):
        row = self._cursor.fetchone()
        return None if row is None else self._row(row)

    def fetchall(self):
        return [self._row(row) for row in self._cursor.fetchall()]

    @staticmethod
    def _row(row):
        value = dict(row)
        for key in _TIMESTAMPS.intersection(value):
            if isinstance(value[key], str):
                value[key] = datetime.fromisoformat(value[key]).astimezone(timezone.utc)
        return value


class SQLiteAgentConnection:
    def __init__(self, connection) -> None:
        if not connection.in_transaction:
            raise RuntimeError("Agent repository writes require an active SQLite transaction")
        self._connection = connection

    def execute(self, sql: str, arguments=()):
        if _ADVISORY_LOCK.fullmatch(sql.strip()):
            return None
        sql = _ROW_LOCK.sub("", sql).replace("::jsonb", "").replace("%s", "?")
        sql = sql.replace("now()", _NOW).replace("RETURNING command.*", "RETURNING *")
        values = tuple(
            value.astimezone(timezone.utc).isoformat(timespec="microseconds")
            if isinstance(value, datetime) else value
            for value in arguments
        )
        return _AgentCursor(self._connection.execute(sql, values))


class _RepositoryDatabase:
    def __init__(self, database) -> None:
        self._database = database

    @contextmanager
    def connection(self):
        with self._database.connection(immediate=True) as connection:
            yield SQLiteAgentConnection(connection)


class _SQLiteRepository:
    def __init__(self, database) -> None:
        super().__init__(_RepositoryDatabase(database))


class SQLiteAgentStructureLoopRepository(_SQLiteRepository, PostgresAgentStructureLoopRepository):
    pass


class SQLiteAgentStructureProposalRepository(_SQLiteRepository, PostgresAgentStructureProposalRepository):
    pass


class SQLiteAgentStructureSteerRepository(_SQLiteRepository, PostgresAgentStructureSteerRepository):
    pass


class SQLiteAgentTableMaterializationRepository(_SQLiteRepository, PostgresAgentTableMaterializationRepository):
    pass
