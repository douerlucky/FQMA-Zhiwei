#!/usr/bin/env python3
"""Synchronise one Mapping-backed PostgreSQL shard into MySQL.

The RODI deployment intentionally uses three physical engines.  PostgreSQL is
the authoritative relational copy while the MySQL R2RML file exposes a subset
of its tables as the second relational shard.  A fresh server can therefore
bootstrap the missing MySQL database without embedding benchmark rows in code:

    python scripts/sync_postgresql_to_mysql.py \
      --dataset RODI --source postgresql --target mysql_main

The required tables are derived from the target source's *active R2RML* rather
than from dataset-specific table names.  Every table is loaded into a staging
table and atomically swapped into place, so repeating the command is safe and
an interrupted copy does not destroy the last complete table.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Iterable, Iterator, Sequence

import psycopg2
from psycopg2 import sql as pg_sql
import pymysql
from rdflib import Graph, Namespace


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fqma_engine import config


RR = Namespace("http://www.w3.org/ns/r2rml#")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")
_SQL_TABLE = re.compile(
    r"\b(?:FROM|JOIN)\s+"
    r"(?P<identifier>"
    r'(?:"(?:[^"]|"")+"|`(?:[^`]|``)+`|\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_$]*)'
    r"(?:\s*\.\s*"
    r'(?:"(?:[^"]|"")+"|`(?:[^`]|``)+`|\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_$]*)'
    r")?"
    r")",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    udt_name: str
    nullable: bool
    char_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None


@dataclass(frozen=True)
class PostgresRelation:
    """One physical PostgreSQL relation selected for a Mapping table."""

    schema: str
    table: str


def _unquote_identifier(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('""', '"')
    if len(value) >= 2 and value[0] == value[-1] == "`":
        return value[1:-1].replace("``", "`")
    if len(value) >= 2 and value[0] == "[" and value[-1] == "]":
        return value[1:-1].replace("]]", "]")
    return value


def _identifier_components(value: str) -> list[str]:
    """Split an optionally quoted, schema-qualified SQL identifier."""
    parts: list[str] = []
    current: list[str] = []
    quote = ""
    for character in value.strip():
        if quote:
            current.append(character)
            if (quote == "[" and character == "]") or character == quote:
                quote = ""
            continue
        if character in {'"', "`", "["}:
            quote = character
            current.append(character)
        elif character == ".":
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(character)
    parts.append("".join(current).strip())
    return [_unquote_identifier(part) for part in parts if part]


def tables_from_mapping(mapping_paths: Iterable[str | Path]) -> list[str]:
    """Extract physical table names declared by one or more R2RML files."""
    return sorted(
        {table for _qualifier, table in mapping_table_references(mapping_paths)},
        key=lambda item: (item.casefold(), item),
    )


def mapping_table_references(
    mapping_paths: Iterable[str | Path],
) -> list[tuple[str | None, str]]:
    """Return ``(database/schema qualifier, table)`` pairs from R2RML.

    The qualifier belongs to the *target MySQL SQL* and is therefore not a
    PostgreSQL source schema.  Callers validate it against the configured
    target database, while ``--source-schema`` independently selects the
    authoritative PostgreSQL schema to copy from.
    """
    references: set[tuple[str | None, str]] = set()
    raw_references: list[str] = []
    for raw_path in mapping_paths:
        path = Path(raw_path)
        graph = Graph()
        graph.parse(path, format="turtle")
        for value in graph.objects(None, RR.tableName):
            raw_references.append(str(value))
        for value in graph.objects(None, RR.sqlQuery):
            for match in _SQL_TABLE.finditer(str(value)):
                raw_references.append(match.group("identifier"))

    for raw_reference in raw_references:
        components = _identifier_components(raw_reference)
        if not components:
            continue
        table = components[-1]
        qualifier = components[-2] if len(components) > 1 else None
        references.add((qualifier, table))
    return sorted(
        references,
        key=lambda item: ((item[0] or "").casefold(), item[1].casefold(), item),
    )


def mysql_type(column: Column) -> str:
    """Map PostgreSQL metadata to a lossless-enough MySQL storage type."""
    data_type = column.data_type.lower()
    udt_name = column.udt_name.lower()
    if data_type == "smallint":
        return "SMALLINT"
    if data_type == "integer":
        return "INT"
    if data_type == "bigint":
        return "BIGINT"
    if data_type in {"numeric", "decimal"}:
        precision = min(max(int(column.numeric_precision or 65), 1), 65)
        scale = min(max(int(column.numeric_scale or 0), 0), min(30, precision))
        return f"DECIMAL({precision},{scale})"
    if data_type == "real":
        return "FLOAT"
    if data_type == "double precision":
        return "DOUBLE"
    if data_type == "boolean":
        return "BOOLEAN"
    if data_type == "date":
        return "DATE"
    if data_type.startswith("timestamp"):
        return "DATETIME(6)"
    if data_type.startswith("time"):
        return "TIME(6)"
    if data_type in {"character varying", "varchar"}:
        length = int(column.char_length or 0)
        return f"VARCHAR({length})" if 0 < length <= 16_383 else "LONGTEXT"
    if data_type in {"character", "char"}:
        length = min(max(int(column.char_length or 1), 1), 255)
        return f"CHAR({length})"
    if data_type == "uuid":
        return "CHAR(36)"
    if data_type in {"json", "jsonb"}:
        return "JSON"
    if data_type == "bytea" or udt_name == "bytea":
        return "LONGBLOB"
    return "LONGTEXT"


def _mysql_identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"不安全或不支持的 MySQL 标识符：{value!r}")
    return f"`{value}`"


def _mapping_paths(dataset_id: str, target_key: str) -> list[Path]:
    dataset = config.DATASETS.get(dataset_id.upper())
    if not dataset:
        raise ValueError(f"数据集不存在：{dataset_id}")
    database = dataset["databases"].get(target_key)
    if not database:
        raise ValueError(f"数据集 {dataset_id} 不存在目标源：{target_key}")
    paths = [Path(item) for item in database.get("mappings", [])]
    existing = [path for path in paths if path.is_file()]
    if not existing:
        raise ValueError(f"目标源 {target_key} 没有可用的 R2RML Mapping")
    return existing


def _postgres_relation_catalog(connection) -> list[PostgresRelation]:
    """Return queryable user relations without relying on identifier casing."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT namespace.nspname, relation.relname "
            "FROM pg_catalog.pg_class AS relation "
            "JOIN pg_catalog.pg_namespace AS namespace "
            "ON namespace.oid = relation.relnamespace "
            "WHERE relation.relkind IN ('r', 'p', 'v', 'f') "
            "AND namespace.nspname <> 'information_schema' "
            "AND namespace.nspname NOT LIKE 'pg\\_%' ESCAPE '\\' "
            "ORDER BY namespace.nspname, relation.relname"
        )
        return [PostgresRelation(schema=row[0], table=row[1]) for row in cursor.fetchall()]


def _relation_in_schema(
    relations: Sequence[PostgresRelation],
    schema: str,
    requested_table: str,
) -> PostgresRelation | None:
    """Resolve one table, preferring an exact name over a unique casefold match."""
    candidates = [
        relation
        for relation in relations
        if relation.schema == schema
        and relation.table.casefold() == requested_table.casefold()
    ]
    exact = [relation for relation in candidates if relation.table == requested_table]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        names = ", ".join(sorted(repr(item.table) for item in candidates))
        raise RuntimeError(
            f"PostgreSQL Schema {schema!r} 中，Mapping 表 {requested_table!r} "
            f"存在多个仅大小写不同的候选：{names}"
        )
    return None


def resolve_postgres_relations(
    connection,
    requested_tables: Sequence[str],
    preferred_schema: str,
) -> dict[str, PostgresRelation]:
    """Resolve Mapping tables to one complete physical PostgreSQL schema.

    ``--source-schema`` is treated as the preferred schema.  PostgreSQL folds
    unquoted identifiers to lower case, while R2RML authored for MySQL often
    preserves mixed case.  We therefore prefer exact names and otherwise
    accept a *unique* case-insensitive match.  If the preferred schema does not
    contain the whole Mapping shard, a unique schema that does is selected.
    Multiple complete schemas or case variants are rejected instead of
    silently copying from an arbitrary source.
    """
    requested = list(dict.fromkeys(str(item) for item in requested_tables))
    if not requested:
        raise RuntimeError("没有需要解析的 PostgreSQL 表")

    relations = _postgres_relation_catalog(connection)
    if not relations:
        raise RuntimeError("PostgreSQL 中没有可读取的用户表或视图")

    schemas = sorted({relation.schema for relation in relations}, key=str.casefold)
    complete: dict[str, dict[str, PostgresRelation]] = {}
    ambiguous_errors: dict[str, str] = {}
    for schema in schemas:
        resolved: dict[str, PostgresRelation] = {}
        try:
            for table in requested:
                relation = _relation_in_schema(relations, schema, table)
                if relation is None:
                    break
                resolved[table] = relation
        except RuntimeError as exc:
            ambiguous_errors[schema] = str(exc)
            continue
        if len(resolved) == len(requested):
            complete[schema] = resolved

    # An exact preferred schema is authoritative when it contains the complete
    # shard.  Otherwise allow a unique case-insensitive spelling of it.
    if preferred_schema in complete:
        return complete[preferred_schema]
    preferred_matches = [
        schema
        for schema in complete
        if schema.casefold() == preferred_schema.casefold()
    ]
    if len(preferred_matches) == 1:
        return complete[preferred_matches[0]]
    if len(preferred_matches) > 1:
        raise RuntimeError(
            f"PostgreSQL Schema {preferred_schema!r} 有多个仅大小写不同且完整的候选："
            + ", ".join(repr(item) for item in preferred_matches)
        )

    if len(complete) == 1:
        return next(iter(complete.values()))
    if len(complete) > 1:
        raise RuntimeError(
            f"PostgreSQL Schema {preferred_schema!r} 不包含全部 Mapping 表，"
            "且发现多个完整候选 Schema："
            + ", ".join(repr(item) for item in complete)
            + "。请用 --source-schema 明确选择。"
        )

    if ambiguous_errors:
        raise RuntimeError(next(iter(ambiguous_errors.values())))

    coverage: list[str] = []
    for schema in schemas:
        present = sorted(
            {
                requested_table
                for requested_table in requested
                if any(
                    relation.schema == schema
                    and relation.table.casefold() == requested_table.casefold()
                    for relation in relations
                )
            },
            key=str.casefold,
        )
        if present:
            coverage.append(f"{schema}: {', '.join(present)}")
    detail = "; ".join(coverage) if coverage else "未发现任何同名候选"
    raise RuntimeError(
        "PostgreSQL 中没有单一 Schema 同时包含全部 Mapping 表。"
        f"当前发现：{detail}"
    )


def _postgres_columns(connection, schema: str, table: str) -> list[Column]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name, data_type, udt_name, is_nullable, "
            "character_maximum_length, numeric_precision, numeric_scale "
            "FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position",
            (schema, table),
        )
        return [
            Column(
                name=row[0],
                data_type=row[1],
                udt_name=row[2],
                nullable=row[3] == "YES",
                char_length=row[4],
                numeric_precision=row[5],
                numeric_scale=row[6],
            )
            for row in cursor.fetchall()
        ]


def _postgres_row_count(connection, schema: str, table: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            pg_sql.SQL("SELECT count(*) FROM {}.{}").format(
                pg_sql.Identifier(schema),
                pg_sql.Identifier(table),
            )
        )
        return int(cursor.fetchone()[0])


def _normalise_value(value):
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, Decimal):
        return value
    if value is None or isinstance(value, (str, bytes, bool, int, float)):
        return value
    return str(value)


def _postgres_batches(
    connection,
    schema: str,
    table: str,
    batch_size: int,
) -> Iterator[list[tuple]]:
    cursor_identity = f"{schema}.{table}"
    cursor_name = "fqma_sync_" + hashlib.sha1(
        cursor_identity.encode("utf-8")
    ).hexdigest()[:12]
    with connection.cursor(name=cursor_name) as cursor:
        cursor.itersize = batch_size
        cursor.execute(
            pg_sql.SQL("SELECT * FROM {}.{}").format(
                pg_sql.Identifier(schema),
                pg_sql.Identifier(table),
            )
        )
        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                return
            yield [tuple(_normalise_value(value) for value in row) for row in rows]


def _shadow_names(table: str) -> tuple[str, str]:
    digest = hashlib.sha1(table.encode("utf-8")).hexdigest()[:12]
    return f"fqma_new_{digest}", f"fqma_old_{digest}"


def sync_table(
    pg_connection,
    mysql_connection,
    schema: str,
    table: str,
    *,
    source_table: str | None = None,
    batch_size: int,
) -> int:
    """Load and atomically replace one MySQL table; return the copied row count."""
    physical_table = source_table or table
    columns = _postgres_columns(pg_connection, schema, physical_table)
    if not columns:
        raise RuntimeError(
            f"PostgreSQL {schema}.{physical_table} 不存在或不可读，"
            f"但目标 Mapping 依赖表 {table}"
        )

    target = _mysql_identifier(table)
    staging_name, backup_name = _shadow_names(table)
    staging = _mysql_identifier(staging_name)
    backup = _mysql_identifier(backup_name)
    definitions = ", ".join(
        f"{_mysql_identifier(column.name)} {mysql_type(column)}"
        f" {'NULL' if column.nullable else 'NOT NULL'}"
        for column in columns
    )
    insert_columns = ", ".join(_mysql_identifier(column.name) for column in columns)
    placeholders = ", ".join(["%s"] * len(columns))

    with mysql_connection.cursor() as cursor:
        cursor.execute(f"DROP TABLE IF EXISTS {staging}")
        cursor.execute(
            f"CREATE TABLE {staging} ({definitions}) "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
    mysql_connection.commit()

    copied = 0
    try:
        for rows in _postgres_batches(
            pg_connection,
            schema,
            physical_table,
            batch_size,
        ):
            with mysql_connection.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO {staging} ({insert_columns}) VALUES ({placeholders})",
                    rows,
                )
            mysql_connection.commit()
            copied += len(rows)

        with mysql_connection.cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*) AS row_count FROM " + staging
            )
            staged_count = int(cursor.fetchone()["row_count"])
            if staged_count != copied:
                raise RuntimeError(
                    f"{table} 行数校验失败：写入 {copied}，影子表 {staged_count}"
                )
            cursor.execute(f"DROP TABLE IF EXISTS {backup}")
            cursor.execute(
                "SELECT COUNT(*) AS table_count FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = %s",
                (table,),
            )
            exists = int(cursor.fetchone()["table_count"]) > 0
            if exists:
                cursor.execute(
                    f"RENAME TABLE {target} TO {backup}, {staging} TO {target}"
                )
                cursor.execute(f"DROP TABLE {backup}")
            else:
                cursor.execute(f"RENAME TABLE {staging} TO {target}")
        mysql_connection.commit()
        return copied
    except Exception:
        mysql_connection.rollback()
        with mysql_connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {staging}")
        mysql_connection.commit()
        raise


def _connect_postgresql(connection_info: dict):
    return psycopg2.connect(
        host=connection_info["host"],
        port=connection_info["port"],
        user=connection_info["user"],
        password=connection_info["password"],
        database=connection_info["database"],
        connect_timeout=config.ADMIN_DB_CONNECT_TIMEOUT_SECONDS,
        options=(
            "-c statement_timeout="
            f"{max(config.DB_QUERY_TIMEOUT_SECONDS, 300) * 1000:g}"
        ),
    )


def _connect_mysql_server(connection_info: dict):
    return pymysql.connect(
        host=connection_info["host"],
        port=connection_info["port"],
        user=connection_info["user"],
        password=connection_info["password"],
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=config.ADMIN_DB_CONNECT_TIMEOUT_SECONDS,
        read_timeout=max(int(config.DB_QUERY_TIMEOUT_SECONDS), 300),
        write_timeout=max(int(config.DB_QUERY_TIMEOUT_SECONDS), 300),
    )


def _select_mysql_database(connection, database: str) -> None:
    quoted = _mysql_identifier(database)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) AS database_count FROM information_schema.schemata "
            "WHERE BINARY schema_name = BINARY %s",
            (database,),
        )
        exists = int(cursor.fetchone()["database_count"]) > 0
        if not exists:
            try:
                cursor.execute(
                    f"CREATE DATABASE {quoted} "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            except pymysql.MySQLError as exc:
                raise RuntimeError(
                    f"MySQL 缺少数据库 {database}，且当前账号无法创建。"
                    "首次初始化需要 CREATE 权限；建库后同步还需要 "
                    "CREATE/INSERT/SELECT/DROP/ALTER 表权限。"
                ) from exc
        cursor.execute(f"USE {quoted}")
    connection.commit()


def run_sync(
    dataset_id: str,
    source_key: str,
    target_key: str,
    *,
    source_schema: str,
    batch_size: int,
    dry_run: bool,
) -> dict[str, int]:
    dataset_key = dataset_id.upper()
    source_schema = str(source_schema or "").strip()
    if not source_schema:
        raise ValueError("--source-schema 不能为空")
    source = config.get_dataset_database_connection(dataset_key, source_key)
    target = config.get_dataset_database_connection(dataset_key, target_key)
    if source["engine"] != "PostgreSQL":
        raise ValueError("--source 必须是 PostgreSQL 数据源")
    if target["engine"] != "MySQL":
        raise ValueError("--target 必须是 MySQL 数据源")

    mapping_paths = _mapping_paths(dataset_key, target_key)
    references = mapping_table_references(mapping_paths)
    foreign_qualifiers = sorted(
        {
            qualifier
            for qualifier, _table in references
            if qualifier and qualifier.casefold() != target["database"].casefold()
        },
        key=str.casefold,
    )
    if foreign_qualifiers:
        raise RuntimeError(
            "目标 Mapping 同时引用了其他 MySQL Schema："
            f"{', '.join(foreign_qualifiers)}。"
            "单个目标分片不能静默跨 Schema 同步，请分别登记数据源后执行。"
        )
    tables = sorted(
        {table for _qualifier, table in references},
        key=lambda item: (item.casefold(), item),
    )
    if not tables:
        raise RuntimeError("目标 Mapping 没有声明任何可同步的物理表")

    print(f"数据集：{dataset_key}")
    print(f"权威源：{source_key} / PostgreSQL / {source['database']}")
    print(f"PostgreSQL Schema：{source_schema}")
    print(f"目标分片：{target_key} / MySQL / {target['database']}")
    print(f"R2RML 需求表：{', '.join(tables)}")

    pg_connection = _connect_postgresql(source)
    try:
        resolved_relations = resolve_postgres_relations(
            pg_connection,
            tables,
            source_schema,
        )
        selected_schemas = {item.schema for item in resolved_relations.values()}
        if len(selected_schemas) != 1:
            # The resolver promises one coherent shard.  Keep this assertion as
            # a fail-closed guard if its implementation changes in the future.
            raise RuntimeError("PostgreSQL Mapping 表未解析到单一 Schema")
        selected_schema = next(iter(selected_schemas))
        if selected_schema != source_schema:
            print(
                f"PostgreSQL Schema 自动解析：{source_schema} -> "
                f"{selected_schema}"
            )
        source_counts = {
            table: _postgres_row_count(
                pg_connection,
                resolved_relations[table].schema,
                resolved_relations[table].table,
            )
            for table in tables
        }
        for table, count in source_counts.items():
            relation = resolved_relations[table]
            physical = f"{relation.schema}.{relation.table}"
            target_name = f"{target['database']}.{table}"
            print(f"  - {physical} -> {target_name}: {count} 行")
        if dry_run:
            print("只读检查完成：未创建或修改 MySQL 数据库。")
            return source_counts

        mysql_connection = _connect_mysql_server(target)
        try:
            _select_mysql_database(mysql_connection, target["database"])
            copied_counts: dict[str, int] = {}
            for table in tables:
                copied = sync_table(
                    pg_connection,
                    mysql_connection,
                    resolved_relations[table].schema,
                    table,
                    source_table=resolved_relations[table].table,
                    batch_size=batch_size,
                )
                expected = source_counts[table]
                if copied != expected:
                    raise RuntimeError(
                        f"{table} 同步行数不一致：PostgreSQL={expected}, MySQL={copied}"
                    )
                copied_counts[table] = copied
                print(f"  ✓ {table}: {copied} 行")
            print(
                f"同步完成：MySQL {target['database']} 已具备 "
                f"{len(copied_counts)} 张 Mapping 所需表。"
            )
            return copied_counts
        finally:
            mysql_connection.close()
    finally:
        pg_connection.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="按目标 R2RML 将 PostgreSQL 表幂等同步到 MySQL",
    )
    parser.add_argument("--dataset", default="RODI", help="dataset.json 的数据集 ID")
    parser.add_argument("--source", default="postgresql", help="PostgreSQL source_key")
    parser.add_argument("--target", default="mysql_main", help="MySQL source_key")
    parser.add_argument(
        "--source-schema",
        default="public",
        help="PostgreSQL 权威表所在 Schema（默认 public）",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1000,
        help="每批写入行数（默认 1000）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅校验源库、Mapping 与行数，不连接或修改 MySQL",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not 1 <= args.batch_size <= 10_000:
        raise SystemExit("--batch-size 必须在 1 到 10000 之间")
    try:
        run_sync(
            args.dataset,
            args.source,
            args.target,
            source_schema=args.source_schema,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"同步失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
