#!/usr/bin/env python3
"""Bootstrap a Mapping-backed MySQL shard from a pinned PostgreSQL dump.

The target tables are always derived from the source's active R2RML.  Dataset
manifests may additionally describe schema-level materialisations when the
physical MySQL shard intentionally denormalises an upstream benchmark schema.
No query text, benchmark answer, or result row is embedded in this loader.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from decimal import Decimal
import hashlib
from http.client import IncompleteRead
import json
from pathlib import Path
import re
import sys
import time
from typing import Iterable, Sequence
from urllib.error import URLError
from urllib.request import Request, urlopen


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fqma_engine import config
from scripts.sync_postgresql_to_mysql import (
    Column,
    _connect_mysql_server,
    _mapping_paths,
    _mysql_identifier,
    _select_mysql_database,
    _shadow_names,
    mapping_table_references,
    mysql_type,
)


_CREATE_TABLE = re.compile(
    r'^CREATE\s+TABLE\s+(?P<table>"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)\s*\($',
    flags=re.IGNORECASE,
)
_COPY_TABLE = re.compile(
    r'^COPY\s+(?P<table>"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)\s*'
    r'\((?P<columns>.*)\)\s+FROM\s+stdin;$',
    flags=re.IGNORECASE,
)
_COLUMN_START = re.compile(
    r'^(?P<name>"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*)\s+(?P<body>.+)$'
)
_CHARACTER_TYPE = re.compile(
    r"^(?:character\s+varying|varchar)\s*\((?P<length>\d+)\)",
    flags=re.IGNORECASE,
)
_CHAR_TYPE = re.compile(
    r"^(?:character|char)\s*\((?P<length>\d+)\)",
    flags=re.IGNORECASE,
)
_NUMERIC_TYPE = re.compile(
    r"^(?:numeric|decimal)\s*\(\s*(?P<precision>\d+)\s*,\s*(?P<scale>\d+)\s*\)",
    flags=re.IGNORECASE,
)
_SOURCE_COLUMN = re.compile(
    r"^(?P<alias>[A-Za-z_][A-Za-z0-9_$]*)\.(?P<column>[A-Za-z_][A-Za-z0-9_$]*)$"
)


@dataclass(frozen=True)
class DumpTable:
    name: str
    columns: tuple[Column, ...]
    rows: tuple[tuple[object, ...], ...]


def _unquote(value: str) -> str:
    value = str(value).strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('""', '"')
    return value


def _split_identifiers(value: str) -> list[str]:
    """Split the simple identifier list used by PostgreSQL COPY headers."""
    result: list[str] = []
    current: list[str] = []
    quoted = False
    for character in value:
        if character == '"':
            quoted = not quoted
            current.append(character)
        elif character == "," and not quoted:
            result.append(_unquote("".join(current)))
            current = []
        else:
            current.append(character)
    result.append(_unquote("".join(current)))
    return [item for item in result if item]


def _column_from_definition(name: str, definition: str) -> Column:
    raw = definition.strip().rstrip(",").strip()
    lowered = raw.casefold()
    nullable = "not null" not in lowered

    character = _CHARACTER_TYPE.match(raw)
    if character:
        return Column(
            name=name,
            data_type="character varying",
            udt_name="varchar",
            nullable=nullable,
            char_length=int(character.group("length")),
        )
    fixed_character = _CHAR_TYPE.match(raw)
    if fixed_character:
        return Column(
            name=name,
            data_type="character",
            udt_name="bpchar",
            nullable=nullable,
            char_length=int(fixed_character.group("length")),
        )
    numeric = _NUMERIC_TYPE.match(raw)
    if numeric:
        return Column(
            name=name,
            data_type="numeric",
            udt_name="numeric",
            nullable=nullable,
            numeric_precision=int(numeric.group("precision")),
            numeric_scale=int(numeric.group("scale")),
        )

    type_prefixes = (
        ("double precision", "double precision", "float8"),
        ("timestamp with time zone", "timestamp with time zone", "timestamptz"),
        ("timestamp without time zone", "timestamp without time zone", "timestamp"),
        ("time with time zone", "time with time zone", "timetz"),
        ("time without time zone", "time without time zone", "time"),
        ("smallint", "smallint", "int2"),
        ("bigint", "bigint", "int8"),
        ("integer", "integer", "int4"),
        ("boolean", "boolean", "bool"),
        ("real", "real", "float4"),
        ("date", "date", "date"),
        ("text", "text", "text"),
        ("jsonb", "jsonb", "jsonb"),
        ("json", "json", "json"),
        ("uuid", "uuid", "uuid"),
        ("bytea", "bytea", "bytea"),
    )
    for prefix, data_type, udt_name in type_prefixes:
        if lowered.startswith(prefix):
            return Column(name, data_type, udt_name, nullable)
    raise ValueError(f"不支持的 PostgreSQL dump 列类型：{name} {raw}")


def _decode_copy_field(value: str) -> str | None:
    if value == r"\N":
        return None
    result: list[str] = []
    index = 0
    escapes = {
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "v": "\v",
        "\\": "\\",
    }
    while index < len(value):
        character = value[index]
        if character != "\\" or index + 1 >= len(value):
            result.append(character)
            index += 1
            continue
        following = value[index + 1]
        if following in escapes:
            result.append(escapes[following])
            index += 2
            continue
        if following == "x":
            match = re.match(r"[0-9A-Fa-f]{1,2}", value[index + 2 :])
            if match:
                result.append(chr(int(match.group(0), 16)))
                index += 2 + len(match.group(0))
                continue
        if following in "01234567":
            match = re.match(r"[0-7]{1,3}", value[index + 1 :])
            if match:
                result.append(chr(int(match.group(0), 8)))
                index += 1 + len(match.group(0))
                continue
        # PostgreSQL treats a backslash before an unknown character as quoting
        # that character.  Preserve the data character rather than the slash.
        result.append(following)
        index += 2
    return "".join(result)


def _typed_value(value: str | None, column: Column) -> object:
    if value is None:
        return None
    data_type = column.data_type.casefold()
    if data_type in {"smallint", "integer", "bigint"}:
        return int(value)
    if data_type in {"numeric", "decimal"}:
        return Decimal(value)
    if data_type == "real" or data_type == "double precision":
        return float(value)
    if data_type == "boolean":
        if value.casefold() in {"t", "true", "1"}:
            return True
        if value.casefold() in {"f", "false", "0"}:
            return False
        raise ValueError(f"无法解析 PostgreSQL boolean：{value!r}")
    return value


def parse_postgresql_plain_dump(
    content: bytes | str,
    required_tables: Iterable[str],
) -> dict[str, DumpTable]:
    """Parse selected CREATE TABLE/COPY sections from a plain pg_dump file."""
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    required = list(dict.fromkeys(str(item) for item in required_tables))
    required_by_fold = {item.casefold(): item for item in required}
    if len(required_by_fold) != len(required):
        raise ValueError("所需源表存在仅大小写不同的歧义")

    definitions: dict[str, list[Column]] = {}
    copy_columns: dict[str, list[str]] = {}
    raw_rows: dict[str, list[list[str | None]]] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        create = _CREATE_TABLE.match(line)
        if create:
            physical_name = _unquote(create.group("table"))
            requested_name = required_by_fold.get(physical_name.casefold())
            index += 1
            parsed_columns: list[Column] = []
            while index < len(lines) and lines[index].strip() != ");":
                definition = lines[index].strip()
                if requested_name and definition and not definition.casefold().startswith(
                    ("constraint ", "primary key", "unique ", "foreign key", "check ")
                ):
                    column_match = _COLUMN_START.match(definition)
                    if not column_match:
                        raise ValueError(
                            f"无法解析 {physical_name} 的列定义：{definition}"
                        )
                    parsed_columns.append(
                        _column_from_definition(
                            _unquote(column_match.group("name")),
                            column_match.group("body"),
                        )
                    )
                index += 1
            if requested_name:
                if requested_name in definitions:
                    raise ValueError(f"dump 中重复定义表：{physical_name}")
                definitions[requested_name] = parsed_columns
            index += 1
            continue

        copy = _COPY_TABLE.match(line)
        if copy:
            physical_name = _unquote(copy.group("table"))
            requested_name = required_by_fold.get(physical_name.casefold())
            index += 1
            rows: list[list[str | None]] = []
            while index < len(lines) and lines[index] != r"\.":
                if requested_name:
                    rows.append(
                        [_decode_copy_field(value) for value in lines[index].split("\t")]
                    )
                index += 1
            if index >= len(lines):
                raise ValueError(f"表 {physical_name} 的 COPY 数据未正常结束")
            if requested_name:
                if requested_name in raw_rows:
                    raise ValueError(f"dump 中重复 COPY 表：{physical_name}")
                copy_columns[requested_name] = _split_identifiers(copy.group("columns"))
                raw_rows[requested_name] = rows
            index += 1
            continue
        index += 1

    result: dict[str, DumpTable] = {}
    for table in required:
        columns = definitions.get(table)
        rows = raw_rows.get(table)
        declared_copy_columns = copy_columns.get(table)
        if columns is None or rows is None or declared_copy_columns is None:
            raise RuntimeError(f"官方 dump 缺少 Mapping 依赖的源表：{table}")
        column_by_name = {column.name: column for column in columns}
        if set(declared_copy_columns) != set(column_by_name):
            raise RuntimeError(
                f"dump 表 {table} 的 CREATE/COPY 列不一致："
                f"CREATE={list(column_by_name)}，COPY={declared_copy_columns}"
            )
        typed_rows: list[tuple[object, ...]] = []
        for row_number, row in enumerate(rows, start=1):
            if len(row) != len(declared_copy_columns):
                raise RuntimeError(
                    f"dump 表 {table} 第 {row_number} 行列数错误："
                    f"期望 {len(declared_copy_columns)}，实际 {len(row)}"
                )
            by_name = dict(zip(declared_copy_columns, row))
            typed_rows.append(
                tuple(_typed_value(by_name[column.name], column) for column in columns)
            )
        result[table] = DumpTable(table, tuple(columns), tuple(typed_rows))
    return result


def _source_reference(value: str) -> tuple[str, str]:
    match = _SOURCE_COLUMN.fullmatch(str(value or "").strip())
    if not match:
        raise ValueError(f"物化列 source 必须使用 alias.column：{value!r}")
    return match.group("alias"), match.group("column")


def materialize_table(
    target_name: str,
    source_tables: dict[str, DumpTable],
    recipe: dict | None,
) -> DumpTable:
    """Build one target table from direct source data or a structured join."""
    if not recipe:
        source = source_tables.get(target_name)
        if source is None:
            raise RuntimeError(f"dump 缺少直接物化源表：{target_name}")
        return DumpTable(target_name, source.columns, source.rows)

    base = recipe.get("base") or {}
    base_table_name = str(base.get("table", "")).strip()
    base_alias = str(base.get("alias", "")).strip()
    if not base_table_name or not base_alias:
        raise ValueError(f"{target_name} 物化规则缺少 base.table/base.alias")
    base_table = source_tables.get(base_table_name)
    if base_table is None:
        raise RuntimeError(f"{target_name} 物化源表不存在：{base_table_name}")

    source_columns: dict[tuple[str, str], tuple[Column, bool]] = {
        (base_alias, column.name): (column, False) for column in base_table.columns
    }
    base_rows = [dict(zip((column.name for column in base_table.columns), row)) for row in base_table.rows]
    contexts: list[dict[str, dict[str, object] | None]] = [
        {base_alias: row} for row in base_rows
    ]

    aliases = {base_alias}
    for join in recipe.get("joins", []):
        join_type = str(join.get("type", "left")).strip().casefold()
        if join_type != "left":
            raise ValueError(f"{target_name} 目前只允许确定性的 left join")
        table_name = str(join.get("table", "")).strip()
        alias = str(join.get("alias", "")).strip()
        base_column = str(join.get("base_column", "")).strip()
        foreign_column = str(join.get("foreign_column", "")).strip()
        if not all((table_name, alias, base_column, foreign_column)):
            raise ValueError(f"{target_name} join 规则字段不完整")
        if alias in aliases:
            raise ValueError(f"{target_name} 物化 alias 重复：{alias}")
        aliases.add(alias)
        joined_table = source_tables.get(table_name)
        if joined_table is None:
            raise RuntimeError(f"{target_name} join 源表不存在：{table_name}")
        joined_columns = {column.name: column for column in joined_table.columns}
        if foreign_column not in joined_columns:
            raise ValueError(f"{table_name} 不存在 join 列 {foreign_column}")
        if base_column not in {column.name for column in base_table.columns}:
            raise ValueError(f"{base_table_name} 不存在 join 列 {base_column}")
        index: dict[object, dict[str, object]] = {}
        for row in joined_table.rows:
            row_dict = dict(zip(joined_columns, row))
            key = row_dict[foreign_column]
            if key in index:
                raise RuntimeError(
                    f"{target_name} join 源 {table_name}.{foreign_column} 不是唯一键"
                )
            index[key] = row_dict
        for column in joined_table.columns:
            source_columns[(alias, column.name)] = (column, True)
        for context in contexts:
            base_row = context[base_alias]
            assert base_row is not None
            context[alias] = index.get(base_row[base_column])

    target_columns: list[Column] = []
    references: list[tuple[str, str]] = []
    for output in recipe.get("columns", []):
        output_name = str(output.get("name", "")).strip()
        reference = _source_reference(output.get("source", ""))
        if not output_name or reference not in source_columns:
            raise ValueError(
                f"{target_name} 物化列无效：name={output_name!r}, source={reference}"
            )
        source_column, forced_nullable = source_columns[reference]
        target_columns.append(
            Column(
                name=output_name,
                data_type=source_column.data_type,
                udt_name=source_column.udt_name,
                nullable=source_column.nullable or forced_nullable,
                char_length=source_column.char_length,
                numeric_precision=source_column.numeric_precision,
                numeric_scale=source_column.numeric_scale,
            )
        )
        references.append(reference)
    if not target_columns:
        raise ValueError(f"{target_name} 物化规则没有 columns")
    if len({column.name for column in target_columns}) != len(target_columns):
        raise ValueError(f"{target_name} 物化目标列重复")

    target_rows: list[tuple[object, ...]] = []
    for context in contexts:
        values: list[object] = []
        for alias, column in references:
            source_row = context.get(alias)
            values.append(None if source_row is None else source_row[column])
        target_rows.append(tuple(values))
    return DumpTable(target_name, tuple(target_columns), tuple(target_rows))


def _manifest_database(dataset_id: str, target_key: str) -> tuple[dict, Path]:
    dataset = config.DATASETS.get(dataset_id.upper())
    if not dataset:
        raise ValueError(f"数据集不存在：{dataset_id}")
    manifest_path = Path(dataset["root_path"]) / "dataset.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    database = manifest.get("databases", {}).get(target_key)
    if not isinstance(database, dict):
        raise ValueError(f"数据集 {dataset_id} 不存在目标源：{target_key}")
    return database, manifest_path


def _download_api_content(url: str, *, attempts: int = 4) -> bytes:
    """Download one GitHub Contents API object with bounded network retries."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        request = Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "FQMA-RODI-bootstrap/1.0",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict) or payload.get("encoding") != "base64":
                raise RuntimeError("上游 API 未返回 base64 文件内容")
            return base64.b64decode(str(payload["content"]), validate=False)
        except (IncompleteRead, URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < attempts:
                time.sleep(min(2 ** (attempt - 1), 4))
                continue
        except Exception as exc:
            raise RuntimeError("无法下载或解码上游 dump 内容") from exc
    raise RuntimeError(f"上游 dump 下载在 {attempts} 次尝试后仍失败：{last_error}")


def load_pinned_dump(
    spec: dict,
    *,
    dump_file: str | Path | None = None,
) -> bytes:
    expected_sha = str(spec.get("sha256", "")).strip().casefold()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError("bootstrap_dump.sha256 必须是完整 SHA-256")
    if dump_file:
        content = Path(dump_file).expanduser().read_bytes()
    else:
        url = str(spec.get("api_url", "")).strip()
        if not url.startswith("https://api.github.com/"):
            raise ValueError("bootstrap_dump.api_url 必须使用 GitHub HTTPS API")
        content = _download_api_content(url)
    observed_sha = hashlib.sha256(content).hexdigest()
    if observed_sha != expected_sha:
        raise RuntimeError(
            "上游 dump 完整性校验失败："
            f"期望 {expected_sha}，实际 {observed_sha}"
        )
    return content


def _source_tables_for_targets(
    targets: Sequence[str],
    materializations: dict,
) -> list[str]:
    required: set[str] = set()
    for target in targets:
        recipe = materializations.get(target)
        if not recipe:
            required.add(target)
            continue
        base = recipe.get("base") or {}
        required.add(str(base.get("table", "")).strip())
        for join in recipe.get("joins", []):
            required.add(str(join.get("table", "")).strip())
    required.discard("")
    return sorted(required, key=lambda item: (item.casefold(), item))


def _insert_dump_table(
    mysql_connection,
    table: DumpTable,
    *,
    batch_size: int,
) -> int:
    target = _mysql_identifier(table.name)
    staging_name, backup_name = _shadow_names(table.name)
    staging = _mysql_identifier(staging_name)
    backup = _mysql_identifier(backup_name)
    definitions = ", ".join(
        f"{_mysql_identifier(column.name)} {mysql_type(column)}"
        f" {'NULL' if column.nullable else 'NOT NULL'}"
        for column in table.columns
    )
    insert_columns = ", ".join(_mysql_identifier(column.name) for column in table.columns)
    placeholders = ", ".join(["%s"] * len(table.columns))

    with mysql_connection.cursor() as cursor:
        cursor.execute(f"DROP TABLE IF EXISTS {staging}")
        cursor.execute(
            f"CREATE TABLE {staging} ({definitions}) "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
    mysql_connection.commit()

    try:
        for start in range(0, len(table.rows), batch_size):
            with mysql_connection.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO {staging} ({insert_columns}) VALUES ({placeholders})",
                    table.rows[start : start + batch_size],
                )
            mysql_connection.commit()
        with mysql_connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) AS row_count FROM " + staging)
            staged_count = int(cursor.fetchone()["row_count"])
            if staged_count != len(table.rows):
                raise RuntimeError(
                    f"{table.name} 行数校验失败：源 {len(table.rows)}，"
                    f"影子表 {staged_count}"
                )
            cursor.execute(f"DROP TABLE IF EXISTS {backup}")
            cursor.execute(
                "SELECT COUNT(*) AS table_count FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = %s",
                (table.name,),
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
        return staged_count
    except Exception:
        mysql_connection.rollback()
        with mysql_connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {staging}")
        mysql_connection.commit()
        raise


def run_bootstrap(
    dataset_id: str,
    target_key: str,
    *,
    batch_size: int,
    dry_run: bool,
    dump_file: str | Path | None = None,
) -> dict[str, int]:
    dataset_key = dataset_id.upper()
    target = config.get_dataset_database_connection(dataset_key, target_key)
    if target["engine"] != "MySQL":
        raise ValueError("--target 必须是 MySQL 数据源")
    manifest_database, _manifest_path = _manifest_database(dataset_key, target_key)
    spec = manifest_database.get("bootstrap_dump")
    if not isinstance(spec, dict):
        raise RuntimeError(f"目标源 {target_key} 未声明 bootstrap_dump")
    if str(spec.get("format", "")).strip() != "postgresql_plain_dump":
        raise ValueError("当前只支持 postgresql_plain_dump")

    references = mapping_table_references(_mapping_paths(dataset_key, target_key))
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
            + ", ".join(foreign_qualifiers)
        )
    targets = sorted(
        {table for _qualifier, table in references},
        key=lambda item: (item.casefold(), item),
    )
    if not targets:
        raise RuntimeError("目标 Mapping 没有声明任何可引导的物理表")

    materializations = spec.get("materializations") or {}
    if not isinstance(materializations, dict):
        raise ValueError("bootstrap_dump.materializations 必须是对象")
    source_tables = _source_tables_for_targets(targets, materializations)
    content = load_pinned_dump(spec, dump_file=dump_file)
    parsed = parse_postgresql_plain_dump(content, source_tables)
    materialized = {
        target_name: materialize_table(
            target_name,
            parsed,
            materializations.get(target_name),
        )
        for target_name in targets
    }

    print(f"数据集：{dataset_key}")
    print(f"目标分片：{target_key} / MySQL / {target['database']}")
    print(f"引导数据：{spec.get('source_name', '未命名来源')}")
    print(f"固定 SHA-256：{spec['sha256']}")
    print(f"许可：{spec.get('license', '未声明')} · {spec.get('license_url', '')}")
    print(f"R2RML 需求表：{', '.join(targets)}")
    counts = {name: len(table.rows) for name, table in materialized.items()}
    for name, count in counts.items():
        print(f"  - {name}: {count} 行，{len(materialized[name].columns)} 列")
    if dry_run:
        print("只读检查完成：未连接或修改 MySQL 数据库。")
        return counts

    mysql_connection = _connect_mysql_server(target)
    try:
        _select_mysql_database(mysql_connection, target["database"])
        copied: dict[str, int] = {}
        for name in targets:
            copied[name] = _insert_dump_table(
                mysql_connection,
                materialized[name],
                batch_size=batch_size,
            )
            print(f"  ✓ {name}: {copied[name]} 行")
        print(
            f"引导完成：MySQL {target['database']} 已具备 "
            f"{len(copied)} 张当前 Mapping 所需表。"
        )
        return copied
    finally:
        mysql_connection.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="按当前 R2RML 从固定来源 dump 引导 MySQL 分片",
    )
    parser.add_argument("--dataset", required=True, help="dataset.json 的数据集 ID")
    parser.add_argument("--target", required=True, help="MySQL source_key")
    parser.add_argument(
        "--dump-file",
        help="可选的本地 dump；省略时下载 manifest 中固定版本并校验 SHA-256",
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
        help="只校验来源、物化规则和行数，不连接或修改 MySQL",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not 1 <= args.batch_size <= 10_000:
        raise SystemExit("--batch-size 必须在 1 到 10000 之间")
    try:
        run_bootstrap(
            args.dataset,
            args.target,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            dump_file=args.dump_file,
        )
    except Exception as exc:
        print(f"引导失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
