"""MA4ROM 后台任务运行器。

它将 MA4ROM 作为独立子进程启动，持续收集标准输出，供前端轮询日志与进度。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from rdflib import Graph

from fqma_engine import config
from utils.mapping_contract import (
    inspect_mapping,
    ontology_namespace,
    resource_base,
)
from utils.ma4rom.mysql_mapping_generator import (
    compile_mysql_mapping_probes,
    read_mysql_schema,
)


MA4ROM_ROOT = Path(__file__).resolve().parent / "ma4rom"
RUNTIME_ROOT = MA4ROM_ROOT / "runtime"
CACHE_ROOT = RUNTIME_ROOT / "_cache" / "v1"
CACHE_FORMAT_VERSION = "ma4rom-mysql-cache-v1"
JOBS = {}
JOBS_LOCK = threading.Lock()
JOB_PROCESSES = {}
CACHE_LOCKS = {}
CACHE_LOCKS_GUARD = threading.Lock()
MAX_JOB_LOG_LINES = 2000

# MA4ROM 共 0~10 个主步骤；进度用于界面反馈，不代表精确剩余时间。
STEP_PROGRESS = {
    "0": 5,
    "1": 12,
    "2": 21,
    "3": 30,
    "4": 40,
    "5": 50,
    "6": 61,
    "7": 71,
    "8": 80,
    "9": 88,
    "10": 95,
}


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _update_job(job_id, **values):
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(values)


def _append_log(job_id, line):
    text = str(line).rstrip()
    if not text:
        return
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job["logs"].append(text)
        # 避免长任务日志无限占用内存，界面保留最新 2000 行。
        job["logs"] = job["logs"][-MAX_JOB_LOG_LINES:]
        for step, progress in STEP_PROGRESS.items():
            if f"Step {step}:" in text:
                job["progress"] = max(job["progress"], progress)
                job["current_step"] = text.strip("= ")
                break


def _normalise_log_lines(lines) -> list[str]:
    """Return display-safe log lines without inventing historical execution."""

    if not isinstance(lines, (list, tuple)):
        return []
    return [
        text
        for text in (str(line).rstrip() for line in lines)
        if text
    ][-MAX_JOB_LOG_LINES:]


def _snapshot_job_logs(job_id) -> list[str]:
    """Capture the actual first-generation trace before publishing a cache entry."""

    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return _normalise_log_lines((job or {}).get("logs", []))


def _replace_job_logs(job_id, lines) -> None:
    """Replace the visible console with a cached trace plus the current verification."""

    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job:
            job["logs"] = _normalise_log_lines(lines)


def _legacy_cache_report_replay(report: dict) -> list[str]:
    """Provide a truthful fallback for pre-log-persistence cache entries.

    Older cache records contain the audited report but did not persist child-process
    stdout.  We must not fabricate that missing trace; this concise replay is built
    solely from values that are actually present in the cached report.
    """

    metrics = report.get("llm_metrics") or {}
    candidate = report.get("candidate") or {}
    coverage = report.get("coverage") or {}
    verification = report.get("query_verification") or {}
    map_count = report.get("map_count") or candidate.get("map_count") or 0
    object_properties = len(coverage.get("object_properties") or [])
    llm_calls = int(metrics.get("llm_calls") or 0)
    elapsed = report.get("elapsed_seconds")
    lines = [
        "[CACHE REPLAY] 旧缓存未保存逐行生成日志；以下为缓存审计报告中的真实摘要。",
        "[MA4ROM] Schema 来源：{}；生成 {} 个 TriplesMap，覆盖 {} 个对象属性；实际 LLM 调用 {} 次。".format(
            report.get("schema_source") or "未知",
            map_count,
            object_properties,
            llm_calls,
        ),
    ]
    if elapsed is not None:
        lines.append(f"[MA4ROM] 首次生成耗时：{elapsed} 秒。")
    if verification.get("status") == "passed":
        lines.append(
            "[PASS] 缓存写入前已通过 R2RML 校验、SPARQL→SQL 编译和真实数据库探测。"
        )
    return lines


def get_job(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return deepcopy(job) if job else None


class MappingGenerationCancelled(RuntimeError):
    """Raised inside a MA4ROM worker when an admin cancels the job."""


def _cancel_requested(job_id) -> bool:
    with JOBS_LOCK:
        return bool(JOBS.get(job_id, {}).get("cancel_requested"))


def _raise_if_cancel_requested(job_id) -> None:
    if _cancel_requested(job_id):
        raise MappingGenerationCancelled("MA4ROM 映射生成已被管理员取消")


def _set_job_process(job_id, process) -> None:
    with JOBS_LOCK:
        JOB_PROCESSES[job_id] = process


def _clear_job_process(job_id) -> None:
    with JOBS_LOCK:
        JOB_PROCESSES.pop(job_id, None)


def cancel_job(job_id):
    """Request cancellation for a running mapping generation job.

    The worker still owns final cleanup so a cancelled job never falls through
    to Mapping registration or a misleading "failed" state.
    """

    process = None
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return None
        if job.get("status") in {"completed", "failed", "cancelled"}:
            return deepcopy(job)
        job["cancel_requested"] = True
        job["status"] = "cancelling"
        job["current_step"] = "正在取消映射生成任务"
        job["error"] = None
        process = JOB_PROCESSES.get(job_id)

    _append_log(job_id, "[CANCEL] 管理员已请求取消本次 MA4ROM 映射生成任务。")
    if process is not None and process.poll() is None:
        try:
            process.terminate()
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        except Exception as exc:
            _append_log(job_id, f"[WARN] 终止 MA4ROM 子进程时出现异常：{exc}")
    return get_job(job_id)


def _env_flag(name: str, default: bool = True) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _cache_lock(cache_key: str) -> threading.Lock:
    """Return the process-local lock for one immutable cache identity."""

    with CACHE_LOCKS_GUARD:
        return CACHE_LOCKS.setdefault(cache_key, threading.Lock())


def _canonical_mysql_schema(connection: dict, dataset_id: str) -> list[dict]:
    """Read and normalize the live schema without including any credentials."""

    extra_databases = ["relationship"] if dataset_id.upper() == "GMQA" else []
    schema = read_mysql_schema(connection, extra_databases=extra_databases)
    normalized = []
    for key in sorted(schema):
        table = schema[key]
        foreign_keys = []
        for raw_fk in list(table.foreign_keys or []):
            foreign_keys.append(
                {
                    str(name): str(value or "")
                    for name, value in sorted(dict(raw_fk).items())
                }
            )
        normalized.append(
            {
                "database": str(table.database),
                "table": str(table.table),
                "columns": [
                    [str(name), str(sql_type)]
                    for name, sql_type in table.columns.items()
                ],
                "primary_key": [str(value) for value in table.primary_key],
                "foreign_keys": sorted(
                    foreign_keys,
                    key=lambda item: json.dumps(
                        item, ensure_ascii=False, sort_keys=True
                    ),
                ),
            }
        )
    return normalized


def _ma4rom_pipeline_sha256() -> str:
    """Fingerprint executable MA4ROM Python code so code changes invalidate cache."""

    digest = hashlib.sha256()
    for path in sorted(MA4ROM_ROOT.rglob("*.py")):
        if RUNTIME_ROOT in path.parents or "__pycache__" in path.parts:
            continue
        digest.update(path.relative_to(MA4ROM_ROOT).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _mysql_cache_identity(
    dataset_id: str,
    source_key: str,
    connection: dict,
    ontology_path: Path,
    llm_settings: dict,
) -> tuple[str, dict]:
    """Build a content identity from live Schema, OWL, code and Agent settings."""

    schema = _canonical_mysql_schema(connection, dataset_id)
    schema_json = json.dumps(
        schema, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    settings = {
        "classify_max_workers": os.getenv("MA4ROM_CLASSIFY_MAX_WORKERS", "3"),
        "classify_batch_size": os.getenv("MA4ROM_CLASSIFY_BATCH_SIZE", "7"),
        "dp_max_workers": os.getenv("MA4ROM_DP_MAX_WORKERS", "4"),
        "dp_llm_max_calls": os.getenv("MA4ROM_DP_LLM_MAX_CALLS", "4"),
        "require_successful_llm": os.getenv(
            "MA4ROM_REQUIRE_SUCCESSFUL_LLM", "true"
        ),
    }
    manifest = {
        "format": CACHE_FORMAT_VERSION,
        "dataset_id": dataset_id.upper(),
        "source_key": source_key,
        "database": str(connection.get("database", "")),
        "schema_sha256": hashlib.sha256(schema_json.encode("utf-8")).hexdigest(),
        "ontology_sha256": hashlib.sha256(ontology_path.read_bytes()).hexdigest(),
        "pipeline_sha256": _ma4rom_pipeline_sha256(),
        "provider": str(llm_settings.get("provider", "")),
        "model": str(llm_settings.get("model", "")),
        "base_url_sha256": hashlib.sha256(
            str(llm_settings.get("base_url", "")).encode("utf-8")
        ).hexdigest(),
        "mapping_base": _mapping_base(None, ontology_path),
        "settings": settings,
    }
    payload = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    cache_key = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    manifest["cache_key"] = cache_key
    return cache_key, manifest


def _load_mysql_cache(cache_key: str, ontology_path: Path):
    cache_dir = CACHE_ROOT / cache_key
    mapping_path = cache_dir / "mapping.ttl"
    report_path = cache_dir / "report.json"
    manifest_path = cache_dir / "manifest.json"
    if not all(path.is_file() for path in (mapping_path, report_path, manifest_path)):
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("cache_key") != cache_key:
            return None
        content = mapping_path.read_text(encoding="utf-8")
        validate_generated_mapping(content, ontology_path)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        return {
            "content": content,
            "mapping_path": mapping_path,
            "report": report,
            "manifest": manifest,
        }
    except Exception:
        # 损坏或已不符合当前本体合同的缓存只能视为 miss。
        shutil.rmtree(cache_dir, ignore_errors=True)
        return None


def _store_mysql_cache(
    cache_key: str,
    manifest: dict,
    content: str,
    report: dict,
) -> None:
    """Atomically publish a cache entry after every validation has passed."""

    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    target = CACHE_ROOT / cache_key
    staging = CACHE_ROOT / f".{cache_key}.{uuid.uuid4().hex}"
    staging.mkdir(parents=True, exist_ok=False)
    try:
        (staging / "mapping.ttl").write_text(content, encoding="utf-8")
        safe_report = deepcopy(report)
        if isinstance(safe_report.get("query_verification"), dict):
            # 缓存保存映射与审计指标，不持久化业务样例行。
            safe_report["query_verification"].pop("sample_rows", None)
        (staging / "report.json").write_text(
            json.dumps(safe_report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        stored_manifest = {
            **manifest,
            "cache_key": cache_key,
            "created_at": _now(),
        }
        (staging / "manifest.json").write_text(
            json.dumps(stored_manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        staging.replace(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def validate_generated_mapping(content, ontology_path=None):
    """校验 MA4ROM 产出的映射不是空文件。

    前缀声明和注释也是合法 Turtle，但它们不能执行联邦查询。
    因此除了 RDF 语法外，至少要有同一个映射资源的 logicalTable、subjectMap
    与 predicateObjectMap，才允许登记到 FQMA 资产列表。`a rr:TriplesMap`
    是可选写法，因此不作为必选条件。
    """
    inspection = inspect_mapping(content, ontology_path)
    if not inspection.valid:
        detail = "; ".join(inspection.errors) or "没有可执行 TriplesMap"
        raise ValueError(f"MA4ROM 未生成可执行 R2RML：{detail}")
    return inspection.triple_count, inspection.executable_map_count


def _reference_mapping_bundle(dataset, database, ontology_id):
    """读取当前数据库清单中登记的规范映射集合。

    内置路径按 dataset.json 顺序合并，因而能覆盖 GMQA 的 shared mapping。
    若一个数据库没有内置路径，则明确登记的 ``custom`` 资产可作为契约；
    ``generated`` 结果不会反过来成为契约，避免错误结果自我强化。
    """
    entries = list(database.get("mapping_entries", []) or [])
    root = Path(dataset["root_path"]).resolve()
    selected = []
    custom_candidates = []
    for raw_entry in entries:
        entry = raw_entry if isinstance(raw_entry, dict) else {"path": raw_entry}
        kind = str(entry.get("kind", "built_in")).strip().lower()
        entry_ontology = str(entry.get("ontology_id", "")).strip()
        if entry_ontology and entry_ontology != ontology_id:
            continue
        value = str(entry.get("path", "")).strip()
        if not value:
            continue
        path = (root / value).resolve()
        if path.is_file() and path.suffix.lower() == ".ttl":
            if kind == "generated":
                continue
            if kind == "custom":
                custom_candidates.append(path)
            else:
                selected.append(path)

    # 没有内置契约时，明确登记的 custom Mapping 仍可作为管理员批准的
    # 规范输入；自动生成过的 generated 文件永远不会反过来成为契约。
    if not selected:
        selected = custom_candidates
    if not selected:
        return None, []
    if len(selected) == 1:
        return selected[0].read_text(encoding="utf-8"), selected
    chunks = []
    for path in selected:
        chunks.append(path.read_text(encoding="utf-8").strip())
    return "\n\n".join(chunks) + "\n", selected


def _database_connection(dataset_id, source_key):
    """按任务选择的数据源解析连接，不能复用当前激活数据集。"""
    return config.get_dataset_database_connection(dataset_id, source_key)


def _ma4rom_llm_settings() -> dict[str, str]:
    """解析 MA4ROM 专用模型，不受前台 FQMA_MODEL 影响。"""

    provider = os.getenv("MA4ROM_LLM_PROVIDER", "deepseek").strip().lower()
    use_glm = provider in {"glm", "zhipu"}
    if use_glm:
        settings = {
            "provider": "glm",
            "provider_label": "GLM",
            "api_key": (
                os.getenv("MA4ROM_LLM_API_KEY")
                or os.getenv("ZHIPU_API_KEY", "")
            ),
            "base_url": os.getenv(
                "MA4ROM_LLM_BASE_URL",
                "https://open.bigmodel.cn/api/paas/v4",
            ),
            "model": os.getenv("MA4ROM_LLM_MODEL", "glm-5.2"),
        }
    else:
        settings = {
            "provider": "deepseek",
            "provider_label": "DeepSeek",
            "api_key": (
                os.getenv("MA4ROM_LLM_API_KEY")
                or os.getenv("DEEPSEEK_API_KEY", "")
            ),
            "base_url": os.getenv(
                "MA4ROM_LLM_BASE_URL",
                "https://api.deepseek.com",
            ),
            "model": os.getenv("MA4ROM_LLM_MODEL", "deepseek-chat"),
        }
    if not settings["api_key"]:
        raise RuntimeError(
            f"MA4ROM {settings['provider_label']} API Key 未配置；"
            "请在 backend/.env 配置对应 Key"
        )
    return settings


def _mapping_base(reference_content, ontology_path):
    return (
        resource_base(reference_content or "")
        or ontology_namespace(ontology_path)
        or "http://example.com/"
    )


def _finish_generated_job(
    job_id,
    name,
    dataset_id,
    source_key,
    ontology_id,
    content,
    report,
    assets,
    *,
    mode="ma4rom",
    activate=False,
):
    """统一登记生成结果，保证后台任务和 MySQL 适配路径行为一致。"""
    _raise_if_cancel_requested(job_id)
    record = assets.upsert_generated_mapping(
        dataset_id,
        source_key,
        name,
        ontology_id,
        content,
        activate=activate,
    )
    result = assets.serialize_mapping(record)
    result["generation"] = {"mode": mode, **report}
    _append_log(job_id, f"[FQMA] 生成的 Mapping 已登记：{result['filename']}")
    _update_job(
        job_id,
        status="completed",
        progress=100,
        current_step="生成完成",
        result=result,
        finished_at=_now(),
    )


def _cleanup_runtime(runtime_dir: Path) -> None:
    """删除一次任务的临时 OWL/候选输出；正式 TTL 已登记到资产目录。"""
    try:
        shutil.rmtree(runtime_dir, ignore_errors=True)
    except OSError:
        # 清理失败不应覆盖已经完成的生成结果，后续任务会复用独立目录。
        pass


def _json_safe_rows(rows, limit=3):
    """让数据库样例可以安全写入任务 JSON，不暴露连接凭据。"""

    return [
        [
            (
                value
                if value is None or isinstance(value, (str, int, float, bool))
                else str(value)
            )
            for value in row
        ]
        for row in list(rows or [])[:limit]
    ]


def _verify_mysql_mapping_query(mapping_path: Path, connection: dict) -> dict:
    """用新 TTL 编译多个探测 SPARQL，再在目标 MySQL 执行。

    编译失败说明 Mapping 不可用，直接让生成任务失败。
    一个合法表暂时为空时继续验证其他 TriplesMap；只有至少
    一个探测返回真实记录，调用方才会登记并激活该 Mapping。
    """

    probe_limit = max(
        1,
        int(os.getenv("MA4ROM_MYSQL_QUERY_PROBE_LIMIT", "12")),
    )
    probes = compile_mysql_mapping_probes(mapping_path, limit=probe_limit)
    verification = {
        **probes[0],
        "status": "compiled",
        "row_count": None,
        "columns": [],
        "sample_rows": [],
        "error": None,
        "compiled_probe_count": len(probes),
        "attempted_probe_count": 0,
        "probe_attempts": [],
    }
    timeout_seconds = max(
        1,
        int(os.getenv("MA4ROM_MYSQL_QUERY_PROBE_TIMEOUT_SECONDS", "8")),
    )
    executor = None
    try:
        from fqma_engine.agents.DatabaseExecutor import MySQLQueryExecutor

        executor = MySQLQueryExecutor(
            connection.get("host", "127.0.0.1"),
            connection.get("user", ""),
            connection.get("password", ""),
            connection.get("database", ""),
            int(connection.get("port", 3306)),
            timeout_seconds,
        )
        successful_empty_probe = False
        query_errors = []
        for probe in probes:
            attempt = {
                "mapping_id": probe["mapping_id"],
                "predicate_uri": probe["predicate_uri"],
                "status": "running",
                "row_count": None,
            }
            verification["probe_attempts"].append(attempt)
            verification["attempted_probe_count"] += 1
            try:
                result = executor.execute_query_with_columns(probe["sql"])
                rows = result.get("data", [])
                attempt.update(
                    {
                        "status": "passed" if rows else "executed_empty",
                        "row_count": len(rows),
                    }
                )
                if not rows:
                    successful_empty_probe = True
                    continue
                verification.update(
                    {
                        **probe,
                        "status": "passed",
                        "row_count": len(rows),
                        "columns": [
                            str(item) for item in result.get("columns", [])
                        ],
                        "sample_rows": _json_safe_rows(rows),
                    }
                )
                break
            except Exception as exc:
                message = str(exc)[:500]
                attempt.update({"status": "query_failed", "error": message})
                query_errors.append(message)
        else:
            if successful_empty_probe:
                verification.update({"status": "executed_empty", "row_count": 0})
            else:
                verification.update(
                    {
                        "status": "query_failed",
                        "error": "；".join(query_errors[:3])
                        or "所有探测查询均执行失败",
                    }
                )
    except Exception as exc:
        verification.update(
            {
                "status": "database_unavailable",
                "error": str(exc)[:500],
            }
        )
    finally:
        if executor is not None:
            try:
                executor.close()
            except Exception:
                pass
    return verification


def start_job(
    name,
    dataset_id,
    ontology_id,
    source_key,
    requested_by,
    *,
    use_cache=True,
    force_refresh=False,
):
    """校验选项并启动一个 MA4ROM 子进程。"""
    # 放在函数内导入，避免 asset_service 和任务运行器在模块加载时循环依赖。
    from management import asset_service as assets

    display_name = assets.normalize_asset_name(name)
    dataset = assets.dataset_record(dataset_id)
    if not dataset or source_key not in dataset["databases"]:
        raise ValueError("数据源或映射数据库不存在")
    ontology = assets.ontology_record(ontology_id)
    if not ontology or not ontology["path"].is_file():
        raise ValueError("源本体不存在")
    if ontology["dataset_id"] != dataset["id"]:
        raise ValueError("源本体必须属于所选数据源")

    database = dataset["databases"][source_key]
    if database["engine"] not in {"PostgreSQL", "MySQL"}:
        raise ValueError(
            "Neo4j 不使用 R2RML Mapping；请配置 native_schema，查询直接编译为 Cypher"
        )
    # MySQL 生成器直接读取 information_schema 与 OWL；已登记 TTL 只属于
    # 查询运行时资产，不作为自动生成的输入。PostgreSQL 仍保留契约路径，
    # 用于 MA4ROM 候选的审计报告。
    if database["engine"] == "MySQL":
        reference_content, reference_paths = None, []
    else:
        reference_content, reference_paths = _reference_mapping_bundle(
            dataset, database, ontology_id
        )

    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "status": "queued",
        "progress": 0,
        "current_step": "等待启动",
        "name": display_name,
        "dataset_id": dataset["id"],
        "ontology_id": ontology_id,
        "source_key": source_key,
        "database": database["database"],
        "engine": database["engine"],
        "reference_units": len(reference_paths),
        "requested_by": requested_by,
        "created_at": _now(),
        "finished_at": None,
        "logs": ["[FQMA] MA4ROM 生成任务已创建。"],
        "result": None,
        "error": None,
        "cancel_requested": False,
        "cache": {
            "enabled": bool(use_cache),
            "force_refresh": bool(force_refresh),
            "status": "pending" if database["engine"] == "MySQL" else "unsupported",
        },
    }
    with JOBS_LOCK:
        JOBS[job_id] = job

    thread = threading.Thread(
        target=_run_job,
        args=(
            job_id,
            display_name,
            dataset["id"],
            ontology_id,
            source_key,
            bool(use_cache),
            bool(force_refresh),
        ),
        daemon=True,
        name=f"ma4rom-{job_id[:8]}",
    )
    thread.start()
    return deepcopy(job)


def _run_job(
    job_id,
    name,
    dataset_id,
    ontology_id,
    source_key,
    use_cache=True,
    force_refresh=False,
):
    from management import asset_service as assets

    runtime_dir = RUNTIME_ROOT / job_id
    output_dir = runtime_dir / "output"
    ontology_ttl = runtime_dir / "ontology.ttl"
    output_file = output_dir / "generated_mapping.ttl"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_lock = None

    try:
        _raise_if_cancel_requested(job_id)
        _update_job(
            job_id,
            status="running",
            progress=2,
            current_step="准备本体与数据库配置",
        )
        _append_log(job_id, "[FQMA] 正在读取源本体与数据库 Schema。")

        ontology = assets.ontology_record(ontology_id)
        dataset = assets.dataset_record(dataset_id)
        database = dataset["databases"][source_key]
        if database["engine"] == "MySQL":
            reference_content, reference_paths = None, []
        else:
            reference_content, reference_paths = _reference_mapping_bundle(
                dataset, database, ontology_id
            )
        connection = _database_connection(dataset_id, source_key)

        # MySQL 进入 MA4ROM 自己的 LangGraph 子进程。与 PostgreSQL 路径
        # 共用 Agent/LLM 配置，只把最终生成节点替换成 MySQL 方言的
        # R2RML Template Generation；已登记 TTL 不参与候选生成。
        if database["engine"] == "MySQL":
            _append_log(
                job_id,
                "[FQMA] 正在将源本体转换为 MA4ROM 使用的 Turtle 格式。",
            )
            _raise_if_cancel_requested(job_id)
            graph = Graph()
            graph.parse(
                ontology["path"],
                format=assets.ontology_format(ontology["path"].name),
            )
            graph.serialize(destination=ontology_ttl, format="turtle")
            _raise_if_cancel_requested(job_id)

            env = os.environ.copy()
            # MA4ROM 是独立的上游映射 Agent，不应跟随前台问答
            # FQMA_MODEL 切换。默认恢复原 MA4ROM 的 DeepSeek 路径；
            # 只有管理员显式设置 MA4ROM_LLM_PROVIDER=glm 才使用智谱。
            llm_settings = _ma4rom_llm_settings()
            llm_api_key = llm_settings["api_key"]
            llm_base_url = llm_settings["base_url"]
            llm_model = llm_settings["model"]
            provider_label = llm_settings["provider_label"]
            cache_enabled = bool(use_cache) and _env_flag(
                "MA4ROM_MAPPING_CACHE_ENABLED", True
            )
            cache_key = None
            cache_manifest = None
            cache_check_started = time.monotonic()
            if cache_enabled:
                _update_job(
                    job_id,
                    progress=4,
                    current_step="检查实时 Schema 与映射缓存",
                )
                _append_log(
                    job_id,
                    "[CACHE] 正在依据实时 Schema、本体、模型与生成器版本计算缓存指纹。",
                )
                cache_key, cache_manifest = _mysql_cache_identity(
                    dataset_id,
                    source_key,
                    connection,
                    ontology["path"],
                    llm_settings,
                )
                cache_lock = _cache_lock(cache_key)
                cache_lock.acquire()
                _update_job(
                    job_id,
                    cache={
                        "enabled": True,
                        "force_refresh": bool(force_refresh),
                        "status": "checking",
                        "key": cache_key[:12],
                    },
                )
                cached = (
                    None
                    if force_refresh
                    else _load_mysql_cache(cache_key, ontology["path"])
                )
                if cached:
                    _update_job(
                        job_id,
                        progress=92,
                        current_step="缓存命中，重新执行真实数据库探测",
                    )
                    _append_log(
                        job_id,
                        "[CACHE HIT] Schema 与本体未变化；正在重新验证缓存 TTL 的实时可查询性。",
                    )
                    verification = _verify_mysql_mapping_query(
                        cached["mapping_path"], connection
                    )
                    _raise_if_cancel_requested(job_id)
                    if verification["status"] == "passed":
                        report = deepcopy(cached["report"])
                        cached_generation_logs = _normalise_log_lines(
                            (report.get("cache") or {}).get("generation_logs")
                        )
                        if cached_generation_logs:
                            replay_header = (
                                "[CACHE REPLAY] 以下为该缓存首次生成时保存的原始执行日志；"
                                "末尾为本次实时复检日志。"
                            )
                            replay_source = "captured_generation_logs"
                        else:
                            # 已有缓存可能早于日志持久化功能：只能如实回放其
                            # 审计报告，不能伪造从未保存过的 Agent 原始输出。
                            cached_generation_logs = _legacy_cache_report_replay(report)
                            replay_header = None
                            replay_source = "legacy_report_summary"
                        original_calls = int(
                            (report.get("llm_metrics") or {}).get("llm_calls", 0)
                        )
                        original_elapsed = report.get("elapsed_seconds")
                        original_map_count = (
                            report.get("map_count")
                            or (report.get("candidate") or {}).get("map_count")
                            or 0
                        )
                        validation_elapsed = round(
                            time.monotonic() - cache_check_started, 3
                        )
                        report.update(
                            {
                                "workflow": "MA4ROM LangGraph（验证缓存）",
                                "elapsed_seconds": validation_elapsed,
                                "query_verification": verification,
                                "cache": {
                                    "status": "hit",
                                    "key": cache_key,
                                    "current_llm_calls": 0,
                                    "original_llm_calls": original_calls,
                                    "validation_elapsed_seconds": validation_elapsed,
                                    "original_elapsed_seconds": original_elapsed,
                                    "map_count": original_map_count,
                                    "validated_at": _now(),
                                    "log_replay_source": replay_source,
                                },
                            }
                        )
                        _update_job(
                            job_id,
                            cache={
                                "enabled": True,
                                "force_refresh": False,
                                "status": "hit",
                                "key": cache_key[:12],
                            },
                        )
                        _replace_job_logs(
                            job_id,
                            ([replay_header] if replay_header else [])
                            + cached_generation_logs,
                        )
                        _append_log(
                            job_id,
                            "[CACHE HIT] 当前 Schema 与本体未变化，正在完成实时可查询性复检。",
                        )
                        _append_log(
                            job_id,
                            "[CACHE HIT] 已通过 R2RML 校验、SPARQL→SQL 编译和真实行探测；本次无需调用 LLM。",
                        )
                        _finish_generated_job(
                            job_id,
                            name,
                            dataset_id,
                            source_key,
                            ontology_id,
                            cached["content"],
                            report,
                            assets,
                            mode="ma4rom_mysql_verified_cache",
                            activate=True,
                        )
                        _cleanup_runtime(runtime_dir)
                        return
                    _append_log(
                        job_id,
                        "[CACHE MISS] 缓存 TTL 未通过当前数据库真实行探测，将重新运行 MA4ROM。",
                    )
                elif force_refresh:
                    _append_log(
                        job_id,
                        "[CACHE REFRESH] 管理员要求忽略已有缓存，本次重新运行 MA4ROM。",
                    )
                else:
                    _append_log(
                        job_id,
                        "[CACHE MISS] 未找到与当前实时 Schema、本体和模型完全一致的已验证结果。",
                    )
                _update_job(
                    job_id,
                    cache={
                        "enabled": True,
                        "force_refresh": bool(force_refresh),
                        "status": "refreshing" if force_refresh else "miss",
                        "key": cache_key[:12],
                    },
                )
            else:
                _update_job(
                    job_id,
                    cache={
                        "enabled": False,
                        "force_refresh": bool(force_refresh),
                        "status": "disabled",
                    },
                )
                _append_log(job_id, "[CACHE] 本次已关闭映射缓存，直接运行 MA4ROM。")
            extra_databases = "relationship" if dataset_id.upper() == "GMQA" else ""
            env.update(
                {
                    "MAMG_DB_ENGINE": "MySQL",
                    "MAMG_DATASET_ID": dataset_id.upper(),
                    "MAMG_SOURCE_KEY": source_key,
                    "MAMG_CURRENT_DATABASE": database["database"],
                    "MAMG_MYSQL_EXTRA_DATABASES": extra_databases,
                    "MA4ROM_ONTOLOGY_PATH": str(ontology_ttl),
                    "MA4ROM_OUTPUT_DIR": str(output_dir),
                    "MA4ROM_OUTPUT_FILENAME": output_file.name,
                    "MA4ROM_REQUIRE_SUCCESSFUL_LLM": os.getenv(
                        "MA4ROM_REQUIRE_SUCCESSFUL_LLM", "true"
                    ),
                    "MA4ROM_CLASSIFY_MAX_WORKERS": os.getenv(
                        "MA4ROM_CLASSIFY_MAX_WORKERS", "3"
                    ),
                    "MA4ROM_CLASSIFY_BATCH_SIZE": os.getenv(
                        "MA4ROM_CLASSIFY_BATCH_SIZE", "7"
                    ),
                    "MA4ROM_DP_MAX_WORKERS": os.getenv(
                        "MA4ROM_DP_MAX_WORKERS", "4"
                    ),
                    "MA4ROM_DP_LLM_MAX_CALLS": os.getenv(
                        "MA4ROM_DP_LLM_MAX_CALLS", "4"
                    ),
                    "MYSQLHOST": str(connection.get("host", "127.0.0.1")),
                    "MYSQLPORT": str(connection.get("port", 3306)),
                    "MYSQLDATABASE": str(
                        connection.get("database", database["database"])
                    ),
                    "MYSQLUSER": str(connection.get("user", "")),
                    "MYSQLPASSWORD": str(connection.get("password", "")),
                    "MAMG_MAPPING_BASE_URL": _mapping_base(None, ontology_ttl),
                    "LLM_API_KEY": llm_api_key,
                    "LLM_BASE_URL": llm_base_url,
                    "LLM_MODEL": llm_model,
                    "PYTHONUNBUFFERED": "1",
                }
            )
            _update_job(
                job_id, progress=5, current_step="启动 MA4ROM MySQL LangGraph"
            )
            _raise_if_cancel_requested(job_id)
            _append_log(
                job_id,
                f"[FQMA] 启动 MA4ROM：MySQL / {database['database']} / "
                f"{ontology['name']}。",
            )
            _append_log(
                job_id,
                f"[FQMA] MA4ROM 模型：{provider_label} / {llm_model}。",
            )
            process = subprocess.Popen(
                [sys.executable, "-u", "mysql_langgraph_main.py"],
                cwd=MA4ROM_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            _set_job_process(job_id, process)
            output_reader = None
            if process.stdout:

                def _read_mysql_child_output():
                    for line in process.stdout:
                        _append_log(job_id, line)

                output_reader = threading.Thread(
                    target=_read_mysql_child_output,
                    daemon=True,
                    name=f"ma4rom-mysql-log-{job_id[:8]}",
                )
                output_reader.start()

            process_timeout = max(
                30.0,
                float(os.getenv("MA4ROM_MYSQL_JOB_TIMEOUT_SECONDS", "900")),
            )
            timed_out = False
            try:
                return_code = process.wait(timeout=process_timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                process.kill()
                return_code = process.wait()
                _append_log(
                    job_id,
                    "[WARN] MA4ROM MySQL LangGraph 超时，未登记半成品 TTL。",
                )
            if output_reader:
                output_reader.join(timeout=5)
            _clear_job_process(job_id)
            _raise_if_cancel_requested(job_id)

            if timed_out:
                raise RuntimeError("MA4ROM MySQL LangGraph 运行超时")
            if return_code != 0:
                raise RuntimeError(
                    f"MA4ROM MySQL LangGraph 异常退出（代码 {return_code}）"
                )
            if not output_file.is_file():
                raise RuntimeError("MA4ROM 已结束，但未找到 MySQL R2RML 输出")

            content = output_file.read_text(encoding="utf-8")
            report_path = output_dir / "ma4rom_run_report.json"
            if not report_path.is_file():
                raise RuntimeError("MA4ROM 未生成可审计的运行报告")
            report = json.loads(report_path.read_text(encoding="utf-8"))
            llm_calls = int((report.get("llm_metrics") or {}).get("llm_calls", 0))
            if llm_calls < 1:
                raise RuntimeError(
                    "MA4ROM 运行报告中没有成功的 LLM Agent 调用，拒绝登记结果"
                )

            _update_job(
                job_id,
                progress=96,
                current_step="使用新 TTL 编译并执行探测查询",
            )
            _append_log(
                job_id,
                "[FQMA] 正在使用本次生成的 TTL 编译并执行独立探测查询。",
            )
            _raise_if_cancel_requested(job_id)
            verification = _verify_mysql_mapping_query(output_file, connection)
            _raise_if_cancel_requested(job_id)
            report["query_verification"] = verification
            if verification["status"] == "passed":
                _append_log(
                    job_id,
                    "[PASS] 本次 TTL 已完成 SPARQL→SQL 并从目标库返回 "
                    f"{verification['row_count']} 行。",
                )
            elif verification["status"] == "executed_empty":
                raise RuntimeError(
                    "本次 TTL 已完成 SPARQL→SQL，但所有通用探测均返回 "
                    "0 行，拒绝登记为可用 Mapping"
                )
            else:
                raise RuntimeError(
                    "本次 TTL 已完成本地编译，但无法在目标 MySQL 执行探测查询："
                    + str(verification.get("error") or verification["status"]),
                )
            _update_job(job_id, progress=98, current_step="校验生成的 R2RML")
            _raise_if_cancel_requested(job_id)
            candidate_inspection = inspect_mapping(content, ontology["path"])
            if not candidate_inspection.valid:
                raise RuntimeError(
                    "MA4ROM MySQL 候选未通过 R2RML/本体校验："
                    + "; ".join(candidate_inspection.errors)
                )
            report["candidate"] = candidate_inspection.as_dict()
            _append_log(
                job_id,
                f"[MA4ROM] Schema 来源：{report['schema_source']}；"
                f"生成 {report['map_count']} 个 TriplesMap，"
                f"覆盖 {len(report['coverage']['object_properties'])} 个对象属性；"
                f"实际 LLM 调用 {llm_calls} 次。",
            )
            for warning in report.get("warnings", [])[:8]:
                _append_log(job_id, f"[WARN] {warning}")
            if cache_enabled and cache_key and cache_manifest:
                # 生成结束后再读一次 Schema；若任务期间结构发生变化，本次 TTL
                # 可以按既有校验登记，但不能写入缓存污染下一次任务。
                _raise_if_cancel_requested(job_id)
                current_key, current_manifest = _mysql_cache_identity(
                    dataset_id,
                    source_key,
                    connection,
                    ontology["path"],
                    llm_settings,
                )
                if current_key == cache_key:
                    cache_status = "refreshed" if force_refresh else "miss"
                    generation_elapsed = report.get("elapsed_seconds")
                    # 只有已经通过本体、R2RML 和真实查询探测的完整首轮轨迹
                    # 才会随缓存落盘，缓存命中时可在管理界面如实回放。
                    generation_logs = _snapshot_job_logs(job_id)
                    report["cache"] = {
                        "status": cache_status,
                        "key": cache_key,
                        "stored": True,
                        "current_llm_calls": llm_calls,
                        "original_llm_calls": llm_calls,
                        "validation_elapsed_seconds": generation_elapsed,
                        "original_elapsed_seconds": generation_elapsed,
                        "map_count": report.get("map_count", 0),
                        "generation_logs": generation_logs,
                        "log_replay_source": "captured_generation_logs",
                    }
                    _raise_if_cancel_requested(job_id)
                    _store_mysql_cache(
                        cache_key,
                        current_manifest,
                        content,
                        report,
                    )
                    _update_job(
                        job_id,
                        cache={
                            "enabled": True,
                            "force_refresh": bool(force_refresh),
                            "status": cache_status,
                            "stored": True,
                            "key": cache_key[:12],
                        },
                    )
                    _append_log(
                        job_id,
                        "[CACHE STORE] 已将通过本体、R2RML 和真实查询验证的 TTL 写入缓存。",
                    )
                else:
                    report["cache"] = {
                        "status": "schema_changed",
                        "stored": False,
                        "current_llm_calls": llm_calls,
                    }
                    _update_job(
                        job_id,
                        cache={
                            "enabled": True,
                            "force_refresh": bool(force_refresh),
                            "status": "schema_changed",
                            "stored": False,
                        },
                    )
                    _append_log(
                        job_id,
                        "[CACHE SKIP] 生成期间实时 Schema 已变化，本次结果不写入缓存。",
                    )
            else:
                report["cache"] = {
                    "status": "disabled",
                    "stored": False,
                    "current_llm_calls": llm_calls,
                    "map_count": report.get("map_count", 0),
                }
            _raise_if_cancel_requested(job_id)
            _finish_generated_job(
                job_id,
                name,
                dataset_id,
                source_key,
                ontology_id,
                content,
                report,
                assets,
                mode="ma4rom_mysql_langgraph",
                activate=True,
            )
            _cleanup_runtime(runtime_dir)
            return

        _append_log(job_id, "[FQMA] PostgreSQL 候选将与登记契约做只读对照。")
        _append_log(job_id, "[FQMA] 正在将源本体转换为 MA4ROM 使用的 Turtle 格式。")
        _raise_if_cancel_requested(job_id)
        graph = Graph()
        graph.parse(
            ontology["path"],
            format=assets.ontology_format(ontology["path"].name),
        )
        graph.serialize(destination=ontology_ttl, format="turtle")
        _raise_if_cancel_requested(job_id)

        env = os.environ.copy()
        selected_llm = os.getenv("FQMA_MODEL", "glm").strip().lower()
        use_glm = selected_llm.startswith("glm") and bool(os.getenv("ZHIPU_API_KEY"))
        llm_api_key = (
            os.getenv("MA4ROM_LLM_API_KEY")
            or os.getenv("LLM_API_KEY")
            or (os.getenv("ZHIPU_API_KEY", "") if use_glm else "")
            or os.getenv("DEEPSEEK_API_KEY", "")
            or os.getenv("ZHIPU_API_KEY", "")
        )
        llm_base_url = os.getenv("MA4ROM_LLM_BASE_URL") or os.getenv("OPENAI_API_BASE")
        if not llm_base_url:
            llm_base_url = (
                "https://open.bigmodel.cn/api/paas/v4"
                if use_glm
                else "https://api.deepseek.com"
            )
        llm_model = os.getenv(
            "MA4ROM_LLM_MODEL",
            "glm-5.2" if use_glm else "deepseek-chat",
        )
        env.update(
            {
                "MAMG_CURRENT_DATABASE": database["database"],
                "MAMG_DB_SCHEMA": str(
                    database.get("schema") or os.getenv("MA4ROM_DB_SCHEMA", "public")
                ),
                # 无 FK 的旧数据库仍可以进行 IND 补全；但已有 FK 的规范化数据库
                # 不再因“数量较少”继续猜测，避免代理主键造成假外键。
                "MAMG_AUTO_ENABLE_IND_ON_NOFKS": os.getenv(
                    "MA4ROM_AUTO_ENABLE_IND_ON_NOFKS", "true"
                ),
                "MAMG_AUTO_ENABLE_IND_ON_SPARSE_FKS": os.getenv(
                    "MA4ROM_AUTO_ENABLE_IND_ON_SPARSE_FKS", "false"
                ),
                "MA4ROM_ONTOLOGY_PATH": str(ontology_ttl),
                "MA4ROM_OUTPUT_DIR": str(output_dir),
                "MA4ROM_OUTPUT_FILENAME": output_file.name,
                # 这里必须使用任务所选 source 的连接，而不是当前激活数据集
                # 的全局 Postgre_config。
                "PGHOST": str(connection.get("host", "localhost")),
                "PGPORT": str(connection.get("port", 5432)),
                "PGDATABASE": str(connection.get("database", database["database"])),
                "PGUSER": str(connection.get("user", "")),
                "PGPASSWORD": str(connection.get("password", "")),
                "PGCONNECT_TIMEOUT": str(os.getenv("MA4ROM_PG_CONNECT_TIMEOUT", "8")),
                "MAMG_MAPPING_BASE_URL": _mapping_base(reference_content, ontology_ttl),
                "LLM_API_KEY": llm_api_key,
                "LLM_BASE_URL": llm_base_url,
                "LLM_MODEL": llm_model,
                "PYTHONUNBUFFERED": "1",
            }
        )

        _append_log(
            job_id,
            f"[FQMA] 开始生成：{database['engine']} / {database['database']} / {ontology['name']}",
        )
        _raise_if_cancel_requested(job_id)
        process = subprocess.Popen(
            [sys.executable, "-u", "main.py"],
            cwd=MA4ROM_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        _set_job_process(job_id, process)
        output_reader = None
        if process.stdout:

            def _read_child_output():
                for line in process.stdout:
                    _append_log(job_id, line)

            output_reader = threading.Thread(
                target=_read_child_output,
                daemon=True,
                name=f"ma4rom-log-{job_id[:8]}",
            )
            output_reader.start()
        process_timeout = max(
            10.0,
            float(os.getenv("MA4ROM_JOB_TIMEOUT_SECONDS", "180")),
        )
        timed_out = False
        try:
            return_code = process.wait(timeout=process_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            return_code = process.wait()
            _append_log(
                job_id,
                f"[WARN] MA4ROM 候选阶段超过 {int(process_timeout)} 秒，未登记半成品 TTL。",
            )
        if output_reader:
            output_reader.join(timeout=5)
        _clear_job_process(job_id)
        _raise_if_cancel_requested(job_id)

        candidate_content = ""
        if not timed_out and return_code == 0 and output_file.is_file():
            candidate_content = output_file.read_text(encoding="utf-8")
        else:
            # 候选失败时直接让任务失败，不能把已登记 Mapping 冒充成“新生成”。
            if return_code != 0:
                raise RuntimeError(
                    f"MA4ROM 子进程异常退出（代码 {return_code}），未登记候选 TTL"
                )
            elif timed_out:
                raise RuntimeError("MA4ROM 候选生成超时，未登记候选 TTL")
            else:
                raise RuntimeError("MA4ROM 已结束，但未找到生成的 TTL 文件")

        _update_job(job_id, progress=97, current_step="校验并登记 Mapping")
        _raise_if_cancel_requested(job_id)
        _append_log(job_id, "[FQMA] 正在执行 Turtle、本体术语与映射签名校验。")
        candidate_inspection = inspect_mapping(candidate_content, ontology["path"])
        if not candidate_inspection.valid:
            raise RuntimeError(
                "MA4ROM 候选未通过 R2RML/本体校验："
                + "; ".join(candidate_inspection.errors)
            )
        reference_inspection = (
            inspect_mapping(reference_content, ontology["path"])
            if reference_content
            else None
        )
        content = candidate_content
        report = {
            "selected": "candidate",
            "reasons": [],
            "candidate": candidate_inspection.as_dict(),
            "reference": (
                reference_inspection.as_dict() if reference_inspection else None
            ),
            "signature_match": (
                bool(
                    reference_inspection
                    and candidate_inspection.signature == reference_inspection.signature
                )
                if reference_inspection
                else None
            ),
            "candidate_sha256": hashlib.sha256(
                candidate_content.encode("utf-8")
            ).hexdigest(),
            "selected_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "reference_sha256": (
                hashlib.sha256(reference_content.encode("utf-8")).hexdigest()
                if reference_content
                else None
            ),
        }
        report["reference_units"] = len(reference_paths)
        candidate_summary = report["candidate"]
        _append_log(
            job_id,
            f"[FQMA] 候选检查：{candidate_summary['map_count']} 个 TriplesMap，"
            f"{candidate_summary['executable_map_count']} 个可执行映射。",
        )
        if reference_inspection and not report["signature_match"]:
            _append_log(
                job_id,
                "[INFO] 候选与登记契约签名不同；保留候选并记录差异，不复制契约。",
            )
        _raise_if_cancel_requested(job_id)
        _finish_generated_job(
            job_id,
            name,
            dataset_id,
            source_key,
            ontology_id,
            content,
            report,
            assets,
            mode="ma4rom",
        )
        _cleanup_runtime(runtime_dir)
    except MappingGenerationCancelled as exc:
        _append_log(job_id, f"[CANCEL] {exc}，未登记 Mapping。")
        _update_job(
            job_id,
            status="cancelled",
            current_step="已取消",
            error=None,
            finished_at=_now(),
        )
        _cleanup_runtime(runtime_dir)
    except Exception as exc:
        _append_log(job_id, f"[ERROR] {exc}")
        _update_job(
            job_id,
            status="failed",
            current_step="生成失败",
            error=str(exc),
            finished_at=_now(),
        )
        _cleanup_runtime(runtime_dir)
    finally:
        _clear_job_process(job_id)
        if cache_lock is not None and cache_lock.locked():
            cache_lock.release()
