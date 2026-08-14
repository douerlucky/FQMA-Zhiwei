"""MA4ROM 的 MySQL LangGraph 入口。

该入口保留 MA4ROM 的 Schema 模式识别、Class/Datatype Property 对齐和
Object Property 对齐流程，只把最终 R2RML 渲染替换为 MySQL 方言的领域模板。
模板读取本次任务的 live information_schema、OWL 和前序 Agent 证据；不会
读取已登记 TTL，也不会在数据库不可达时伪造 Schema。
"""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import time
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from candidate_generation import generate_candidates
from classify_agent import classify_agent, classify_rule
from config import ONTOLOGY_PATH, OUTPUT_DIR, OUTPUT_MAPPING_FILENAME
from DPMapping.data_property_mapping_agent import run_data_property_mapping
from mysql_mapping_generator import (
    MySQLSchemaError,
    TableInfo,
    generate_mysql_mapping,
    read_mysql_schema,
)
from utils.llm_metrics import reset_llm_metrics, snapshot_llm_metrics
from utils.ontology_utils import read_ontology


class MySQLPipelineState(TypedDict, total=False):
    started_at: float
    connection: dict[str, Any]
    raw_schema: dict[str, TableInfo]
    schema: dict[str, Any]
    ontology: dict[str, Any]
    rule_patterns: dict[str, str]
    agent_patterns: dict[str, Any]
    pattern_result: dict[str, str]
    candidates: dict[str, Any]
    alignment: dict[str, Any]
    mapping_content: str
    generation_report: dict[str, Any]
    output_ttl: str


def _banner(step: str, title: str) -> None:
    print(f"\n{'=' * 60}")
    print(f"  Step {step}: {title}")
    print(f"{'=' * 60}\n")


def _save_json(value: Any, filename: str) -> None:
    path = Path(OUTPUT_DIR) / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(f"  → 已保存: {path}")


def _connection_from_env() -> dict[str, Any]:
    return {
        "engine": "MySQL",
        "host": os.getenv("MYSQLHOST", "127.0.0.1"),
        "port": int(os.getenv("MYSQLPORT", "3306")),
        "user": os.getenv("MYSQLUSER", ""),
        "password": os.getenv("MYSQLPASSWORD", ""),
        "database": os.getenv("MYSQLDATABASE", ""),
    }


def _extra_databases(dataset_id: str, connection: dict[str, Any]) -> list[str]:
    explicit = [
        item.strip()
        for item in os.getenv("MAMG_MYSQL_EXTRA_DATABASES", "").split(",")
        if item.strip()
    ]
    if explicit:
        return explicit
    # GMQA 的关系投影表位于同一 MySQL 实例的 relationship 库。
    if dataset_id.upper() == "GMQA" and connection.get("database") != "relationship":
        return ["relationship"]
    return []


def _ma4rom_schema(raw_schema: dict[str, TableInfo]) -> dict[str, Any]:
    """把 MySQL 元数据转换为 MA4ROM 原生 Schema 契约。"""

    name_counts = Counter(item.table.lower() for item in raw_schema.values())

    def table_key(item: TableInfo) -> str:
        if name_counts[item.table.lower()] == 1:
            return item.table
        return item.qualified_name

    lookup = {
        (item.database.lower(), item.table.lower()): table_key(item)
        for item in raw_schema.values()
    }
    result: dict[str, Any] = {}
    for item in raw_schema.values():
        foreign_keys = []
        for raw_fk in item.foreign_keys:
            fk = dict(raw_fk)
            ref_db = str(
                fk.get("references_database")
                or fk.get("referenced_table_schema")
                or item.database
            )
            ref_table = str(
                fk.get("references_table")
                or fk.get("referenced_table_name")
                or ""
            )
            resolved_ref = lookup.get(
                (ref_db.lower(), ref_table.lower()), ref_table
            )
            foreign_keys.append(
                {
                    "constraint_name": fk.get("constraint_name") or "",
                    "column": fk.get("column") or fk.get("column_name"),
                    "references_table": resolved_ref,
                    "references_column": (
                        fk.get("references_column")
                        or fk.get("referenced_column_name")
                    ),
                }
            )
        result[table_key(item)] = {
            "database": item.database,
            "table": item.table,
            "columns": dict(item.columns),
            "primary_key": list(item.primary_key),
            "foreign_keys": foreign_keys,
        }
    return result


def init_agent(_: MySQLPipelineState) -> MySQLPipelineState:
    _banner("0", "MySQL Schema 与领域本体初始化")
    reset_llm_metrics()
    connection = _connection_from_env()
    dataset_id = os.getenv("MAMG_DATASET_ID", "GMQA")
    raw_schema = read_mysql_schema(
        connection,
        extra_databases=_extra_databases(dataset_id, connection),
    )
    schema = _ma4rom_schema(raw_schema)
    ontology = read_ontology(ONTOLOGY_PATH)
    print(f"  数据库引擎: MySQL")
    print(f"  主数据库: {connection['database']}")
    print(f"  live information_schema: {len(schema)} 张表")
    print(f"  OWL Classes: {len(ontology.get('classes', []))}")
    return {
        "started_at": time.time(),
        "connection": connection,
        "raw_schema": raw_schema,
        "schema": schema,
        "ontology": ontology,
    }


def pattern_recognition_agent(state: MySQLPipelineState) -> MySQLPipelineState:
    _banner("2", "Pattern Recognition Agent：SE / SH / SR")
    schema = state["schema"]
    rule_patterns = classify_rule(schema)
    agent_patterns = classify_agent(schema)
    pattern_result = {}
    disagreements = []
    for table, rule_pattern in rule_patterns.items():
        agent_pattern = str((agent_patterns.get(table) or {}).get("type") or "")
        # MA4ROM 的结构硬约束优先：LLM 与 PK/FK 结构冲突时保留规则结果，
        # 同时把分歧写入审计报告，避免模型把普通表误判为继承/关系表。
        selected = agent_pattern if agent_pattern == rule_pattern else rule_pattern
        pattern_result[table] = selected
        if agent_pattern and agent_pattern != rule_pattern:
            disagreements.append(
                {"table": table, "rule": rule_pattern, "llm": agent_pattern}
            )
    print(f"  完成 {len(pattern_result)} 张表模式识别")
    print(f"  结构规则与 LLM 分歧: {len(disagreements)} 张表")
    _save_json(
        {
            "rule": rule_patterns,
            "agent": agent_patterns,
            "selected": pattern_result,
            "disagreements": disagreements,
        },
        "pattern_result.json",
    )
    return {
        "rule_patterns": rule_patterns,
        "agent_patterns": agent_patterns,
        "pattern_result": pattern_result,
    }


def class_datatype_mapping_agent(
    state: MySQLPipelineState,
) -> MySQLPipelineState:
    _banner("5", "Class / Datatype Property Mapping Agent")
    candidates = generate_candidates(
        state["schema"], state["pattern_result"], state["ontology"]
    )
    alignment = run_data_property_mapping(candidates)
    print(f"  候选表: {len(candidates)}；完成对齐: {len(alignment)}")
    _save_json(candidates, "dp_mapping_candidates.json")
    _save_json(alignment, "final_alignment.json")
    return {"candidates": candidates, "alignment": alignment}


def object_property_and_template_agent(
    state: MySQLPipelineState,
) -> MySQLPipelineState:
    _banner("8", "Object Property Mapping Agent 与 MySQL 模板规划")
    dataset_id = os.getenv("MAMG_DATASET_ID", "GMQA")
    source_key = os.getenv("MAMG_SOURCE_KEY", "mysql_main")
    content, report = generate_mysql_mapping(
        dataset_id,
        source_key,
        state["connection"],
        ONTOLOGY_PATH,
        schema=state["raw_schema"],
        allow_profile_fallback=False,
        ma4rom_alignment=state["alignment"],
        ma4rom_pattern_result=state["pattern_result"],
        require_ma4rom_evidence=True,
        schema_source_label="live_information_schema",
    )
    print(
        "  OWL domain/range 门禁后生成计划: "
        f"{report['map_count']} 个 TriplesMap，"
        f"{len(report['coverage'].get('object_properties', []))} 个对象属性"
    )
    return {"mapping_content": content, "generation_report": report}


def r2rml_template_generation_agent(
    state: MySQLPipelineState,
) -> MySQLPipelineState:
    _banner("10", "MySQL R2RML Template Generation Agent")
    metrics = snapshot_llm_metrics()
    if os.getenv("MA4ROM_REQUIRE_SUCCESSFUL_LLM", "true").lower() in {
        "1",
        "true",
        "yes",
        "on",
    } and int(metrics.get("llm_calls", 0)) < 1:
        raise MySQLSchemaError(
            "MA4ROM 未完成任何成功的 LLM Agent 调用，拒绝把规则回退结果登记为智能化映射"
        )

    output_path = Path(OUTPUT_DIR) / OUTPUT_MAPPING_FILENAME
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(state["mapping_content"], encoding="utf-8")

    report = dict(state["generation_report"])
    report.update(
        {
            "workflow": "MA4ROM LangGraph",
            "database_engine": "MySQL",
            "llm_metrics": metrics,
            "elapsed_seconds": round(
                time.time() - float(state.get("started_at", time.time())), 3
            ),
            "template_stage": "MySQL R2RML Template Generation",
        }
    )
    _save_json(report, "ma4rom_run_report.json")
    print(f"  → 映射已保存: {output_path}")
    print(
        "  → 实际 LLM 调用: "
        f"{metrics.get('llm_calls', 0)} 次；"
        f"Token: {metrics.get('total_tokens', 0)}"
    )
    print(
        "  LangGraph Pipeline 完成！总耗时: "
        f"{report['elapsed_seconds']:.1f} 秒"
    )
    return {
        "generation_report": report,
        "output_ttl": str(output_path),
    }


def build_graph():
    builder = StateGraph(MySQLPipelineState)
    builder.add_node("init_agent", init_agent)
    builder.add_node("pattern_recognition_agent", pattern_recognition_agent)
    builder.add_node(
        "class_datatype_mapping_agent", class_datatype_mapping_agent
    )
    builder.add_node(
        "object_property_and_template_agent", object_property_and_template_agent
    )
    builder.add_node(
        "r2rml_template_generation_agent", r2rml_template_generation_agent
    )
    builder.set_entry_point("init_agent")
    builder.add_edge("init_agent", "pattern_recognition_agent")
    builder.add_edge("pattern_recognition_agent", "class_datatype_mapping_agent")
    builder.add_edge(
        "class_datatype_mapping_agent", "object_property_and_template_agent"
    )
    builder.add_edge(
        "object_property_and_template_agent", "r2rml_template_generation_agent"
    )
    builder.add_edge("r2rml_template_generation_agent", END)
    return builder.compile()


def main() -> None:
    Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
    build_graph().invoke({"started_at": time.time()})


if __name__ == "__main__":
    main()
