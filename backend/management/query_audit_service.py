"""查询审计记录与准确率统计。

运行日志与“是否答对”是两种不同的事实：系统可以自动记录执行是否成功，
但只有金标或人工核验才能声明答案正确。本模块把两者分开保存和统计，避免
把“返回了结果”误报成“回答正确”。
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fqma_engine import config


AUDIT_DIRECTORY = config.BACKEND_DIR / "runtime"
AUDIT_FILE = AUDIT_DIRECTORY / "query_audit.jsonl"
SNAPSHOT_FILE = AUDIT_DIRECTORY / "query_accuracy_snapshots.jsonl"
MAX_AUDIT_RECORDS = 2_000
_LOCK = threading.Lock()


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(f"{path.suffix}.tmp")
    payload = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        for record in records[-MAX_AUDIT_RECORDS:]
    )
    temporary_path.write_text(payload, encoding="utf-8")
    temporary_path.replace(path)


def _compact_text(value: Any, limit: int = 8_000) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else f"{text[:limit]}\n…（审计内容已截断）"


def _status_for_result(result: dict[str, Any], trace_messages: list[str]) -> str:
    if not result.get("success"):
        return "failed"
    if result.get("answer_complete") is False or result.get("aggregation_warnings"):
        return "incomplete"
    # Do not search for the words “修复后”: the policy sentence itself says
    # “每次修复后都会复检” and used to mark an untouched query as repaired.
    # Only a structured run with an actually applied candidate is evidence.
    repaired = any(
        run.get("status") == "repaired"
        and bool(run.get("applied_change"))
        for run in _semantic_repair_runs(trace_messages)
    )
    return "repaired" if repaired else "success"


def append_trace_message(trace_messages: list[str], message: Any) -> str:
    """Append one non-empty request-local workflow event in arrival order."""
    text = str(message or "").strip()
    if text:
        trace_messages.append(text)
    return text


def attach_execution_trace(
    result: dict[str, Any],
    trace_messages: list[str],
) -> dict[str, Any]:
    """Attach the ordered request-local workflow trace to a result.

    Socket.IO is transient: once a browser reloads or opens a locally cached
    query, those events no longer exist.  The final result therefore carries
    the same ordered messages that were shown live.  This is presentation
    evidence only and never participates in planning, repair, or execution.
    """
    if not isinstance(result, dict):
        return result
    result["execution_trace"] = [
        str(message).strip() for message in trace_messages if str(message).strip()
    ]
    return result


def _semantic_repair_runs(trace_messages: list[str]) -> list[dict[str, Any]]:
    """Summarise repair attempts without replacing their verbatim trace.

    Each summary is keyed by the subquery currently announced by the workflow.
    It lets the audit page distinguish an initially valid query from a query
    that only passed after one or more repair attempts.
    """
    current_subquery: int | None = None
    runs: dict[int, dict[str, Any]] = {}

    def ensure(subquery_id: int) -> dict[str, Any]:
        return runs.setdefault(
            subquery_id,
            {
                "subquery_id": subquery_id,
                "status": "checking",
                "attempts": 0,
                "had_conflict": False,
                "applied_change": False,
                "events": [],
            },
        )

    for raw_message in trace_messages:
        message = str(raw_message or "").strip()
        if not message:
            continue
        subquery_match = re.search(
            r"(?:正在处理第|正在生成第|第)\s*(\d+)\s*个(?:子查询|\s*SPARQL)",
            message,
        )
        if subquery_match:
            current_subquery = int(subquery_match.group(1))

        is_repair_event = "【语义修复｜" in message
        is_iteration_event = bool(
            re.search(r"语义不合规，进行第\s*\d+\s*次迭代修复", message)
        )
        is_validation_event = "检查结果:" in message
        is_completion_event = bool(
            re.search(r"第\s*\d+\s*个子查询的第\s*\d+\s*次修复完成", message)
        )
        if current_subquery is None or not (
            is_repair_event
            or is_iteration_event
            or is_validation_event
            or is_completion_event
        ):
            continue

        run = ensure(current_subquery)
        if is_repair_event or is_completion_event:
            run["events"].append(_compact_text(message, 4_000))

        if "【语义修复｜检测】" in message or "检查结果: 不合规" in message:
            run["had_conflict"] = True
            run["status"] = "conflict"

        iteration_match = re.search(
            r"语义不合规，进行第\s*(\d+)\s*次迭代修复",
            message,
        )
        if iteration_match:
            run["had_conflict"] = True
            run["attempts"] = max(run["attempts"], int(iteration_match.group(1)))
            run["status"] = "repairing"

        completed_match = re.search(
            r"第\s*\d+\s*个子查询的第\s*(\d+)\s*次修复完成",
            message,
        )
        if completed_match:
            run["attempts"] = max(run["attempts"], int(completed_match.group(1)))
            run["applied_change"] = True
            run["status"] = "repaired"

        # A deterministic generation-stage rewrite and a uniquely verified
        # zero-row rewrite are real adopted changes even though they do not use
        # the iterative LLM repair node. Their tag proves adoption, but it must
        # not manufacture a numbered LLM repair attempt.
        event_tag_match = re.search(r"【语义修复｜([^】]+)】", message)
        event_tag = event_tag_match.group(1) if event_tag_match else ""
        if event_tag.endswith("后") and event_tag != "修复后复检":
            run["applied_change"] = True
            run["status"] = "repaired"

        if "【语义修复｜上限】" in message:
            run["status"] = "degraded"
        elif "【语义修复｜修复后复检】" in message:
            run["status"] = "repaired" if run["applied_change"] else "passed"
        elif "检查结果: 合规" in message:
            run["status"] = "repaired" if run["applied_change"] else "passed"
        elif "【语义修复｜初始校验】" in message and not run["had_conflict"]:
            run["status"] = "passed"

    return [runs[key] for key in sorted(runs)]


def build_query_audit(
    *,
    question: str,
    result: dict[str, Any],
    dataset: str,
    model: str,
    username: str,
    duration_ms: float,
    trace_messages: list[str],
    backend_instance_id: str | None = None,
) -> dict[str, Any]:
    """Create one safe, compact audit event from a completed query run."""
    # API callers pass the live trace explicitly.  Replayers and offline tools
    # may only have the persisted result, so accept that as the canonical
    # fallback instead of silently manufacturing an all-passed history.
    canonical_trace = [
        str(message).strip()
        for message in (
            trace_messages or list(result.get("execution_trace") or [])
        )
        if str(message).strip()
    ]
    subqueries = list(result.get("subqueries") or [])
    sparql_queries = [
        _compact_text(item.get("generated_sparql"))
        for item in subqueries
        if item.get("generated_sparql")
    ]
    converted_queries = [
        _compact_text(value)
        for value in (result.get("converted_queries") or [])
        if value
    ]
    routes = list(result.get("routed_sources") or [])
    repair_messages = [
        _compact_text(message, 2_000)
        for message in canonical_trace
        if "语义修复" in message
    ]
    repair_runs = _semantic_repair_runs(canonical_trace)
    result_rows = sum(
        len(rows) for rows in (result.get("results") or {}).values()
        if isinstance(rows, list)
    )

    steps = [
        {
            "no": "01",
            "name": "查询规划",
            "meta": f"{len(subqueries)} 个子查询",
            "description": "查询规划智能体完成自然语言拆分与依赖排序。",
        },
        {
            "no": "02",
            "name": "本体 SPARQL",
            "meta": f"{len(sparql_queries)} 条最终 SPARQL",
            "code": "\n\n".join(sparql_queries),
            "description": "本次查询未生成 SPARQL。",
        },
        {
            "no": "03",
            "name": "语义修复",
            "meta": "开启" if result.get("run_options", {}).get("use_repair") else "关闭",
            "code": "\n\n".join(repair_messages),
            "description": "本次没有采用语义修复候选。",
        },
        {
            "no": "04",
            "name": "数据源路由与执行",
            "meta": "、".join(
                f"{route.get('source', '未知来源')} · {route.get('adapter', 'native')}"
                for route in routes
            ) or "未完成数据源路由",
            "code": "\n\n".join(converted_queries),
            "description": "本次没有可审计的 SQL / Cypher / Ontop 查询。",
        },
        {
            "no": "05",
            "name": "结果聚合",
            "meta": (
                f"{result_rows} 条分库记录 · "
                f"{int(result.get('valid_joint_answer_count') or 0)} 条有效联合答案 · "
                f"{len(result.get('degraded_subqueries') or [])} 个降级子查询"
            ),
            "description": _compact_text(result.get("explanation")) or "结果已完成聚合。",
        },
    ]
    return {
        "id": f"Q-{uuid.uuid4().hex[:12].upper()}",
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
        "question": _compact_text(question, 2_000),
        "dataset": dataset,
        "model": model or "默认模型",
        "username": username,
        "backend_instance_id": str(backend_instance_id or ""),
        "duration_ms": round(float(duration_ms), 1),
        "status": _status_for_result(result, canonical_trace),
        "success": bool(result.get("success")),
        "evaluation": {"is_correct": None, "reviewed_at": None, "reviewed_by": None},
        "semantic_repairs": repair_runs,
        "steps": steps,
    }


def record_query_audit(event: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        records = _read_jsonl(AUDIT_FILE)
        records.append(event)
        _write_jsonl(AUDIT_FILE, records)
    return event


def list_query_audits(limit: int) -> list[dict[str, Any]]:
    safe_limit = max(1, min(int(limit), 100))
    with _LOCK:
        records = _read_jsonl(AUDIT_FILE)
    return list(reversed(records[-safe_limit:]))


def query_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    completed = len(records)
    successful = sum(1 for item in records if item.get("success"))
    evaluated = [
        item for item in records
        if isinstance(item.get("evaluation", {}).get("is_correct"), bool)
    ]
    correct = sum(
        1 for item in evaluated if item["evaluation"]["is_correct"] is True
    )
    durations = [float(item.get("duration_ms") or 0) for item in records]
    return {
        "sample_size": completed,
        "successful_count": successful,
        "success_rate": successful / completed if completed else None,
        "evaluated_count": len(evaluated),
        "correct_count": correct,
        "accuracy": correct / len(evaluated) if evaluated else None,
        "average_duration_ms": sum(durations) / completed if completed else None,
    }


def record_accuracy_snapshot(sample_size: int, actor: str) -> dict[str, Any]:
    records = list_query_audits(sample_size)
    snapshot = {
        "id": f"A-{uuid.uuid4().hex[:10].upper()}",
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
        "sample_size": max(1, min(int(sample_size), 100)),
        "actor": actor,
        "metrics": query_metrics(records),
    }
    with _LOCK:
        snapshots = _read_jsonl(SNAPSHOT_FILE)
        snapshots.append(snapshot)
        _write_jsonl(SNAPSHOT_FILE, snapshots)
    return snapshot


def update_evaluation(query_id: str, is_correct: bool, actor: str) -> dict[str, Any]:
    with _LOCK:
        records = _read_jsonl(AUDIT_FILE)
        target = next((item for item in records if item.get("id") == query_id), None)
        if target is None:
            raise ValueError("查询审计记录不存在")
        target["evaluation"] = {
            "is_correct": bool(is_correct),
            "reviewed_at": datetime.now().isoformat(timespec="seconds"),
            "reviewed_by": actor,
        }
        _write_jsonl(AUDIT_FILE, records)
    return target
