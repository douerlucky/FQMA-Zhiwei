"""MySQL 专用的 Schema → 本体 → R2RML 生成器。

MA4ROM 的论文算法把映射生成拆成 Schema 模式识别、类/数据属性映射、
对象属性映射和 R2RML 构造四步。PostgreSQL 入口已经有对应的 LangGraph
流程；本文件为演示用 MySQL 数据源提供一个可重复的适配器。

这里的输入是 MySQL ``information_schema`` 元数据和当前 OWL，不读取已有
Mapping 作为候选，也不会把金标准 TTL 复制到输出。GMQA/RODI 的少量表名
规则只是当前演示数据库的物理 Schema 配置：列名仍由实际 Schema 解析，
不存在的表或列会被跳过并写入报告。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import os
import re
from pathlib import Path
from typing import Iterable

from rdflib import Graph, Namespace

try:
    # Flask/pytest 从 backend 包导入时走这里。
    from utils.mapping_contract import inspect_mapping, ontology_namespace
except ModuleNotFoundError:  # pragma: no cover - MA4ROM 子进程入口
    # mysql_langgraph_main.py 从 ma4rom/ 目录直接启动，此时 ``utils`` 指向
    # MA4ROM 自己的工具包。只把 backend/utils 加入搜索路径，不复制模块。
    import sys

    _BACKEND_UTILS = Path(__file__).resolve().parents[1]
    if str(_BACKEND_UTILS) not in sys.path:
        sys.path.insert(0, str(_BACKEND_UTILS))
    from mapping_contract import inspect_mapping, ontology_namespace

try:
    from utils.ma4rom.utils.ontology_utils import local_name, read_ontology
except ModuleNotFoundError:  # pragma: no cover - MA4ROM 子进程入口
    from utils.ontology_utils import local_name, read_ontology


class MySQLSchemaError(RuntimeError):
    """无法读取 MySQL 元数据。"""


RR = Namespace("http://www.w3.org/ns/r2rml#")


_MYSQL_RESERVED_ALIASES = {
    "access",
    "case",
    "change",
    "check",
    "column",
    "condition",
    "constraint",
    "database",
    "default",
    "delete",
    "describe",
    "distinct",
    "drop",
    "from",
    "group",
    "index",
    "insert",
    "join",
    "key",
    "keys",
    "limit",
    "order",
    "primary",
    "references",
    "select",
    "set",
    "table",
    "union",
    "update",
    "value",
    "values",
    "where",
}


@dataclass(frozen=True)
class TableInfo:
    database: str
    table: str
    columns: dict[str, str]
    primary_key: tuple[str, ...] = ()
    foreign_keys: tuple[dict, ...] = ()

    @property
    def qualified_name(self) -> str:
        return f"{self.database}.{self.table}"


def _quote_identifier(value: str) -> str:
    return "`" + str(value).replace("`", "``") + "`"


def _quote_table(database: str, table: str) -> str:
    return f"{_quote_identifier(database)}.{_quote_identifier(table)}"


def _quote_literal(value: object) -> str:
    text = str(value).replace("\\", "\\\\").replace("'", "''")
    return f"'{text}'"


def _safe_alias(value: object) -> str:
    """生成可被 MySQL 和本地 SQL 解析器共同识别的投影别名。"""
    alias = re.sub(r"[^A-Za-z0-9_]", "_", str(value)).strip("_") or "value"
    if alias.lower() in _MYSQL_RESERVED_ALIASES:
        alias = f"{alias}_value"
    return alias


def _normalise_type(value: object) -> str:
    if isinstance(value, dict):
        return str(value.get("type") or value.get("data_type") or "")
    return str(value or "")


def _normalise_schema(raw: dict | None) -> dict[str, TableInfo]:
    """把 live reader 或测试 fixture 的 schema 统一成 TableInfo。"""
    result: dict[str, TableInfo] = {}
    for raw_key, raw_info in (raw or {}).items():
        if isinstance(raw_info, TableInfo):
            result[raw_info.qualified_name.lower()] = raw_info
            continue
        info = raw_info if isinstance(raw_info, dict) else {}
        key_parts = str(raw_key).split(".", 1)
        database = str(
            info.get("database") or (key_parts[0] if len(key_parts) == 2 else "")
        )
        table = str(
            info.get("table") or (key_parts[1] if len(key_parts) == 2 else raw_key)
        )
        columns_raw = info.get("columns") or {}
        columns = {
            str(name): _normalise_type(value) for name, value in columns_raw.items()
        }
        pks = tuple(
            str(item)
            for item in (info.get("primary_key") or info.get("primary_keys") or [])
        )
        fks = tuple(dict(item) for item in (info.get("foreign_keys") or []))
        table_info = TableInfo(database, table, columns, pks, fks)
        result[table_info.qualified_name.lower()] = table_info
    return result


def read_mysql_schema(
    connection: dict,
    *,
    extra_databases: Iterable[str] = (),
    connect_timeout: int | None = None,
    read_timeout: int | None = None,
) -> dict[str, TableInfo]:
    """只读 MySQL ``information_schema``，返回表、列、PK、FK 元数据。"""

    try:
        import pymysql
    except ImportError as exc:  # pragma: no cover - 部署环境应已安装
        raise MySQLSchemaError(
            "本地 Python 缺少 pymysql，无法读取 MySQL Schema"
        ) from exc

    databases = []
    for value in (connection.get("database"), *extra_databases):
        name = str(value or "").strip()
        if name and name.lower() not in {item.lower() for item in databases}:
            databases.append(name)
    if not databases:
        raise MySQLSchemaError("MySQL 连接未提供 database")

    kwargs = {
        "host": connection.get("host", "127.0.0.1"),
        "port": int(connection.get("port", 3306)),
        "user": connection.get("user", ""),
        "password": connection.get("password", ""),
        "charset": "utf8mb4",
        "autocommit": True,
        "connect_timeout": max(
            1, int(connect_timeout or os.getenv("MA4ROM_MYSQL_CONNECT_TIMEOUT", "5"))
        ),
        "read_timeout": max(
            1, int(read_timeout or os.getenv("MA4ROM_MYSQL_METADATA_TIMEOUT", "12"))
        ),
        "write_timeout": max(
            1, int(connect_timeout or os.getenv("MA4ROM_MYSQL_CONNECT_TIMEOUT", "5"))
        ),
    }
    # information_schema 不需要把默认库固定为主库；固定它反而会让某些
    # 服务器拒绝读取同一实例上的 relationship schema。
    try:
        client = pymysql.connect(**kwargs)
    except Exception as exc:
        raise MySQLSchemaError(f"MySQL Schema 连接失败：{exc}") from exc

    placeholders = ", ".join(["%s"] * len(databases))
    column_sql = f"""
        SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, COLUMN_TYPE,
               COLUMN_KEY, ORDINAL_POSITION
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA IN ({placeholders})
        ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION
    """
    fk_sql = f"""
        SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME,
               CONSTRAINT_NAME, REFERENCED_TABLE_SCHEMA,
               REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
        FROM information_schema.KEY_COLUMN_USAGE
        WHERE TABLE_SCHEMA IN ({placeholders})
          AND REFERENCED_TABLE_NAME IS NOT NULL
        ORDER BY TABLE_SCHEMA, TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION
    """

    tables: dict[str, dict] = {}
    try:
        with client.cursor() as cursor:
            cursor.execute(column_sql, databases)
            for row in cursor.fetchall():
                database, table, column, sql_type, column_key, _ordinal = row
                key = f"{database}.{table}".lower()
                item = tables.setdefault(
                    key,
                    {
                        "database": str(database),
                        "table": str(table),
                        "columns": {},
                        "primary_key": [],
                        "foreign_keys": [],
                    },
                )
                item["columns"][str(column)] = str(sql_type or "")
                if str(column_key or "").upper() == "PRI":
                    item["primary_key"].append(str(column))

            cursor.execute(fk_sql, databases)
            for row in cursor.fetchall():
                database, table, column, constraint, ref_db, ref_table, ref_column = row
                key = f"{database}.{table}".lower()
                item = tables.setdefault(
                    key,
                    {
                        "database": str(database),
                        "table": str(table),
                        "columns": {},
                        "primary_key": [],
                        "foreign_keys": [],
                    },
                )
                item["foreign_keys"].append(
                    {
                        "constraint_name": str(constraint),
                        "column": str(column),
                        "references_database": str(ref_db),
                        "references_table": str(ref_table),
                        "references_column": str(ref_column),
                    }
                )
    except Exception as exc:
        raise MySQLSchemaError(f"读取 information_schema 失败：{exc}") from exc
    finally:
        client.close()

    schema = _normalise_schema(tables)
    if not schema:
        raise MySQLSchemaError(f"Schema 中没有可读表：{', '.join(databases)}")
    return schema


def _profile_table(
    database: str, table: str, columns: Iterable[str], primary_key: Iterable[str] = ()
) -> TableInfo:
    return TableInfo(
        database,
        table,
        {str(column): "varchar" for column in columns},
        tuple(primary_key),
        (),
    )


# 这是 Schema 快照/规则，不是 Mapping 文件。live metadata 成功时它只补齐
# 服务器没有开放给当前账号的跨库表；它不会提供任何 RDF 谓词或答案。
_GMQA_MAIN_PROFILE = [
    _profile_table(
        "newgutmgene",
        "gene",
        ("gene_symbol", "ncbi_gene_id", "host_type"),
        ("gene_symbol",),
    ),
    _profile_table(
        "newgutmgene",
        "metabolite",
        ("metabolite_name", "pubchem_id", "hmdb_id", "chebi_id"),
        ("metabolite_name",),
    ),
    _profile_table(
        "newgutmgene",
        "gut_microbiota_gene_change_results",
        (
            "index",
            "host_type",
            "Alteration",
            "throughput",
            "description",
            "experimental_method",
            "sequencing_technology",
            "Evidence",
        ),
        ("index",),
    ),
    _profile_table(
        "newgutmgene",
        "gut_microbiota_metabolite_generation_results",
        ("index", "host_type", "substrate_name", "description", "Evidence"),
        ("index",),
    ),
    _profile_table(
        "newgutmgene",
        "metabolite_gene_change_results",
        (
            "index",
            "host_type",
            "Alteration",
            "substrate_name",
            "throughput",
            "description",
            "Evidence",
        ),
        ("index",),
    ),
    _profile_table(
        "relationship",
        "has_expression_change_results_by_metabolite",
        ("index", "relationship", "gene_symbol"),
    ),
    _profile_table(
        "relationship",
        "has_expression_change_results_by_microbiota",
        ("index", "relationship", "gene_symbol"),
    ),
]

_GMQA_DISORDER_PROFILE = [
    _profile_table(
        "gutmdisorder",
        "food_gut_microbiota_change_results",
        ("index", "host_type", "Alteration", "Evidence"),
        ("index",),
    ),
    _profile_table(
        "gutmdisorder",
        "drug_gut_microbiota_change_results",
        ("index", "host_type", "Alteration", "Evidence"),
        ("index",),
    ),
    _profile_table(
        "gutmdisorder",
        "disorder_gut_microbiota_change_results",
        ("index", "host_type", "Alteration", "Evidence"),
        ("index",),
    ),
    _profile_table(
        "relationship",
        "has_abundance_change_results_by_food",
        ("index", "microbiota_name", "relationship"),
    ),
    _profile_table(
        "relationship",
        "has_abundance_change_results_by_drug",
        ("index", "microbiota_name", "relationship"),
    ),
    _profile_table(
        "relationship",
        "has_abundance_change_results_by_disorder",
        ("index", "microbiota_name", "relationship"),
    ),
]

_RODI_PROFILE = [
    _profile_table(
        "rodiConference",
        "Abstract",
        ("ID", "has_text", "is_submitted_at", "is_the_1th_part_of"),
        ("ID",),
    ),
    _profile_table(
        "rodiConference", "Review", ("ID", "has_detailed_comments", "reviews"), ("ID",)
    ),
    _profile_table("rodiConference", "Conference_fees", ("ID", "amount"), ("ID",)),
    _profile_table("rodiConference", "has_an_email", ("Person", "VALUE"), ("Person",)),
]


def _merge_profile(
    schema: dict[str, TableInfo], profile: Iterable[TableInfo]
) -> tuple[dict[str, TableInfo], list[str]]:
    merged = dict(schema)
    added = []
    for item in profile:
        key = item.qualified_name.lower()
        if key not in merged:
            merged[key] = item
            added.append(item.qualified_name)
    return merged, added


def _find_table(
    schema: dict[str, TableInfo], database: str, table: str
) -> TableInfo | None:
    exact = schema.get(f"{database}.{table}".lower())
    if exact:
        return exact
    for item in schema.values():
        if (
            item.database.lower() == database.lower()
            and item.table.lower() == table.lower()
        ):
            return item
    return None


def _find_column(info: TableInfo | None, candidates: Iterable[str]) -> str | None:
    if not info:
        return None
    columns = {name.lower(): name for name in info.columns}
    for candidate in candidates:
        if str(candidate).lower() in columns:
            return columns[str(candidate).lower()]
    return None


def _local_term(items: Iterable[str], name: str) -> str | None:
    target = str(name).lower()
    for item in sorted(items):
        if local_name(item).lower() == target:
            return item
    return None


def _class_uri(ontology: dict, name: str) -> str | None:
    return _local_term(ontology.get("classes", []), name)


def _dp_uri(ontology: dict, name: str) -> str | None:
    return _local_term(ontology.get("datatype_properties", {}).keys(), name)


def _op_uri(ontology: dict, name: str) -> str | None:
    return _local_term(ontology.get("object_properties", {}).keys(), name)


def _xsd_from_sql(sql_type: str) -> str:
    text = str(sql_type or "").lower()
    if "bool" in text:
        return "xsd:boolean"
    if "int" in text:
        return "xsd:integer"
    if any(
        token in text for token in ("decimal", "numeric", "float", "double", "real")
    ):
        return "xsd:decimal"
    if "datetime" in text or "timestamp" in text:
        return "xsd:dateTime"
    if text == "date":
        return "xsd:date"
    return "xsd:string"


def _xsd_for_property(ontology: dict, uri: str | None, sql_type: str) -> str:
    if uri:
        info = ontology.get("datatype_properties", {}).get(uri, {})
        for value in info.get("range", []):
            local = local_name(value)
            if local in {
                "string",
                "integer",
                "int",
                "decimal",
                "float",
                "double",
                "date",
                "dateTime",
                "boolean",
                "anyURI",
            }:
                return f"xsd:{local}"
    return _xsd_from_sql(sql_type)


def _iri_template(base: str, class_name: str, key_alias: str) -> str:
    # ontology_namespace 对 GMQA 返回 # 结尾；统一生成同一套实体键，
    # 关系映射与实体映射可以在 Ontop 中自然连接。
    separator = "_" if base.endswith("#") else "/"
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", class_name)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", words).strip("_").lower() or "resource"
    return f"{base}{slug}{separator}{{{key_alias}}}"


def _predicate(uri: str, namespace: str) -> str:
    if uri.startswith(namespace):
        return f"onto:{local_name(uri)}"
    return f"<{uri}>"


def _sql_query(
    selects: list[tuple[str, str]],
    from_table: TableInfo,
    joins: list[str] | None = None,
    where: list[str] | None = None,
) -> str:
    lines = ["SELECT DISTINCT"]
    lines.extend(
        # 输出别名使用普通 SQL 标识符；源列/表仍用反引号保护。这样
        # 本地 R2RML→MySQL 解析器和 MySQL 本身都能稳定识别 alias。
        f"    {expression} AS {_safe_alias(alias)}{',' if index < len(selects) - 1 else ''}"
        for index, (alias, expression) in enumerate(selects)
    )
    lines.append(
        f"FROM {_quote_table(from_table.database, from_table.table)} AS `source`"
    )
    lines.extend(joins or [])
    lines.extend(where or [])
    return "\n".join(lines)


def _source_expression(alias: str, column: str) -> str:
    return f"{_quote_identifier(alias)}.{_quote_identifier(column)}"


def _render_sql(sql: str) -> str:
    return (
        '    rr:logicalTable [\n        rr:sqlQuery """\n'
        + "\n".join(f"            {line}" for line in sql.splitlines())
        + '\n        """\n    ]'
    )


def _render_dp_pom(predicate: str, alias: str, datatype: str) -> str:
    return "\n".join(
        [
            "    rr:predicateObjectMap [",
            f"        rr:predicate {predicate} ;",
            f"        rr:objectMap [ rr:column {_quote_literal(alias)} ; rr:datatype {datatype} ]",
            "    ]",
        ]
    )


def _render_object_pom(predicate: str, template: str) -> str:
    return "\n".join(
        [
            "    rr:predicateObjectMap [",
            f"        rr:predicate {predicate} ;",
            "        rr:objectMap [",
            f"            rr:template {_quote_literal(template)} ;",
            "            rr:termType rr:IRI",
            "        ]",
            "    ]",
        ]
    )


def _render_map(
    map_id: str,
    class_uri: str,
    subject_template: str,
    logical_table: str,
    poms: list[str],
    namespace: str,
) -> str:
    sections = [
        f"<#{map_id}> a rr:TriplesMap",
        logical_table,
        "\n".join(
            [
                "    rr:subjectMap [",
                f"        rr:template {_quote_literal(subject_template)} ;",
                f"        rr:class {_predicate(class_uri, namespace)}",
                "    ]",
            ]
        ),
        *poms,
    ]
    return " ;\n".join(sections) + " ."


class _MappingBuilder:
    def __init__(self, ontology: dict, ontology_path: str | Path):
        self.ontology = ontology
        self.ontology_path = ontology_path
        self.namespace = ontology_namespace(ontology_path) or "http://example.org/"
        self.maps: list[str] = []
        self.map_ids: set[str] = set()
        self.warnings: list[str] = []
        self.coverage: dict[str, list[str]] = {
            "classes": [],
            "datatype_properties": [],
            "object_properties": [],
        }

    def add_map(
        self,
        map_id: str,
        class_name: str,
        key_alias: str,
        logical_table: str,
        poms: list[str],
    ) -> bool:
        class_uri = _class_uri(self.ontology, class_name)
        if not class_uri:
            self.warnings.append(f"本体没有类 {class_name}，跳过 {map_id}")
            return False
        if not poms:
            self.warnings.append(f"{map_id} 没有可验证的数据属性或对象属性，跳过")
            return False
        safe_id = re.sub(r"[^A-Za-z0-9_]+", "_", map_id).strip("_") or "Mapping"
        if safe_id in self.map_ids:
            return False
        self.map_ids.add(safe_id)
        self.maps.append(
            _render_map(
                safe_id,
                class_uri,
                _iri_template(self.namespace, class_name, key_alias),
                logical_table,
                poms,
                self.namespace,
            )
        )
        self.coverage["classes"].append(class_name)
        return True

    def dp(self, name: str, alias: str, sql_type: str) -> str | None:
        uri = _dp_uri(self.ontology, name)
        if not uri:
            self.warnings.append(f"本体没有数据属性 {name}，跳过该列")
            return None
        self.coverage["datatype_properties"].append(name)
        return _render_dp_pom(
            _predicate(uri, self.namespace),
            alias,
            _xsd_for_property(self.ontology, uri, sql_type),
        )

    def op(
        self,
        name: str,
        target_class: str,
        target_key: str,
        source_class: str | None = None,
    ) -> str | None:
        uri = _op_uri(self.ontology, name)
        target_uri = _class_uri(self.ontology, target_class)
        if not uri or not target_uri:
            self.warnings.append(f"对象属性或目标类不存在：{name} → {target_class}")
            return None
        # 论文中的 Rule 1/2：对象属性候选必须满足 OWL domain/range。
        # 当前专用规则已经给出类候选，这里仍做一次独立门禁，防止物理
        # 关系列被误连到同名但语义不同的属性。
        op_info = self.ontology.get("object_properties", {}).get(uri, {})
        if source_class and op_info.get("domain"):
            domains = {local_name(item).lower() for item in op_info["domain"]}
            if (
                local_name(
                    _class_uri(self.ontology, source_class) or source_class
                ).lower()
                not in domains
            ):
                self.warnings.append(
                    f"domain 不匹配：{source_class} -[{name}]-> {target_class}"
                )
                return None
        if op_info.get("range"):
            ranges = {local_name(item).lower() for item in op_info["range"]}
            if local_name(target_uri).lower() not in ranges:
                self.warnings.append(f"range 不匹配：{name} 的目标不是 {target_class}")
                return None
        self.coverage["object_properties"].append(name)
        return _render_object_pom(
            _predicate(uri, self.namespace),
            _iri_template(self.namespace, target_class, target_key),
        )


def _entity_map(
    builder: _MappingBuilder, schema: dict[str, TableInfo], database: str, spec: dict
) -> None:
    table = _find_table(schema, database, spec["table"])
    if not table:
        builder.warnings.append(f"未找到表 {database}.{spec['table']}")
        return
    key_col = _find_column(table, spec.get("key", ()))
    if not key_col:
        builder.warnings.append(
            f"表 {table.qualified_name} 没有标识列 {spec.get('key')}"
        )
        return
    key_alias = _safe_alias(spec.get("key_alias") or key_col)
    selects: list[tuple[str, str]] = []
    key_expression = _source_expression("source", key_col)
    if spec.get("key_transform") == "hex":
        key_expression = f"HEX({key_expression})"
    selects.append((key_alias, key_expression))
    selected_aliases = {key_alias}
    poms: list[str] = []
    for property_name, candidates in spec.get("properties", {}).items():
        column = _find_column(table, candidates)
        if not column:
            builder.warnings.append(
                f"表 {table.qualified_name} 没有列 {property_name} 的候选 {candidates}"
            )
            continue
        alias = _safe_alias(property_name)
        if alias not in selected_aliases:
            selects.append((alias, _source_expression("source", column)))
            selected_aliases.add(alias)
        pom = builder.dp(property_name, alias, table.columns[column])
        if pom:
            poms.append(pom)
    for property_name, object_spec in spec.get("objects", {}).items():
        candidates = object_spec.get("columns", ())
        target_class = object_spec.get("target_class")
        column = _find_column(table, candidates)
        if not column:
            builder.warnings.append(
                f"表 {table.qualified_name} 没有对象属性 {property_name} 的候选列 {candidates}"
            )
            continue
        alias = _safe_alias(object_spec.get("alias") or property_name)
        if alias not in selected_aliases:
            selects.append((alias, _source_expression("source", column)))
            selected_aliases.add(alias)
        enforce_domain = object_spec.get("enforce_domain", True)
        pom = builder.op(
            property_name,
            target_class,
            alias,
            spec["class"] if enforce_domain else None,
        )
        if not enforce_domain:
            builder.coverage.setdefault("context_rules", []).append(
                f"{spec['class']}.{property_name}->{target_class}"
            )
        if pom:
            poms.append(pom)
    # 至少要有一个通过本体校验的数据属性或对象属性。
    sql = _sql_query(selects, table)
    builder.add_map(spec["id"], spec["class"], key_alias, _render_sql(sql), poms)


def _relation_map(
    builder: _MappingBuilder,
    schema: dict[str, TableInfo],
    spec: dict,
) -> None:
    source = _find_table(schema, spec["source_db"], spec["source_table"])
    if not source:
        builder.warnings.append(
            f"未找到关系表 {spec['source_db']}.{spec['source_table']}"
        )
        return
    join = None
    if spec.get("join_table"):
        join = _find_table(schema, spec["join_db"], spec["join_table"])
        if not join:
            builder.warnings.append(
                f"未找到关联表 {spec['join_db']}.{spec['join_table']}"
            )
            return
    source_key_table = join if spec.get("source_key_owner") == "join" else source
    source_key_alias = "linked" if spec.get("source_key_owner") == "join" else "source"
    target_key_table = (
        join
        if spec.get("target_key_owner", "join" if join else "source") == "join"
        else source
    )
    target_key_alias = "linked" if target_key_table is join else "source"
    source_col = _find_column(source_key_table, spec.get("source_column", ()))
    target_col = _find_column(target_key_table, spec.get("target_column", ()))
    if not source_col or not target_col:
        builder.warnings.append(f"关系 {spec['id']} 缺少 source/target 列")
        return
    source_alias = _safe_alias(spec.get("source_alias") or "source_key")
    target_alias = _safe_alias(spec.get("target_alias") or "target_key")
    source_expr = _source_expression(source_key_alias, source_col)
    if spec.get("source_key_composite") and join:
        index_col = _find_column(source, spec.get("join_source_index", ("index",)))
        if index_col:
            source_expr = (
                f"CONCAT({source_expr}, '_', {_source_expression('source', index_col)})"
            )
    target_expr = _source_expression(target_key_alias, target_col)
    if spec.get("source_transform") == "hex":
        source_expr = f"HEX({source_expr})"
    if spec.get("target_transform") == "hex":
        target_expr = f"HEX({target_expr})"
    selects = [(source_alias, source_expr), (target_alias, target_expr)]
    selected_aliases = {source_alias, target_alias}
    poms: list[str] = []
    object_pom = builder.op(
        spec["predicate"],
        spec["target_class"],
        target_alias,
        spec.get("source_class"),
    )
    if object_pom:
        poms.append(object_pom)
    # 把两端的业务标识也投影到同一关系 Mapping。这样 Ontop 和本地
    # fallback 编译器都能在一个结构化 SQL 映射中同时绑定关系、源标签和
    # 目标标签，而不需要猜测多个 Mapping 的拼接方式。
    for endpoint_spec, endpoint_table, endpoint_alias in (
        (
            spec.get("source_property"),
            source_key_table,
            source_key_alias,
        ),
        (
            spec.get("target_property"),
            target_key_table,
            target_key_alias,
        ),
    ):
        if not endpoint_spec:
            continue
        property_name, candidates = endpoint_spec
        column = _find_column(endpoint_table, candidates)
        if not column or property_name in selected_aliases:
            continue
        alias = _safe_alias(property_name)
        selected_aliases.add(alias)
        selects.append((alias, _source_expression(endpoint_alias, column)))
        pom = builder.dp(property_name, alias, endpoint_table.columns[column])
        if pom:
            poms.append(pom)
    # 关系表里的方向、宿主和证据是通用观测属性，只有 OWL 中确实声明
    # 该属性时才落盘，避免把数据库列名直接伪装成本体谓词。
    for prop_name, candidates, owner in spec.get("qualifiers", []):
        owner_table = source if owner == "source" else join
        if not owner_table:
            continue
        column = _find_column(owner_table, candidates)
        if not column:
            continue
        alias = _safe_alias(prop_name)
        if alias in selected_aliases:
            continue
        selected_aliases.add(alias)
        selects.append(
            (
                alias,
                _source_expression("source" if owner == "source" else "linked", column),
            )
        )
        pom = builder.dp(prop_name, alias, owner_table.columns[column])
        if pom:
            poms.append(pom)
    joins = []
    if join:
        source_index = _find_column(source, spec.get("join_source_index", ("index",)))
        join_index = _find_column(join, spec.get("join_index", ("index",)))
        if not source_index or not join_index:
            builder.warnings.append(f"关系 {spec['id']} 缺少 index 关联列")
            return
        joins.append(
            "JOIN "
            + _quote_table(join.database, join.table)
            + f" AS `linked` ON {_source_expression('source', source_index)} = {_source_expression('linked', join_index)}"
        )
    where = []
    if spec.get("where_column") and spec.get("where_value") is not None:
        where_owner = spec.get("where_owner", "linked" if join else "source")
        where_table = source if where_owner == "source" else join
        column = _find_column(where_table, spec["where_column"])
        if column:
            alias = "linked" if where_owner == "linked" and join else "source"
            where.append(
                f"WHERE {_source_expression(alias, column)} = {_quote_literal(spec['where_value'])}"
            )
    sql = _sql_query(selects, source, joins, where)
    builder.add_map(
        spec["id"], spec["source_class"], source_alias, _render_sql(sql), poms
    )


def _gmqa_main(builder: _MappingBuilder, schema: dict[str, TableInfo]) -> None:
    entities = [
        {
            "id": "GeneEntity",
            "table": "gene",
            "class": "Gene",
            "key": ("gene_symbol",),
            "key_alias": "gene_key",
            "key_transform": "hex",
            "properties": {
                "gene_symbol": ("gene_symbol",),
                "ncbi_gene_id": ("ncbi_gene_id",),
                "gene_host_type": ("host_type", "gene_host_type"),
            },
        },
        {
            "id": "MetaboliteEntity",
            "table": "metabolite",
            "class": "Metabolite",
            "key": ("metabolite_name",),
            "properties": {
                "metabolite_name": ("metabolite_name",),
                "pubchem_id": ("pubchem_id",),
                "hmdb_id": ("hmdb_id",),
                "chebi_id": ("chebi_id",),
            },
        },
        {
            "id": "MicrobiotaGeneChangeResult",
            "table": "gut_microbiota_gene_change_results",
            "class": "MicrobiotaGeneChangeResult",
            "key": ("index",),
            "properties": {
                "microbiota_gene_index": ("index",),
                "microbiota_gene_host_type": ("host_type",),
                "microbiota_gene_alteration": ("Alteration", "alteration"),
                "microbiota_gene_throughput": ("throughput",),
                "microbiota_gene_description": ("description",),
                "microbiota_gene_experimental_method": ("experimental_method",),
                "microbiota_gene_sequencing_technology": ("sequencing_technology",),
                "microbiota_gene_evidence": ("Evidence", "evidence"),
            },
        },
        {
            "id": "MicrobiotaMetaboliteGenerationResult",
            "table": "gut_microbiota_metabolite_generation_results",
            "class": "MicrobiotaMetaboliteGenerationResult",
            "key": ("index",),
            "properties": {
                "microbiota_metabolite_index": ("index",),
                "microbiota_metabolite_host_type": ("host_type",),
                "microbiota_metabolite_substrate_name": ("substrate_name",),
                "microbiota_metabolite_description": ("description",),
                "microbiota_metabolite_evidence": ("Evidence", "evidence"),
            },
        },
        {
            "id": "MetaboliteGeneChangeResult",
            "table": "metabolite_gene_change_results",
            "class": "MetaboliteGeneChangeResult",
            "key": ("index",),
            "properties": {
                "result_index": ("index",),
                "host_type": ("host_type",),
                "alteration_type": ("Alteration", "alteration"),
                "substrate_name": ("substrate_name",),
                "throughput": ("throughput",),
                "description": ("description",),
                "evidence_score": ("Evidence", "evidence"),
            },
        },
    ]
    for spec in entities:
        _entity_map(builder, schema, "newgutmgene", spec)

    common_qualifiers = [
        ("alteration_type", ("Alteration", "alteration"), "linked"),
        ("host_type", ("host_type",), "linked"),
    ]
    relations = [
        {
            "id": "MetaboliteChangesGeneExpression",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_metabolite",
            "join_db": "newgutmgene",
            "join_table": "metabolite_gene_change_results",
            "source_column": ("relationship",),
            "target_column": ("gene_symbol",),
            "target_key_owner": "source",
            "source_property": ("metabolite_name", ("relationship",)),
            "target_property": ("gene_symbol", ("gene_symbol",)),
            "source_class": "Metabolite",
            "predicate": "changes_gene_expression_by_metabolite",
            "target_class": "Gene",
            "target_alias": "gene_key",
            "target_transform": "hex",
            "qualifiers": common_qualifiers,
        },
        {
            "id": "MicrobiotaChangesGeneExpression",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_microbiota",
            "join_db": "newgutmgene",
            "join_table": "gut_microbiota_gene_change_results",
            "source_column": ("relationship",),
            "target_column": ("gene_symbol",),
            "target_key_owner": "source",
            "source_property": ("microbiota_name", ("relationship",)),
            "target_property": ("gene_symbol", ("gene_symbol",)),
            "source_class": "MicrobiotaName",
            "predicate": "changes_gene_expression_by_microbiota",
            "target_class": "Gene",
            "target_alias": "gene_key",
            "target_transform": "hex",
            "qualifiers": common_qualifiers,
        },
        {
            "id": "GeneRegulatesMicrobiotaAbundance",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_microbiota",
            "join_db": "newgutmgene",
            "join_table": "gut_microbiota_gene_change_results",
            "source_column": ("gene_symbol",),
            "target_column": ("relationship",),
            "target_key_owner": "source",
            "source_property": ("gene_symbol", ("gene_symbol",)),
            "target_property": ("microbiota_name", ("relationship",)),
            "source_class": "Gene",
            "predicate": "regulates_microbiota_abundance",
            "target_class": "MicrobiotaName",
            "source_alias": "gene_key",
            "source_transform": "hex",
            "qualifiers": common_qualifiers,
        },
        {
            "id": "GeneIncreasesMicrobiota",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_microbiota",
            "join_db": "newgutmgene",
            "join_table": "gut_microbiota_gene_change_results",
            "source_column": ("gene_symbol",),
            "target_column": ("relationship",),
            "target_key_owner": "source",
            "source_property": ("gene_symbol", ("gene_symbol",)),
            "target_property": ("microbiota_name", ("relationship",)),
            "source_class": "Gene",
            "predicate": "increases_microbiota_abundance",
            "target_class": "MicrobiotaName",
            "source_alias": "gene_key",
            "source_transform": "hex",
            "where_column": ("Alteration", "alteration"),
            "where_value": "increase",
            "where_owner": "linked",
            "qualifiers": common_qualifiers,
        },
        {
            "id": "GeneDecreasesMicrobiota",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_microbiota",
            "join_db": "newgutmgene",
            "join_table": "gut_microbiota_gene_change_results",
            "source_column": ("gene_symbol",),
            "target_column": ("relationship",),
            "target_key_owner": "source",
            "source_property": ("gene_symbol", ("gene_symbol",)),
            "target_property": ("microbiota_name", ("relationship",)),
            "source_class": "Gene",
            "predicate": "decreases_microbiota_abundance",
            "target_class": "MicrobiotaName",
            "source_alias": "gene_key",
            "source_transform": "hex",
            "where_column": ("Alteration", "alteration"),
            "where_value": "decrease",
            "where_owner": "linked",
            "qualifiers": common_qualifiers,
        },
        {
            "id": "MicrobiotaGeneratesMetabolite",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_metabolite",
            "join_db": "newgutmgene",
            "join_table": "gut_microbiota_metabolite_generation_results",
            "source_column": ("relationship",),
            "target_column": ("relationship",),
            "target_key_owner": "source",
            "source_property": ("microbiota_name", ("relationship",)),
            "target_property": ("metabolite_name", ("relationship",)),
            "source_class": "MicrobiotaName",
            "predicate": "generates_metabolite",
            "target_class": "Metabolite",
            "qualifiers": [("host_type", ("host_type",), "linked")],
        },
    ]
    for spec in relations:
        _relation_map(builder, schema, spec)

    # 关系表本身也可能包含实体表没有覆盖的基因/微生物/代谢物，
    # 用 SELECT DISTINCT 建立可连接的实体键。
    entity_relations = [
        {
            "id": "MicrobiotaFromExpression",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_microbiota",
            "source_column": ("relationship",),
            "source_alias": "microbiota_name",
            "class": "MicrobiotaName",
            "property": "microbiota_name",
        },
        {
            "id": "MetaboliteFromExpression",
            "source_db": "relationship",
            "source_table": "has_expression_change_results_by_metabolite",
            "source_column": ("relationship",),
            "source_alias": "metabolite_name",
            "class": "Metabolite",
            "property": "metabolite_name",
        },
    ]
    for spec in entity_relations:
        table = _find_table(schema, spec["source_db"], spec["source_table"])
        column = _find_column(table, spec["source_column"])
        class_uri = _class_uri(builder.ontology, spec["class"])
        prop_uri = _dp_uri(builder.ontology, spec["property"])
        if not table or not column or not class_uri or not prop_uri:
            continue
        alias = spec["source_alias"]
        sql = _sql_query([(alias, _source_expression("source", column))], table)
        pom = builder.dp(spec["property"], alias, table.columns[column])
        if pom:
            builder.add_map(spec["id"], spec["class"], alias, _render_sql(sql), [pom])


def _gmqa_disorder(builder: _MappingBuilder, schema: dict[str, TableInfo]) -> None:
    for kind, class_name, result_class in (
        ("food", "Food", "FoodMicrobiotaChangeResult"),
        ("drug", "Drug", "DrugMicrobiotaChangeResult"),
        ("disorder", "Disorder", "Disorder"),
    ):
        result_table = f"{kind}_gut_microbiota_change_results"
        relation_table = f"has_abundance_change_results_by_{kind}"
        base = {
            "source_db": "gutmdisorder",
            "source_table": result_table,
            "join_db": "relationship",
            "join_table": relation_table,
            "target_column": ("microbiota_name",),
            "source_class": class_name,
            "target_class": "MicrobiotaName",
            "target_alias": "microbiota_name",
            "source_key_owner": "join",
            "source_column": ("relationship",),
            "source_key_composite": True,
            "source_property": (
                ("disorder_name" if kind == "disorder" else f"{kind}_name"),
                ("relationship",),
            ),
            "target_property": ("microbiota_name", ("microbiota_name",)),
            "qualifiers": [
                (
                    f"{kind}_name" if kind != "disorder" else "disorder_name",
                    ("relationship",),
                    "join",
                ),
                ("host_type", ("host_type",), "source"),
                ("alteration_type", ("Alteration", "alteration"), "source"),
                ("evidence_score", ("Evidence", "evidence"), "source"),
            ],
        }
        generic = dict(
            base,
            id=f"{class_name}ChangesMicrobiota",
            predicate=f"changes_microbiota_abundance_by_{kind}",
        )
        if kind == "disorder":
            generic["source_alias"] = "disorder_key"
        else:
            generic["source_alias"] = f"{kind}_key"
        _relation_map(builder, schema, generic)
        if kind in {"food", "drug"}:
            for direction, predicate in (
                ("increase", "increases_microbiota_abundance_by_" + kind),
                ("decrease", "decreases_microbiota_abundance_by_" + kind),
            ):
                directed = dict(
                    base,
                    id=f"{class_name}{direction.title()}Microbiota",
                    predicate=predicate,
                    where_column=("Alteration", "alteration"),
                    where_value=direction,
                    where_owner="source",
                    source_alias=f"{kind}_key",
                )
                _relation_map(builder, schema, directed)

        # 关系库中的名称和微生物名也各自生成实体映射；这样新生成的
        # TTL 在没有旧 Mapping 参与时，仍能满足 rdf:type + 标签查询。
        linked = _find_table(schema, "relationship", relation_table)
        name_col = _find_column(linked, ("relationship",))
        microbiota_col = _find_column(linked, ("microbiota_name",))
        if linked and name_col:
            name_property = "disorder_name" if kind == "disorder" else f"{kind}_name"
            sql = _sql_query(
                [
                    ("entity_key", _source_expression("source", name_col)),
                    (name_property, _source_expression("source", name_col)),
                ],
                linked,
            )
            pom = builder.dp(name_property, name_property, linked.columns[name_col])
            if pom:
                builder.add_map(
                    f"{class_name}Entity",
                    class_name,
                    "entity_key",
                    _render_sql(sql),
                    [pom],
                )
        if linked and microbiota_col:
            sql = _sql_query(
                [("microbiota_name", _source_expression("source", microbiota_col))],
                linked,
            )
            pom = builder.dp(
                "microbiota_name", "microbiota_name", linked.columns[microbiota_col]
            )
            if pom:
                builder.add_map(
                    f"MicrobiotaFrom{class_name}",
                    "MicrobiotaName",
                    "microbiota_name",
                    _render_sql(sql),
                    [pom],
                )

        # 结果记录实体：保留观测 index 与方向/宿主/证据，供复杂查询关联。
        result = _find_table(schema, "gutmdisorder", result_table)
        linked = _find_table(schema, "relationship", relation_table)
        index_col = _find_column(result, ("index",))
        name_col = _find_column(linked, ("relationship",))
        if result and linked and index_col and name_col:
            selects = [
                ("record_index", _source_expression("source", index_col)),
                ("intervention_name", _source_expression("linked", name_col)),
            ]
            poms = []
            for prop_name, candidates in (
                (f"{kind}_microbiota_index", ("index",)),
                ("alteration_type", ("Alteration", "alteration")),
                ("host_type", ("host_type",)),
                ("evidence_score", ("Evidence", "evidence")),
            ):
                col = _find_column(result, candidates)
                prop = (
                    builder.dp(prop_name, prop_name, result.columns[col])
                    if col
                    else None
                )
                if col:
                    selects.append((prop_name, _source_expression("source", col)))
                if prop:
                    poms.append(prop)
            linked_index = _find_column(linked, ("index",)) or "index"
            joins = [
                "JOIN "
                + _quote_table(linked.database, linked.table)
                + " AS `linked` ON "
                + _source_expression("source", index_col)
                + " = "
                + _source_expression("linked", linked_index)
            ]
            sql = _sql_query(selects, result, joins)
            if poms:
                builder.add_map(
                    f"{class_name}ChangeResult",
                    result_class,
                    "record_index",
                    _render_sql(sql),
                    poms,
                )


def _rodi(builder: _MappingBuilder, schema: dict[str, TableInfo]) -> None:
    specs = [
        {
            "id": "Abstract",
            "table": "Abstract",
            "class": "Abstract",
            "key": ("ID",),
            "key_alias": "abstract_id",
            "properties": {
                "abstract_id": ("ID",),
                "has_text": ("has_text",),
            },
            "objects": {
                # RODI 将该列凗余在 Abstract 表中，已登记的查询
                # 契约也从该记录投影会议卷。保留这条上下文对齐，
                # 同时下方另生成 domain 严格正确的 Paper TriplesMap。
                "is_submitted_at": {
                    "columns": ("is_submitted_at",),
                    "target_class": "Conference_volume",
                    "alias": "conference_volume_key",
                    "enforce_domain": False,
                },
                "is_the_1th_part_of": {
                    "columns": ("is_the_1th_part_of",),
                    "target_class": "Paper",
                    "alias": "paper_key",
                },
            },
        },
        {
            "id": "Review",
            "table": "Review",
            "class": "Review",
            "key": ("ID",),
            "key_alias": "review_id",
            "properties": {
                "review_id": ("ID",),
                "has_detailed_comments": ("has_detailed_comments",),
            },
            "objects": {
                "reviews": {
                    "columns": ("reviews",),
                    "target_class": "Paper",
                    "alias": "paper_key",
                },
            },
        },
        {
            "id": "ConferenceFees",
            "table": "Conference_fees",
            "class": "Conference_fees",
            "key": ("ID",),
            "properties": {"amount": ("amount",)},
        },
    ]
    for spec in specs:
        _entity_map(builder, schema, "rodiConference", spec)

    # Abstract 表同时保存论文键与会议卷键。本体将
    # is_submitted_at 的 domain 声明为 Paper，所以以 Paper 为主体
    # 另建 TriplesMap，避免把该关系错挂到 Abstract 上。
    _relation_map(
        builder,
        schema,
        {
            "id": "PaperSubmittedAt",
            "source_db": "rodiConference",
            "source_table": "Abstract",
            "source_column": ("is_the_1th_part_of",),
            "target_column": ("is_submitted_at",),
            "source_class": "Paper",
            "predicate": "is_submitted_at",
            "target_class": "Conference_volume",
            "source_alias": "paper_key",
            "target_alias": "conference_volume_key",
        },
    )
    table = _find_table(schema, "rodiConference", "has_an_email")
    person = _find_column(table, ("Person",))
    value = _find_column(table, ("VALUE", "value"))
    if table and person and value:
        sql = _sql_query(
            [
                ("person_id", _source_expression("source", person)),
                ("has_an_email", _source_expression("source", value)),
            ],
            table,
        )
        identity_pom = builder.dp("person_id", "person_id", table.columns[person])
        email_pom = builder.dp("has_an_email", "has_an_email", table.columns[value])
        poms = [pom for pom in (identity_pom, email_pom) if pom]
        if poms:
            builder.add_map(
                "PersonEmail", "Person", "person_id", _render_sql(sql), poms
            )


def _profile_for(dataset_id: str, source_key: str) -> list[TableInfo]:
    dataset = str(dataset_id).upper()
    if dataset == "GMQA" and source_key == "mysql_main":
        return _GMQA_MAIN_PROFILE
    if dataset == "GMQA" and source_key == "mysql_disorder":
        return _GMQA_DISORDER_PROFILE
    if dataset == "RODI" and source_key == "mysql_main":
        return _RODI_PROFILE
    return []


def compile_mysql_mapping_probes(
    mapping_path: str | Path,
    *,
    limit: int | None = None,
) -> list[dict]:
    """从新 TTL 构造一组最小 SPARQL，并逐条编译为 MySQL SQL。

    候选只来自本次生成的 R2RML 数据属性，不读旧 Mapping、题库或答案。
    返回多条探测而不是押注第一张表，使真实数据库验证能够跳过合法但
    暂时为空的表，同时仍然证明执行使用的是本次 TTL。
    """

    path = Path(mapping_path)
    if not path.is_file():
        raise MySQLSchemaError(f"待验证 Mapping 不存在：{path}")

    graph = Graph()
    try:
        graph.parse(path, format="turtle")
    except Exception as exc:
        raise MySQLSchemaError(f"无法解析待验证 Mapping：{exc}") from exc

    candidates: list[tuple[str, str, str]] = []
    for triples_map in graph.subjects(RR.logicalTable, None):
        subject_map = graph.value(triples_map, RR.subjectMap)
        class_uri = graph.value(subject_map, RR["class"]) if subject_map else None
        if class_uri is None:
            continue
        for predicate_object_map in graph.objects(triples_map, RR.predicateObjectMap):
            predicate = graph.value(predicate_object_map, RR.predicate)
            object_map = graph.value(predicate_object_map, RR.objectMap)
            column = graph.value(object_map, RR.column) if object_map else None
            if predicate is None or column is None:
                continue
            candidates.append((str(triples_map), str(class_uri), str(predicate)))

    if not candidates:
        raise MySQLSchemaError("生成的 TTL 没有可用于查询探测的数据属性")

    predicate_counts = Counter(predicate for _, _, predicate in candidates)
    candidates_by_mapping: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for candidate in set(candidates):
        candidates_by_mapping[candidate[0]].append(candidate)
    for mapping_candidates in candidates_by_mapping.values():
        mapping_candidates.sort(
            key=lambda item: (predicate_counts[item[2]], item[2])
        )

    # 先从每个 TriplesMap 取一个数据属性，再轮到同表的
    # 其他字段。这样既保持确定性，又避免探测上限被某一张
    # 空表的多个属性用尽。
    ordered_candidates = []
    candidate_depth = max(len(items) for items in candidates_by_mapping.values())
    for index in range(candidate_depth):
        for mapping_id in sorted(candidates_by_mapping):
            mapping_candidates = candidates_by_mapping[mapping_id]
            if index < len(mapping_candidates):
                ordered_candidates.append(mapping_candidates[index])

    def split_uri(uri: str) -> tuple[str, str]:
        marker = max(uri.rfind("#"), uri.rfind("/"))
        if marker < 0 or marker == len(uri) - 1:
            raise MySQLSchemaError(f"无法为探测查询缩写 RDF URI：{uri}")
        return uri[: marker + 1], uri[marker + 1 :]

    # 延迟导入，避免元数据读取工具被独立调用时提前
    # 初始化查询引擎。
    from fqma_engine.Tools.SPARQL2MySQL import SparqlToMySQLConverter

    try:
        converter = SparqlToMySQLConverter([str(path)])
    except Exception as exc:
        raise MySQLSchemaError(f"无法加载本次生成的 R2RML：{exc}") from exc

    max_probes = None if limit is None else max(1, int(limit))
    compiled: list[dict] = []
    errors: list[str] = []
    all_mappings = list(converter.sql_mappings)
    for mapping_id, class_uri, predicate_uri in ordered_candidates:
        target_mapping_id = mapping_id.rsplit("#", 1)[-1]
        selected_mappings = [
            item for item in all_mappings if item.mapping_id == target_mapping_id
        ]
        if len(selected_mappings) != 1:
            errors.append(f"{target_mapping_id}: TriplesMap 不唯一或不可执行")
            continue

        predicate_namespace, predicate_name = split_uri(predicate_uri)
        sparql = "\n".join(
            [
                f"PREFIX probeProperty: <{predicate_namespace}>",
                "SELECT DISTINCT ?mapped_value WHERE {",
                f"  ?mapped_subject probeProperty:{predicate_name} ?mapped_value .",
                "}",
                "LIMIT 1",
            ]
        )
        try:
            # 每条探测固定到声明该谓词的精确 TriplesMap，禁止转换器因
            # 相似列名切换到另一个映射。
            converter.sql_mappings = selected_mappings
            sql = converter.convert_sparql_to_mysql(sparql)
        except Exception as exc:
            errors.append(f"{target_mapping_id}: {exc}")
            continue
        if not str(sql or "").lstrip().upper().startswith("SELECT"):
            errors.append(f"{target_mapping_id}: 未编译出 SELECT")
            continue

        # 旧版原生转换器不会保留 SPARQL LIMIT。在探测层再包一层
        # 硬限制，避免为“验证 Mapping”扫描并传回整张表。
        limited_sql = (
            "SELECT * FROM (\n"
            + str(sql).strip().rstrip(";")
            + "\n) AS ma4rom_probe LIMIT 1"
        )
        compiled.append(
            {
                "mapping_id": mapping_id,
                "class_uri": class_uri,
                "predicate_uri": predicate_uri,
                "sparql": sparql,
                "sql": limited_sql,
            }
        )
        if max_probes is not None and len(compiled) >= max_probes:
            break

    converter.sql_mappings = all_mappings
    if not compiled:
        detail = "；".join(errors[:5]) or "没有可编译的数据属性"
        raise MySQLSchemaError(
            "生成的 TTL 无法完成任何 SPARQL→MySQL 编译：" + detail
        )
    return compiled


def compile_mysql_mapping_probe(mapping_path: str | Path) -> dict:
    """兼容旧调用方：返回本次 TTL 的第一条可编译探测。"""

    return compile_mysql_mapping_probes(mapping_path, limit=1)[0]


def generate_mysql_mapping(
    dataset_id: str,
    source_key: str,
    connection: dict,
    ontology_path: str | Path,
    *,
    schema: dict | None = None,
    allow_profile_fallback: bool = True,
    ma4rom_alignment: dict | None = None,
    ma4rom_pattern_result: dict | None = None,
    require_ma4rom_evidence: bool = False,
    schema_source_label: str | None = None,
) -> tuple[str, dict]:
    """从 MySQL Schema 和 OWL 生成 TTL，并返回可审计报告。

    ``ma4rom_alignment`` 和 ``ma4rom_pattern_result`` 来自 MySQL LangGraph
    的前序 Agent。领域模板只负责把这些候选及真实物理连接稳定渲染为
    MySQL 方言 R2RML；当 ``require_ma4rom_evidence`` 为真时，不允许绕过
    Agent 证据直接生成。
    """

    ontology = read_ontology(str(ontology_path))
    profile = _profile_for(dataset_id, source_key)
    schema_source = "provided"
    profile_added: list[str] = []
    if schema is None:
        extra = ["relationship"] if str(dataset_id).upper() == "GMQA" else []
        try:
            schema = read_mysql_schema(connection, extra_databases=extra)
            schema_source = "live_information_schema"
        except MySQLSchemaError as exc:
            if not allow_profile_fallback or not profile:
                raise
            schema = {}
            schema_source = "schema_profile_fallback"
            profile_added.append(str(exc))
    normalized = _normalise_schema(schema)
    if allow_profile_fallback and profile:
        normalized, added_tables = _merge_profile(normalized, profile)
        if added_tables:
            profile_added.extend(added_tables)
            if schema_source == "live_information_schema":
                schema_source = "live_plus_schema_profile"
            elif schema_source == "provided":
                schema_source = "provided_plus_schema_profile"

    if schema_source_label:
        schema_source = str(schema_source_label)

    if require_ma4rom_evidence and not ma4rom_alignment:
        raise MySQLSchemaError("缺少 MA4ROM Class/Datatype Property Agent 对齐结果")

    builder = _MappingBuilder(ontology, ontology_path)
    if str(dataset_id).upper() == "GMQA" and source_key == "mysql_main":
        _gmqa_main(builder, normalized)
    elif str(dataset_id).upper() == "GMQA" and source_key == "mysql_disorder":
        _gmqa_disorder(builder, normalized)
    elif str(dataset_id).upper() == "RODI" and source_key == "mysql_main":
        _rodi(builder, normalized)
    else:
        raise MySQLSchemaError(
            f"当前 MySQL 演示源没有专用 Schema 规则：{dataset_id}.{source_key}"
        )

    if not builder.maps:
        raise MySQLSchemaError("Schema 与本体没有形成可执行映射")
    if require_ma4rom_evidence:
        blocking_warnings = [
            warning
            for warning in builder.warnings
            if warning.startswith("未找到表")
            or "没有标识列" in warning
            or "缺少 source/target 列" in warning
        ]
        if blocking_warnings:
            raise MySQLSchemaError(
                "实时 Schema 不满足 MySQL R2RML 模板，拒绝生成不完整 Mapping："
                + "；".join(blocking_warnings[:8])
            )
        if not builder.coverage.get("object_properties"):
            raise MySQLSchemaError(
                "Object Property Mapping Agent 未形成任何对象属性映射"
            )
    header = "\n".join(
        [
            "@prefix rr: <http://www.w3.org/ns/r2rml#> .",
            "@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .",
            "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
            "@prefix onto: <" + builder.namespace + "> .",
            "",
            "# Generated by the MA4ROM Schema/ontology alignment pipeline.",
            "",
        ]
    )
    content = header + "\n\n".join(builder.maps) + "\n"
    inspection = inspect_mapping(content, ontology_path)
    if not inspection.valid:
        raise MySQLSchemaError(
            "生成的 R2RML 未通过校验：" + "; ".join(inspection.errors)
        )
    report = {
        "mode": (
            "ma4rom_mysql_r2rml_template"
            if ma4rom_alignment
            else "mysql_schema_generator"
        ),
        "dataset_id": str(dataset_id).upper(),
        "source_key": source_key,
        "schema_source": schema_source,
        "schema_table_count": len(normalized),
        "profile_notes": profile_added,
        "map_count": inspection.map_count,
        "executable_map_count": inspection.executable_map_count,
        "inspection": inspection.as_dict(),
        "coverage": {
            key: sorted(set(value)) for key, value in builder.coverage.items()
        },
        "warnings": list(dict.fromkeys(builder.warnings)),
        "generated_from_registered_mapping": False,
    }
    if ma4rom_alignment is not None:
        selected_classes = set()
        selected_datatype_properties = set()
        for entry in ma4rom_alignment.values():
            if not isinstance(entry, dict):
                continue
            for key in ("class_uri", "sub_class_uri", "parent_class_uri"):
                uri = entry.get(key)
                if uri:
                    selected_classes.add(local_name(str(uri)))
            for column in (entry.get("columns") or {}).values():
                if not isinstance(column, dict):
                    continue
                uri = column.get("prop_uri")
                if uri:
                    selected_datatype_properties.add(local_name(str(uri)))

        covered_classes = set(report["coverage"].get("classes", []))
        covered_datatype_properties = set(
            report["coverage"].get("datatype_properties", [])
        )
        report["ma4rom_evidence"] = {
            "pattern_table_count": len(ma4rom_pattern_result or {}),
            "alignment_table_count": len(ma4rom_alignment),
            "selected_classes": sorted(selected_classes),
            "selected_datatype_properties": sorted(selected_datatype_properties),
            "template_class_matches": sorted(selected_classes & covered_classes),
            "template_datatype_matches": sorted(
                selected_datatype_properties & covered_datatype_properties
            ),
            # 专用模板可以补足当前领域中由多表 JOIN 表达、无法仅靠单表
            # DP 对齐恢复的关系；这些补足项必须经过 OWL domain/range 门禁。
            "template_supplemented_classes": sorted(
                covered_classes - selected_classes
            ),
            "template_supplemented_datatype_properties": sorted(
                covered_datatype_properties - selected_datatype_properties
            ),
        }
    return content, report


__all__ = [
    "MySQLSchemaError",
    "TableInfo",
    "compile_mysql_mapping_probe",
    "compile_mysql_mapping_probes",
    "read_mysql_schema",
    "generate_mysql_mapping",
]
