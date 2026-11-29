"""
FQMA 全局配置
============
大赛支持单位：北京智谱华章科技有限公司（GLM-5.2 大模型推理）
"""

import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = Path(BASE_DIR).parent
DATA_ROOT = BACKEND_DIR / "data"

def _load_env_files_in_priority_order(env_files) -> None:
    """Load higher-priority dotenv files first without replacing process env.

    ``python-dotenv`` keeps an existing value when ``override=False``.  Loading
    the deployment file first therefore gives us the intended precedence:
    explicit process environment > ``backend/.env`` > project-root template.
    The root file is commonly a Docker example containing placeholder keys, so
    allowing it to win would make an otherwise valid local deployment fail
    authentication before a query reaches the workflow.
    """
    for env_file in env_files:
        if env_file.is_file():
            load_dotenv(env_file, override=False)


# 服务可以从项目根目录或 backend/ 目录启动，不能依赖当前工作目录猜测 .env。
_load_env_files_in_priority_order(
    (BACKEND_DIR / ".env", BACKEND_DIR.parent / ".env")
)


def _normalize_no_proxy_ipv6_tokens() -> None:
    """Drop raw IPv6 bypass entries unsupported by the bundled httpx.

    macOS and several shell profiles write ``::1``/``::1/128`` directly into
    ``NO_PROXY``.  The httpx/OpenAI client stack used here rejects both those
    raw entries and bracketed replacements while constructing environment
    proxy patterns, raising ``InvalidURL`` before the local backend can start.
    Remove only syntactically recognizable IPv6 tokens; hostnames, IPv4 CIDRs
    and proxy URLs remain byte-for-byte unchanged.  Local IPv4 loopback is the
    deployment path used by this project.
    """
    ipv6_token = re.compile(r"^[0-9A-Fa-f:.%]+(?:/\d+)?$")
    for env_name in ("NO_PROXY", "no_proxy"):
        value = os.getenv(env_name)
        if not value:
            continue
        normalized: list[str] = []
        for raw_item in value.split(","):
            item = raw_item.strip()
            unsupported_ipv6 = (
                item
                and not item.startswith("[")
                and item.count(":") >= 2
                and ipv6_token.fullmatch(item)
            )
            if item and not unsupported_ipv6:
                normalized.append(item)
        os.environ[env_name] = ",".join(normalized)


_normalize_no_proxy_ipv6_tokens()


def _env_or_default(*env_names: str, default: str) -> str:
    for env_name in env_names:
        value = os.getenv(env_name)
        if value:
            return value
    return default


def _env_bool(env_name: str, default: bool) -> bool:
    value = os.getenv(env_name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


CURRENT_DATASET = _env_or_default("FQMA_CURRENT_DATASET", default="").upper()

# ── 本体与语义修复 ──────────────────────────────────────────
is_ontology = True
is_use_repair = True
iter_nums = 2          # 语义修复最大迭代次数（论文 Algorithm 1）
example_use = 7        # few-shot 样例数：覆盖直接图边、物化关联与跨库链
GRAPH_RECURSION_LIMIT = int(_env_or_default("FQMA_GRAPH_RECURSION_LIMIT", default="200"))
# 前端两个开关必须做真实消融：OFF 时不应由 GMQA 专用样例、词表或修复经验
# 间接“猜中”答案。该模式只保留通用 SPARQL 语法；本体 ON 新增的知识只能
# 来自本次读取的 OWL，修复 ON 新增的行为只能来自本轮 Rule 1--6。
# Web 端的本体/修复按钮同时承担消融演示职责，因此默认启用严格隔离：规划、
# 生成、路由与聚合只能使用通用模板；本体 ON 新增的模式信息必须来自本次
# 解析的 OWL，修复 ON 新增的行为必须来自本轮 Rule 1--6。若某个生产部署
# 明确需要数据集专用 few-shot，可在其私有环境中显式设为 0，但该模式不能
# 用来展示开关贡献。
STRICT_SWITCH_ISOLATION = _env_bool("FQMA_STRICT_SWITCH_ISOLATION", True)
# 消融隔离与结果解释是两个正交能力。严格隔离仍约束规划、生成、路由和
# 修复阶段；只有显式开启时，聚合阶段才可把本次查询结果交给 LLM 生成说明。
# 默认关闭以维持私有数据边界，演示环境可在征得授权后单独开启。
ENABLE_LLM_RESULT_ANALYSIS = _env_bool("FQMA_ENABLE_LLM_RESULT_ANALYSIS", False)

# 公网演示期间默认关闭自助注册，避免未授权账号消耗模型额度。
# 若确实需要开放注册，必须由部署环境显式开启。
ALLOW_PUBLIC_REGISTRATION = _env_bool("FQMA_ALLOW_PUBLIC_REGISTRATION", False)

# QueryWorkflow 依赖请求期间的全局数据集配置，且日志采集会替换
# 进程级 stdout。因此 Web 路径在当前架构下必须严格单飞：不允许通过
# 环境变量调大并发后造成跨库串库、轨迹串线或重复 LLM 计费。
WEB_QUERY_MAX_CONCURRENCY = 1
# 公网演示保留注册功能时，仍需限制整个服务的累计模型请求。
# 50 次/小时足以完成两轮 8 题验收和现场演示，同时能拦住无限制刷题。
WEB_QUERY_HOURLY_LIMIT = max(
    1,
    min(1000, int(_env_or_default("FQMA_WEB_QUERY_HOURLY_LIMIT", default="50"))),
)
MAX_WEB_QUERY_LENGTH = max(
    100,
    min(10_000, int(_env_or_default("FQMA_MAX_WEB_QUERY_LENGTH", default="1000"))),
)

# ── 基础运行参数 ────────────────────────────────────────────
# 密钥、账号和每个数据源的地址均由 dataset.json 中的 ``*_env`` 指向环境变量。
# 此处只保留无敏感信息的通用开关，避免代码隐式绑定某一套演示数据。
ONTOP_ENABLED = _env_bool("FQMA_ONTOP_ENABLED", True)
# Ontop is one physical execution adapter, not the only source of truth.  Keep
# its budget below the reverse-proxy request window: when a cold or unhealthy
# endpoint exceeds this budget, QueryAdaptive compiles the *same* SPARQL with
# the configured R2RML and falls back to the native relational adapter.
ONTOP_TIMEOUT_SECONDS = max(
    1.0,
    float(_env_or_default("FQMA_ONTOP_TIMEOUT_SECONDS", default="20")),
)
DB_QUERY_TIMEOUT_SECONDS = float(
    _env_or_default("FQMA_DB_QUERY_TIMEOUT_SECONDS", default="90")
)
# SQL reformulation is display-only audit metadata.  It must never consume the
# full query budget before the actual SELECT starts (previously this could wait
# 90 s twice and make a successful query look like an HTTP 500 to the browser).
ONTOP_REFORMULATION_TIMEOUT_SECONDS = max(
    0.5,
    float(
        _env_or_default(
            "FQMA_ONTOP_REFORMULATION_TIMEOUT_SECONDS",
            default="3",
        )
    ),
)
# 管理端“数据源 → 表”页面只读取元数据，不能因为一个异常连接长时间占住
# Web 请求。该配置独立于实际联邦查询的 90 秒超时，管理员可按网络环境调整。
ADMIN_DB_CONNECT_TIMEOUT_SECONDS = max(
    1,
    min(30, int(_env_or_default("FQMA_ADMIN_DB_CONNECT_TIMEOUT_SECONDS", default="8"))),
)
ADMIN_DB_METADATA_TIMEOUT_SECONDS = max(
    1,
    min(60, int(_env_or_default("FQMA_ADMIN_DB_METADATA_TIMEOUT_SECONDS", default="15"))),
)
# Mapping-backed repair uses deliberately small, read-only existence probes.
# Keep their cost independent from a user's final query so a failed repair
# cannot multiply the normal database timeout by dozens of candidates.
MAPPING_PROBE_TIMEOUT_SECONDS = float(
    _env_or_default("FQMA_MAPPING_PROBE_TIMEOUT_SECONDS", default="5")
)
# A constraint probe retains the complete graph pattern and can incur the same
# cold Ontop reformulation cost as the final query.  Keep its count small, but
# allow it the normal query timeout so a valid canonicalisation is not mistaken
# for negative evidence merely because the endpoint cache is cold.
MAPPING_CONSTRAINT_PROBE_TIMEOUT_SECONDS = float(
    _env_or_default(
        "FQMA_MAPPING_CONSTRAINT_PROBE_TIMEOUT_SECONDS",
        default=str(DB_QUERY_TIMEOUT_SECONDS),
    )
)
MAPPING_PROBE_BUDGET = max(
    0, int(_env_or_default("FQMA_MAPPING_PROBE_BUDGET", default="8"))
)
# Explicit qualifier completion/canonicalisation has a separate small pool.
# It must not be starved by lower-value entity/path exploration performed
# after a zero-row result.
MAPPING_CONSTRAINT_PROBE_BUDGET = max(
    0, int(_env_or_default("FQMA_MAPPING_CONSTRAINT_PROBE_BUDGET", default="6"))
)
MAPPING_CANDIDATE_EXECUTION_BUDGET = max(
    0, int(_env_or_default("FQMA_MAPPING_CANDIDATE_EXECUTION_BUDGET", default="3"))
)
# 查询路由只保留 Mapping 已证实覆盖当前谓词的前 N 个候选；该值由管理端
# 的“候选排序 Top-K”配置控制，既可审计又避免故障回退无限扩张。
ROUTING_CANDIDATE_RANK_LIMIT = max(
    1, min(10, int(_env_or_default("FQMA_ROUTING_CANDIDATE_RANK_LIMIT", default="3")))
)

# ── 大模型配置 ──────────────────────────────────────────────
# 通过环境变量 FQMA_MODEL 切换模型，方便对比速度与效果。
#   export FQMA_MODEL=glm     → GLM-5.2（大赛支持方：智谱华章）
#   export FQMA_MODEL=ds      → DeepSeek-V4（自研对比用）
# 默认使用 GLM-5.2。

from langchain_openai import ChatOpenAI

# 查询评测需要可复现的生成结果。保留环境变量以便管理员在探索场景提高
# 多样性；部署/基准默认温度为 0，避免同一题因采样波动被误判为算法增益。
try:
    llm_temperature = float(_env_or_default("FQMA_LLM_TEMPERATURE", default="0"))
except ValueError as exc:
    raise ValueError("FQMA_LLM_TEMPERATURE 必须是 0 到 2 之间的数字") from exc
if not 0 <= llm_temperature <= 2:
    raise ValueError("FQMA_LLM_TEMPERATURE 必须在 0 到 2 之间")

# VPN 切换、代理重连或供应商瞬时拥塞不应让一次模型调用无限阻塞整个
# 联邦工作流。该限制只约束网络传输，不包含任何数据集词表、题目或答案；
# 管理员可按部署网络情况通过环境变量调整。
try:
    LLM_REQUEST_TIMEOUT_SECONDS = float(
        _env_or_default("FQMA_LLM_REQUEST_TIMEOUT_SECONDS", default="45")
    )
except ValueError as exc:
    raise ValueError("FQMA_LLM_REQUEST_TIMEOUT_SECONDS 必须是正数") from exc
if LLM_REQUEST_TIMEOUT_SECONDS <= 0:
    raise ValueError("FQMA_LLM_REQUEST_TIMEOUT_SECONDS 必须大于 0")

try:
    LLM_MAX_RETRIES = int(_env_or_default("FQMA_LLM_MAX_RETRIES", default="1"))
except ValueError as exc:
    raise ValueError("FQMA_LLM_MAX_RETRIES 必须是非负整数") from exc
if LLM_MAX_RETRIES < 0:
    raise ValueError("FQMA_LLM_MAX_RETRIES 必须是非负整数")

# ── 模型注册表 ────────────────────────────────────────────────
# 这里只保存公开配置；模型实例必须按当前选择懒加载。以前在模块导入时同时
# 创建 GLM 和 DeepSeek，会让“未使用供应商的 Key 缺失”也拖垮整个后端。
_MODEL_REGISTRY = {
    "glm": {
        "display_name": "GLM-5.2",
        "vendor": "北京智谱华章科技有限公司",
        "model": "glm-5.2",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "key_env": "ZHIPU_API_KEY",
        "extra_body": {"thinking": {"type": "disabled"}},
    },
    "glm-thinking": {
        "display_name": "GLM-5.2 Thinking",
        "vendor": "北京智谱华章科技有限公司",
        "model": "glm-5.2",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "key_env": "ZHIPU_API_KEY",
    },
    "glm-flash": {
        "display_name": "GLM-4 Flash",
        "vendor": "北京智谱华章科技有限公司",
        "model": "glm-4-flash",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "key_env": "ZHIPU_API_KEY",
    },
    "ds-flash": {
        "display_name": "DeepSeek V4 Flash",
        "vendor": "DeepSeek",
        "model": "deepseek-v4-flash",
        "base_url": "https://api.deepseek.com/v1",
        "key_env": "DEEPSEEK_API_KEY",
        "extra_body": {"thinking": {"type": "disabled"}},
    },
    "ds-pro": {
        "display_name": "DeepSeek V4 Pro",
        "vendor": "DeepSeek",
        "model": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com/v1",
        "key_env": "DEEPSEEK_API_KEY",
        "extra_body": {"thinking": {"type": "disabled"}},
    },
}

_MODEL_KEYS = list(_MODEL_REGISTRY.keys())
_DEFAULT_MODEL_KEY = "glm"

# ── 当前模型选择 ──────────────────────────────────────────────
_MODEL_CHOICE = _env_or_default("FQMA_MODEL", default=_DEFAULT_MODEL_KEY).strip().lower()

if _MODEL_CHOICE not in _MODEL_REGISTRY:
    raise ValueError(
        f"未知 FQMA_MODEL='{_MODEL_CHOICE}'，可选值: {', '.join(_MODEL_KEYS)}"
    )

def _build_model(model_key: str):
    """只构造当前选中的模型，并在缺密钥时给出可操作但不泄露秘密的错误。"""
    entry = _MODEL_REGISTRY[model_key]
    key_env = entry["key_env"]
    api_key = os.getenv(key_env, "").strip()
    if not api_key:
        raise RuntimeError(
            f"未配置 {key_env}，无法启动 {entry['display_name']}。"
            f"请在 {BACKEND_DIR / '.env'} 或项目根目录 .env 设置该变量后重试。"
        )
    kwargs = {
        "temperature": llm_temperature,
        "model": entry["model"],
        "api_key": api_key,
        "base_url": entry["base_url"],
        "max_tokens": 4096,
        "timeout": LLM_REQUEST_TIMEOUT_SECONDS,
        "max_retries": LLM_MAX_RETRIES,
    }
    if entry.get("extra_body"):
        kwargs["extra_body"] = entry["extra_body"]
    return ChatOpenAI(**kwargs)


_current_model = _MODEL_REGISTRY[_MODEL_CHOICE]
_ACTIVE_MODEL_KEY = _MODEL_CHOICE
model = _build_model(_MODEL_CHOICE)
MODEL_NAME = _current_model["display_name"]
MODEL_VENDOR = _current_model["vendor"]


def switch_model(model_key: str):
    """切换当前后端进程中由管理员设定的全局 LLM 模型。"""
    global model, MODEL_NAME, MODEL_VENDOR, _ACTIVE_MODEL_KEY
    if model_key not in _MODEL_REGISTRY:
        raise ValueError(
            f"未知模型 '{model_key}'，可选值: {', '.join(_MODEL_KEYS)}"
        )
    entry = _MODEL_REGISTRY[model_key]
    model = _build_model(model_key)
    _ACTIVE_MODEL_KEY = model_key
    MODEL_NAME = entry["display_name"]
    MODEL_VENDOR = entry["vendor"]
    return model_key


def update_runtime_settings(
    *,
    model_key: str | None = None,
    temperature: float | int | None = None,
    routing_candidate_top_k: int | None = None,
    max_repair_iterations: int | None = None,
):
    """Atomically update the administrator-controlled global query settings.

    Temperature belongs to the shared ``ChatOpenAI`` instance, while routing
    Top-K and repair iterations are workflow-wide limits.  There is no
    per-agent Rank or per-agent temperature in the execution graph.
    """
    global model, MODEL_NAME, MODEL_VENDOR, _ACTIVE_MODEL_KEY
    global llm_temperature, ROUTING_CANDIDATE_RANK_LIMIT, iter_nums

    target_model_key = _ACTIVE_MODEL_KEY if model_key is None else str(model_key).strip().lower()
    if target_model_key not in _MODEL_REGISTRY:
        raise ValueError(
            f"未知模型 '{target_model_key}'，可选值: {', '.join(_MODEL_KEYS)}"
        )

    target_temperature = llm_temperature if temperature is None else float(temperature)
    if not 0 <= target_temperature <= 2:
        raise ValueError("温度参数必须在 0 到 2 之间")

    target_top_k = (
        ROUTING_CANDIDATE_RANK_LIMIT
        if routing_candidate_top_k is None
        else int(routing_candidate_top_k)
    )
    if target_top_k not in range(1, 11):
        raise ValueError("查询路由候选 Top-K 必须是 1–10 之间的整数")

    target_iterations = (
        iter_nums if max_repair_iterations is None else int(max_repair_iterations)
    )
    if target_iterations not in range(0, 11):
        raise ValueError("最大语义修复迭代次数必须是 0–10 之间的整数")

    old_state = (
        model,
        MODEL_NAME,
        MODEL_VENDOR,
        _ACTIVE_MODEL_KEY,
        llm_temperature,
        ROUTING_CANDIDATE_RANK_LIMIT,
        iter_nums,
    )
    try:
        # _build_model reads llm_temperature, so set the candidate value only
        # while constructing the replacement; rollback below keeps updates safe.
        llm_temperature = target_temperature
        if target_model_key != _ACTIVE_MODEL_KEY or target_temperature != old_state[4]:
            replacement_model = _build_model(target_model_key)
        else:
            replacement_model = model
        entry = _MODEL_REGISTRY[target_model_key]
        model = replacement_model
        MODEL_NAME = entry["display_name"]
        MODEL_VENDOR = entry["vendor"]
        _ACTIVE_MODEL_KEY = target_model_key
        ROUTING_CANDIDATE_RANK_LIMIT = target_top_k
        iter_nums = target_iterations
    except Exception:
        (
            model,
            MODEL_NAME,
            MODEL_VENDOR,
            _ACTIVE_MODEL_KEY,
            llm_temperature,
            ROUTING_CANDIDATE_RANK_LIMIT,
            iter_nums,
        ) = old_state
        raise

    return {
        "current_model_key": _ACTIVE_MODEL_KEY,
        "current_model": MODEL_NAME,
        "temperature": llm_temperature,
        "routing_candidate_top_k": ROUTING_CANDIDATE_RANK_LIMIT,
        "max_repair_iterations": iter_nums,
    }


def get_current_model_key():
    """Return the one global model used by all agents in this backend process."""
    return _ACTIVE_MODEL_KEY


def get_available_models():
    """返回管理员运行时配置页可选的模型列表。"""
    return [
        {"key": k, "display_name": v["display_name"], "vendor": v["vendor"]}
        for k, v in _MODEL_REGISTRY.items()
    ]


# ── 数据集动态加载 ──────────────────────────────────────────
def load_datasets():
    datasets = {}
    for manifest_path in sorted(DATA_ROOT.glob("*/dataset.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        dataset_id = str(manifest["id"]).upper()
        dataset_dir = manifest_path.parent
        base_ontology = manifest["ontology"]
        active_ontology = manifest.get("active_ontology")
        effective_ontology = base_ontology
        normalized_active_ontology = None
        if isinstance(active_ontology, dict) and active_ontology.get("path"):
            active_path = dataset_dir / str(active_ontology["path"])
            # An active custom ontology is an optional override.  A stale
            # manifest entry must never make the whole service unbootable;
            # falling back to the built-in ontology keeps recovery possible
            # from the admin page.
            if active_path.is_file():
                effective_ontology = active_ontology
                normalized_active_ontology = {
                    **active_ontology,
                    "path": str(active_path),
                }
        databases = manifest["databases"]

        ttl_files = {}
        normalized_databases = {}
        for source_key, database in databases.items():
            engine = database["engine"]
            mapping_entries = database.get("mappings", [])
            explicitly_active_entries = [
                entry
                for entry in mapping_entries
                if isinstance(entry, dict) and entry.get("active") is True
            ]
            # 自动生成结果登记在管理页供审计和下载，但不应与同一 source
            # 的内置规范映射叠加进入查询路由，否则会重复物化同一批三元组。
            # 管理员新生成且通过数据库探测的 Mapping 会显式标为 active，
            # 此时只加载该版本；否则沿用内置资产，保证历史数据集兼容。
            if explicitly_active_entries:
                active_mapping_entries = explicitly_active_entries
            else:
                active_mapping_entries = [
                    entry
                    for entry in mapping_entries
                    if not isinstance(entry, dict)
                    or str(entry.get("kind", "built_in")).strip().lower()
                    == "built_in"
                ]
            mapping_paths = [
                str(dataset_dir / (entry["path"] if isinstance(entry, dict) else entry))
                for entry in active_mapping_entries
            ]
            native_schema = database.get("native_schema")
            if engine == "Neo4j":
                if mapping_entries:
                    raise RuntimeError(
                        f"{dataset_id}.{source_key}: Neo4j 必须使用 native_schema，"
                        "不能绑定关系型 Mapping"
                    )
                if not isinstance(native_schema, dict):
                    raise RuntimeError(
                        f"{dataset_id}.{source_key}: Neo4j 未声明 native_schema"
                    )
            ttl_files[source_key] = mapping_paths[0] if len(mapping_paths) == 1 else mapping_paths
            normalized_databases[source_key] = {
                "source_key": source_key,
                "database": database["database"],
                "display_name": database.get("display_name", database["database"]),
                "engine": engine,
                "mappings": mapping_paths,
                "mapping_entries": mapping_entries,
                "active_generated_mapping": any(
                    isinstance(entry, dict)
                    and str(entry.get("kind", "")).strip().lower() == "generated"
                    for entry in active_mapping_entries
                ),
                "native_schema": native_schema,
                "connection": database.get("connection", {}),
                "ontop": database.get("ontop", False),
                # Lower values are preferred only after complete predicate
                # coverage has been proven.  This lets a dataset declare which
                # of several semantically equivalent materialisations is the
                # authoritative query source without encoding predicate or
                # entity special cases in the router.
                "routing_priority": int(database.get("routing_priority", 100)),
            }

        datasets[dataset_id] = {
            "id": dataset_id,
            "name": manifest.get("name", dataset_id),
            "description": manifest.get("description", ""),
            "default_question": str(manifest.get("default_question", "")).strip(),
            "test_data_file": str(manifest.get("test_data_file", "")).strip(),
            "prompt_profile": str(manifest.get("prompt_profile", "generic")).strip() or "generic",
            "root_path": str(dataset_dir),
            "base_ontology": {
                **base_ontology,
                "path": str(dataset_dir / base_ontology["path"]),
            },
            "active_ontology": normalized_active_ontology,
            "ontology": {
                **effective_ontology,
                "path": str(dataset_dir / effective_ontology["path"]),
            },
            "ontology_file": str(dataset_dir / effective_ontology["path"]),
            "ttl_files": ttl_files,
            "enabled_databases": [item["display_name"] for item in normalized_databases.values()],
            "databases": normalized_databases,
        }

    if not datasets:
        raise RuntimeError(f"未在 {DATA_ROOT} 找到任何 dataset.json 数据源配置")
    return datasets


DATASETS = load_datasets()

if not CURRENT_DATASET:
    CURRENT_DATASET = next(iter(DATASETS))


def reload_datasets():
    global DATASETS, DATASET_CONFIG, ontology_path, TTL_FILES, ENABLED_DATABASES
    global Neo4j_config, MySQL_config, Postgre_config
    global Neo4j_user, Neo4j_pwd, MySQL_user, MySQL_pwd, Postgre_user, Postgre_pwd
    DATASETS = load_datasets()
    # 模块首次加载时 DATASET_CONFIG 尚未创建；运行期编辑 manifest 时则
    # 必须同步刷新所有查询快照，否则刚生成的 Mapping 要到重启后才生效。
    if "DATASET_CONFIG" in globals() and CURRENT_DATASET in DATASETS:
        DATASET_CONFIG = DATASETS[CURRENT_DATASET]
        refresh_ontop_source()
        ontology_path = get_active_ontology_path()
        TTL_FILES = _resolve_ttl_files(DATASET_CONFIG["ttl_files"])
        ENABLED_DATABASES = DATASET_CONFIG["enabled_databases"]
        Neo4j_config = _first_connection("Neo4j")
        MySQL_config = _first_connection("MySQL")
        Postgre_config = _first_connection("PostgreSQL")
        Neo4j_user, Neo4j_pwd = (
            Neo4j_config.get("user", ""),
            Neo4j_config.get("password", ""),
        )
        MySQL_user, MySQL_pwd = (
            MySQL_config.get("user", ""),
            MySQL_config.get("password", ""),
        )
        Postgre_user, Postgre_pwd = (
            Postgre_config.get("user", ""),
            Postgre_config.get("password", ""),
        )
    return DATASETS


def get_current_dataset_config():
    if CURRENT_DATASET not in DATASETS:
        raise ValueError(f"数据集 '{CURRENT_DATASET}' 未定义！请检查 DATASETS 配置。")
    return DATASETS[CURRENT_DATASET]


def _resolve_path(path_value: str) -> str:
    if os.path.isabs(path_value):
        return path_value
    return os.path.join(BASE_DIR, path_value)


def get_active_ontology_path() -> str:
    """返回当前数据集声明的可读取本体文件，拒绝目录或缺失路径。"""
    ontology = DATASET_CONFIG.get("ontology", {})
    configured_path = str(ontology.get("path") or DATASET_CONFIG.get("ontology_file") or "").strip()
    if not configured_path:
        raise RuntimeError(f"数据集 {CURRENT_DATASET} 未声明 ontology.path")

    candidate = Path(configured_path).expanduser()
    if not candidate.is_absolute():
        candidate = Path(DATASET_CONFIG["root_path"]) / candidate
    candidate = candidate.resolve()
    if not candidate.is_file():
        raise RuntimeError(
            f"数据集 {CURRENT_DATASET} 的本体必须是可读取文件，当前为: {candidate}"
        )
    return str(candidate)


def _resolve_ttl_files(ttl_files):
    resolved = {}
    for key, value in ttl_files.items():
        if isinstance(value, list):
            resolved[key] = [_resolve_path(item) for item in value]
        else:
            resolved[key] = _resolve_path(value)
    return resolved


DATASET_CONFIG = get_current_dataset_config()


def refresh_ontop_source() -> str:
    global ONTOP_SOURCE_KEY
    databases = DATASET_CONFIG["databases"]
    requested_key = _env_or_default("FQMA_ONTOP_SOURCE_KEY", default="")
    configured_ontop_keys = [
        source_key for source_key, database in databases.items()
        if isinstance(database.get("ontop"), dict)
        and database["ontop"].get("endpoint_env")
    ]
    preferred_keys = [requested_key, *configured_ontop_keys]
    for source_key in preferred_keys:
        database = databases.get(source_key)
        if database and source_key in configured_ontop_keys:
            ONTOP_SOURCE_KEY = source_key
            return source_key
    # Ontop 是按数据源可选的适配器；没有端点时仍可走原生转换器。
    ONTOP_SOURCE_KEY = ""
    return ""


ONTOP_SOURCE_KEY = ""
refresh_ontop_source()


def is_ontop_enabled_for_source(source_key: str) -> bool:
    database = DATASET_CONFIG["databases"].get(source_key, {})
    # 新生成的 Mapping 只存在于本机，远端 Ontop 尚未热加载它。显式启用
    # generated 版本后改走本地 R2RML 编译器，确保用户查询真正使用本次产物。
    if database.get("active_generated_mapping"):
        return False
    return ONTOP_ENABLED and isinstance(database.get("ontop"), dict) and bool(database["ontop"].get("endpoint_env"))


def is_ontop_enabled_for_current_dataset() -> bool:
    return is_ontop_enabled_for_source(ONTOP_SOURCE_KEY)


def _connection_value(overrides: dict, field: str, default=None):
    """从 manifest 指定的环境变量读取连接项，不在代码中保存部署凭据。"""
    env_name = str(overrides.get(f"{field}_env", "")).strip()
    if env_name:
        value = os.getenv(env_name)
        if value:
            return value
    return overrides.get(field, default)


def get_ontop_endpoint(source_key: str) -> str:
    """读取某个数据源自己的 Ontop 端点；不根据 source_key 名称猜测端口。"""
    database = DATASET_CONFIG["databases"].get(source_key)
    if not database:
        raise KeyError(f"数据源 {CURRENT_DATASET} 中不存在数据库键: {source_key}")
    ontop = database.get("ontop")
    if not isinstance(ontop, dict):
        raise RuntimeError(f"{source_key} 未声明 Ontop 适配器")
    endpoint = _connection_value(ontop, "endpoint")
    if not endpoint:
        env_name = ontop.get("endpoint_env", "")
        raise RuntimeError(f"{source_key} 的 Ontop 端点未配置，请设置环境变量 {env_name}")
    return str(endpoint)


# ── 路径快照 ────────────────────────────────────────────────
ontology_path = get_active_ontology_path()
TTL_FILES = _resolve_ttl_files(DATASET_CONFIG["ttl_files"])
ENABLED_DATABASES = DATASET_CONFIG["enabled_databases"]


def get_dataset_database_connection(dataset_id: str, source_key: str) -> dict:
    """Resolve one source's connection without relying on the active dataset.

    The administrator can inspect GMQA and RODI assets side by side.  Using
    ``DATASET_CONFIG`` here would silently reuse whichever dataset a user last
    selected, so identical source keys such as ``postgresql`` could point to a
    different physical database.  Resolve the declared dataset explicitly.
    """
    dataset_key = str(dataset_id or "").upper()
    dataset = DATASETS.get(dataset_key)
    if not dataset:
        raise KeyError(f"不存在数据源: {dataset_id}")
    database = dataset["databases"].get(source_key)
    if not database:
        raise KeyError(f"数据源 {dataset_key} 中不存在数据库键: {source_key}")

    engine = database["engine"]
    overrides = database.get("connection", {}) or {}
    if engine == "Neo4j":
        return {
            "engine": engine,
            "uri": _connection_value(overrides, "uri", "bolt://127.0.0.1:7687"),
            "user": _connection_value(overrides, "user", ""),
            "password": _connection_value(overrides, "password", ""),
            "database": database["database"],
            "source_key": source_key,
        }
    if engine == "MySQL":
        return {
            "engine": engine,
            "host": _connection_value(overrides, "host", "127.0.0.1"),
            "port": int(_connection_value(overrides, "port", 3306)),
            "user": _connection_value(overrides, "user", ""),
            "password": _connection_value(overrides, "password", ""),
            "database": database["database"],
            "source_key": source_key,
        }
    if engine == "PostgreSQL":
        return {
            "engine": engine,
            "host": _connection_value(overrides, "host", "127.0.0.1"),
            "port": int(_connection_value(overrides, "port", 5432)),
            "user": _connection_value(overrides, "user", ""),
            "password": _connection_value(overrides, "password", ""),
            "database": database["database"],
            "source_key": source_key,
        }
    raise ValueError(f"不支持的数据库引擎: {engine}")


def get_database_connection(source_key: str) -> dict:
    """Resolve a source in the current query dataset (legacy convenience API)."""
    return get_dataset_database_connection(CURRENT_DATASET, source_key)


def get_native_graph_schema(source_key: str) -> dict:
    """Return the explicit property-graph contract for a Neo4j source.

    Neo4j is compiled directly from SPARQL to Cypher.  R2RML belongs only to
    relational sources and is deliberately not consulted by this accessor.
    """
    database = DATASET_CONFIG["databases"].get(source_key)
    if not database:
        raise KeyError(f"数据源 {CURRENT_DATASET} 中不存在数据库键: {source_key}")
    if database.get("engine") != "Neo4j":
        raise ValueError(f"{source_key} 不是 Neo4j 数据源")
    schema = database.get("native_schema")
    if not isinstance(schema, dict):
        raise RuntimeError(f"{source_key} 未声明 Neo4j native_schema")
    return schema


def _first_connection(engine: str) -> dict:
    for source_key, database in DATASET_CONFIG["databases"].items():
        if database["engine"] == engine:
            return get_database_connection(source_key)
    return {"engine": engine, "database": ""}


Neo4j_config = _first_connection("Neo4j")
MySQL_config = _first_connection("MySQL")
Postgre_config = _first_connection("PostgreSQL")
# 兼容管理端旧接口；取值来自当前数据集清单和环境变量，而非代码常量。
Neo4j_user, Neo4j_pwd = Neo4j_config.get("user", ""), Neo4j_config.get("password", "")
MySQL_user, MySQL_pwd = MySQL_config.get("user", ""), MySQL_config.get("password", "")
Postgre_user, Postgre_pwd = Postgre_config.get("user", ""), Postgre_config.get("password", "")

# ── 评测配置 ────────────────────────────────────────────────
# Legacy experiment scripts used to select a hand-written question list from
# this runtime module.  Production evaluation now samples from the complete
# gold file with an explicit seed, so keeping benchmark IDs here is both
# misleading and unnecessary.
TEST_MODE = "all"
SELECTED_QUESTION_IDS: list[str] = []

TEST_DATA_FILE = DATASET_CONFIG.get("test_data_file", "")
VERBOSE_OUTPUT = True
SAVE_INTERMEDIATE_RESULTS = True
SAVE_ERROR_LOGS = True
EXPERIMENT_RESULTS_DIR = 'experiment_results'
SAVE_JSON_RESULTS = True
SAVE_SUMMARY_REPORT = True
SAVE_CSV_METRICS = True
RESULT_FILE_PREFIX = "test_results"
SUMMARY_FILE_PREFIX = "summary_report"
CSV_FILE_PREFIX = "metrics_data"
EXPERIMENT_TAG = "debug_mode"

# ── LLM 语义检查模式 ────────────────────────────────────────
LLM_CHECK_MODE = "advisory"  # advisory 模式：LLM 语义检查仅做建议，不阻断执行（gated 会导致 Rule 3 误杀）
VERBOSE_CHECKING = True


# ── 便捷函数 ────────────────────────────────────────────────
def get_database_display_name(db_key: str) -> str:
    if db_key in DATASET_CONFIG["databases"]:
        return DATASET_CONFIG["databases"][db_key]["display_name"]
    return db_key


def describe_database_source(source_key: str) -> str:
    database = DATASET_CONFIG["databases"].get(source_key)
    if not database:
        return source_key
    return f"{database['engine']} · {database['display_name']}（{database['database']}）"


def is_database_enabled(db_name: str) -> bool:
    return db_name in ENABLED_DATABASES


def print_current_config():
    print("\n" + "=" * 60)
    print(f"当前使用数据集: {CURRENT_DATASET}")
    print("=" * 60)
    print(f"本体文件: {ontology_path}")
    print(f"\n大模型: {MODEL_NAME}（{MODEL_VENDOR}）")
    print(f"启用的数据库:")
    for db_name in ENABLED_DATABASES:
        print(f"  ✓ {db_name}")
    print(f"\n数据库连接信息:")
    print(f"  Neo4j: {Neo4j_config['database']}")
    print(f"  MySQL主库: {MySQL_config['database']}")
    print(f"  PostgreSQL: {Postgre_config['database']}")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    print_current_config()
