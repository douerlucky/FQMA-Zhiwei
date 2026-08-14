#!/usr/bin/env python3
"""FQMA 数据资产一致性审计（只读）。

用途：把「本体能解析」提升为可用于比赛前验收的四层检查：

1. dataset.json 指向的 OWL/TTL 文件是否存在且可解析；
2. 关系库 TTL 中的类、谓词是否真的由该数据源 OWL 声明；
3. 每个关系库 TriplesMap 是否含有可识别的数据来源和所需列；
4. Neo4j 是否声明原生物理图模式且没有绑定 R2RML；
5. 可选地以只读 ``LIMIT 0`` 访问真实 MySQL / PostgreSQL，确认
   Mapping 指向的表、查询和列没有失效。

运行：
    cd backend
    PYTHONPATH=. python utils/audit_semantic_assets.py --check-database

不会写文件、不会写数据库，也不会调用 LLM。
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import psycopg2
import pymysql
from dotenv import load_dotenv
from rdflib import Graph, Namespace, RDF
from rdflib.namespace import OWL


BACKEND_DIR = Path(__file__).resolve().parents[1]
DATA_ROOT = BACKEND_DIR / "data"
RR = Namespace("http://www.w3.org/ns/r2rml#")


@dataclass(frozen=True)
class Finding:
    """一条可定位的审计结果。"""

    severity: str  # PASS / WARN / ERROR
    dataset: str
    asset: str
    message: str


def local_name(value: object) -> str:
    """把 URI 压缩成方便阅读的本地名；仅用于日志，不参与语义判断。"""
    text = str(value)
    return text.rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def turtle_graph(path: Path) -> Graph:
    """统一解析 Turtle，解析失败会抛异常并由调用方记录为 ERROR。"""
    graph = Graph()
    graph.parse(path, format="turtle")
    return graph


def ontology_terms(path: Path) -> tuple[Graph, set[str], set[str]]:
    """读取 OWL，返回类 URI 集和属性 URI 集。"""
    graph = Graph()
    graph.parse(path, format="xml" if path.suffix.lower() != ".ttl" else "turtle")
    classes = {str(term) for term in graph.subjects(RDF.type, OWL.Class)}
    properties = {
        str(term)
        for kind in (OWL.ObjectProperty, OWL.DatatypeProperty)
        for term in graph.subjects(RDF.type, kind)
    }
    return graph, classes, properties


def triples_maps(graph: Graph) -> set:
    """兼容历史 TTL：既接受 a rr:TriplesMap，也接受只有 rr:logicalTable 的写法。"""
    return set(graph.subjects(RDF.type, RR.TriplesMap)) | set(graph.subjects(RR.logicalTable, None))


def template_columns(template: object) -> set[str]:
    """R2RML 模板中的 {column} 也是真实数据库列，不能漏审。"""
    return set(re.findall(r"\{([^{}]+)\}", str(template)))


def required_columns(graph: Graph, triples_map) -> set[str]:
    """汇总 subject/object map 的 rr:column 与模板占位列。"""
    columns: set[str] = set()
    for subject_map in graph.objects(triples_map, RR.subjectMap):
        for template in graph.objects(subject_map, RR.template):
            columns.update(template_columns(template))
    for pom in graph.objects(triples_map, RR.predicateObjectMap):
        for object_map in graph.objects(pom, RR.objectMap):
            columns.update(str(item) for item in graph.objects(object_map, RR.column))
            for template in graph.objects(object_map, RR.template):
                columns.update(template_columns(template))
    return columns


def mapping_semantic_findings(dataset_id: str, mapping_path: Path, ontology_classes: set[str], ontology_properties: set[str]) -> list[Finding]:
    """检查 TTL 的 R2RML 结构，以及它引用的本体术语是否真的存在。"""
    findings: list[Finding] = []
    try:
        graph = turtle_graph(mapping_path)
    except Exception as exc:
        return [Finding("ERROR", dataset_id, str(mapping_path), f"Turtle 无法解析：{exc}")]

    maps = triples_maps(graph)
    if not maps:
        return [Finding("ERROR", dataset_id, str(mapping_path), "没有 rr:TriplesMap 或 rr:logicalTable")]

    for triples_map in maps:
        label = f"{mapping_path.name}::{local_name(triples_map)}"
        logical_tables = list(graph.objects(triples_map, RR.logicalTable))
        if not logical_tables:
            findings.append(Finding("ERROR", dataset_id, label, "TriplesMap 缺少 rr:logicalTable"))
            continue
        for logical_table in logical_tables:
            sources = list(graph.objects(logical_table, RR.tableName)) + list(graph.objects(logical_table, RR.sqlQuery))
            if not sources:
                findings.append(Finding("ERROR", dataset_id, label, "logicalTable 没有 rr:tableName 或 rr:sqlQuery"))
        for subject_map in graph.objects(triples_map, RR.subjectMap):
            for rdf_class in graph.objects(subject_map, RR['class']):
                if str(rdf_class) not in ontology_classes:
                    findings.append(Finding("ERROR", dataset_id, label, f"映射类 {local_name(rdf_class)} 未由当前 OWL 声明"))
        for pom in graph.objects(triples_map, RR.predicateObjectMap):
            for predicate in graph.objects(pom, RR.predicate):
                # rdf:type / 外部 vocab 允许存在；当前项目的业务 URI 必须可在 OWL 找到。
                if str(predicate) in {str(RDF.type)}:
                    continue
                if str(predicate) not in ontology_properties:
                    findings.append(Finding("ERROR", dataset_id, label, f"映射谓词 {local_name(predicate)} 未由当前 OWL 声明"))
    if not any(item.severity == "ERROR" for item in findings):
        findings.append(Finding("PASS", dataset_id, str(mapping_path), f"Turtle/R2RML 结构与 OWL 术语一致（{len(maps)} 个 TriplesMap）"))
    return findings


def quote_identifier(name: str, engine: str) -> str:
    """只允许由 TTL 给出的普通标识符，逐段引用避免把表名当 SQL 拼接。"""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", name):
        raise ValueError(f"不安全或不支持的 rr:tableName：{name!r}")
    quote = "`" if engine == "MySQL" else '"'
    return ".".join(f"{quote}{part}{quote}" for part in name.split("."))


def inspect_relational_source(cursor, engine: str, graph: Graph, triples_map) -> tuple[set[str], str, bool]:
    """验证表/SQL、返回真实输出列，并用 LIMIT 1 确认数据源不是空壳。"""
    logical_table = next(graph.objects(triples_map, RR.logicalTable))
    sql_query = next(iter(graph.objects(logical_table, RR.sqlQuery)), None)
    table_name = next(iter(graph.objects(logical_table, RR.tableName)), None)
    if sql_query is not None:
        source = str(sql_query).strip().rstrip(";")
        cursor.execute(f"SELECT * FROM ({source}) AS fqma_asset_audit LIMIT 0")
        columns = {column[0] for column in cursor.description}
        cursor.execute(f"SELECT 1 FROM ({source}) AS fqma_asset_audit LIMIT 1")
        return columns, "sqlQuery", cursor.fetchone() is not None
    if table_name is not None:
        source = quote_identifier(str(table_name), engine)
        cursor.execute(f"SELECT * FROM {source} LIMIT 0")
        columns = {column[0] for column in cursor.description}
        cursor.execute(f"SELECT 1 FROM {source} LIMIT 1")
        return columns, "tableName", cursor.fetchone() is not None
    raise ValueError("关系型 TriplesMap 没有 SQL 数据来源")


def database_connection(database: dict):
    """从 manifest + .env 创建只读审计连接；不依赖当前激活数据源。"""
    engine = database["engine"]
    overrides = database.get("connection", {}) or {}
    def value(field: str, default=None):
        env_name = str(overrides.get(f"{field}_env", "")).strip()
        return os.getenv(env_name) or overrides.get(field, default)
    if engine == "MySQL":
        return pymysql.connect(
            host=value("host", "127.0.0.1"), port=int(value("port", 3306)),
            user=value("user", ""), password=value("password", ""),
            database=database["database"], charset="utf8mb4",
        )
    if engine == "PostgreSQL":
        return psycopg2.connect(
            host=value("host", "127.0.0.1"), port=int(value("port", 5432)),
            user=value("user", ""), password=value("password", ""),
            dbname=database["database"],
        )
    raise ValueError(f"不支持的数据库引擎：{engine}")


def database_findings(dataset_id: str, dataset_dir: Path, source_key: str, database: dict) -> list[Finding]:
    """用实际数据库校验该 source 下每一份 TTL 的数据源和列。"""
    findings: list[Finding] = []
    mapping_entries = database.get("mappings", [])
    if database["engine"] == "Neo4j":
        if mapping_entries:
            return [Finding("ERROR", dataset_id, source_key, "Neo4j 不允许绑定 R2RML Mapping")]
        schema = database.get("native_schema")
        if not isinstance(schema, dict) or not isinstance(schema.get("labels"), dict):
            return [Finding("ERROR", dataset_id, source_key, "Neo4j 缺少 native_schema.labels")]
        return [Finding(
            "PASS",
            dataset_id,
            source_key,
            f"Neo4j 使用原生图模式（{len(schema['labels'])} 个标签），未绑定 Mapping",
        )]
    if not mapping_entries:
        return [Finding("WARN", dataset_id, source_key, "数据库没有 Mapping 配置")]
    try:
        connection = database_connection(database)
    except Exception as exc:
        return [Finding("ERROR", dataset_id, source_key, f"无法连接 {database['engine']} / {database['database']}：{exc}")]

    try:
        cursor = connection.cursor()
        for entry in mapping_entries:
            relative_path = entry["path"] if isinstance(entry, dict) else entry
            mapping_path = dataset_dir / relative_path
            graph = turtle_graph(mapping_path)
            for triples_map in triples_maps(graph):
                label = f"{source_key}/{mapping_path.name}::{local_name(triples_map)}"
                try:
                    columns, source_kind, has_rows = inspect_relational_source(cursor, database["engine"], graph, triples_map)
                    expected_columns = required_columns(graph, triples_map)
                    if columns and (missing := expected_columns - columns):
                        findings.append(Finding("ERROR", dataset_id, label, f"{source_kind} 可执行，但缺少 Mapping 所需列：{sorted(missing)}"))
                    else:
                        findings.append(Finding("PASS", dataset_id, label, f"真实 {database['engine']} {source_kind} 可访问，Mapping 所需列齐全"))
                        if not has_rows:
                            findings.append(Finding("WARN", dataset_id, label, "结构正确，但当前真实数据源为 0 行；不会产生 RDF 实例"))
                except Exception as exc:
                    findings.append(Finding("ERROR", dataset_id, label, f"真实数据库验证失败：{exc}"))
    finally:
        if connection:
            connection.close()
    return findings


def audit_dataset(dataset_dir: Path, check_database: bool) -> list[Finding]:
    """审计一个 dataset.json；所有路径均相对数据源目录解析。"""
    manifest = json.loads((dataset_dir / "dataset.json").read_text(encoding="utf-8"))
    dataset_id = str(manifest["id"]).upper()
    findings: list[Finding] = []
    ontology_path = dataset_dir / manifest["ontology"]["path"]
    if not ontology_path.is_file():
        return [Finding("ERROR", dataset_id, str(ontology_path), "dataset.json 指向的 OWL 文件不存在")]
    try:
        _, classes, properties = ontology_terms(ontology_path)
        findings.append(Finding("PASS", dataset_id, str(ontology_path), f"OWL 可解析：{len(classes)} 类、{len(properties)} 属性"))
    except Exception as exc:
        return [Finding("ERROR", dataset_id, str(ontology_path), f"OWL 无法解析：{exc}")]

    for source_key, database in manifest["databases"].items():
        if database["engine"] == "Neo4j":
            findings.extend(
                database_findings(dataset_id, dataset_dir, source_key, database)
            )
        for entry in database.get("mappings", []):
            relative_path = entry["path"] if isinstance(entry, dict) else entry
            mapping_path = dataset_dir / relative_path
            if not mapping_path.is_file():
                findings.append(Finding("ERROR", dataset_id, str(mapping_path), f"{source_key} 在 dataset.json 中声明，但文件不存在"))
                continue
            findings.extend(mapping_semantic_findings(dataset_id, mapping_path, classes, properties))
        if check_database and database["engine"] != "Neo4j":
            findings.extend(database_findings(dataset_id, dataset_dir, source_key, database))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="只读审计 FQMA 的 OWL、关系库 R2RML 与 Neo4j 原生图模式")
    parser.add_argument("--check-database", action="store_true", help="额外连接真实关系数据库执行零行校验")
    parser.add_argument("--dataset", action="append", help="只审计指定数据源 ID，可重复传入")
    args = parser.parse_args()
    load_dotenv(BACKEND_DIR / ".env")

    requested = {item.upper() for item in (args.dataset or [])}
    dataset_dirs = [path.parent for path in sorted(DATA_ROOT.glob("*/dataset.json"))]
    if requested:
        dataset_dirs = [path for path in dataset_dirs if path.name.upper() in requested]
    if not dataset_dirs:
        print("没有匹配的数据源。")
        return 2

    findings = [item for dataset_dir in dataset_dirs for item in audit_dataset(dataset_dir, args.check_database)]
    for item in findings:
        print(f"[{item.severity:<5}] {item.dataset:<5} | {item.asset} | {item.message}")

    counts = Counter(item.severity for item in findings)
    print("\n审计汇总：" + "，".join(f"{kind}={counts[kind]}" for kind in ("PASS", "WARN", "ERROR")))
    return 1 if counts["ERROR"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
