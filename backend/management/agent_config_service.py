"""管理员可见的运行时智能体配置。

这里仅暴露确实被查询工作流读取的参数。配置作用于当前后端进程，重启后会
回到 .env / config.py 的默认值；不把密钥和数据库连接信息交给管理端。
"""

from __future__ import annotations

from fqma_engine import config


def _bounded_integer(value, *, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} 必须是整数")
    if not minimum <= number <= maximum:
        raise ValueError(f"{field} 仅支持 {minimum} 到 {maximum}")
    return number


def _bounded_float(value, *, field: str, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} 必须是数字")
    if not minimum <= number <= maximum:
        raise ValueError(f"{field} 仅支持 {minimum:g} 到 {maximum:g}")
    return number


def serialize_agent_config() -> dict:
    """Return settings grouped by their actual owning agent."""
    return {
        "global": {
            "model": config.get_current_model_key(),
            "models": config.get_available_models(),
        },
        "planning": {
            "few_shot_examples": int(config.example_use),
        },
        "repair": {
            "max_iterations": int(config.iter_nums),
        },
        "routing": {
            "candidate_rank_limit": int(config.ROUTING_CANDIDATE_RANK_LIMIT),
        },
        "executor": {
            "timeout_seconds": float(config.DB_QUERY_TIMEOUT_SECONDS),
        },
        "aggregation": {
            "strategy": "共享实体连接、去重与统一解释",
            "editable": False,
        },
    }


def update_agent_config(payload: dict) -> dict:
    """Validate and apply an administrator's process-local configuration."""
    if not isinstance(payload, dict):
        raise ValueError("配置必须为对象")

    if "model" in payload:
        config.switch_model(str(payload["model"]).strip().lower())

    planning = payload.get("planning")
    if planning is not None:
        if not isinstance(planning, dict):
            raise ValueError("规划智能体配置必须为对象")
        if "few_shot_examples" in planning:
            config.example_use = _bounded_integer(
                planning["few_shot_examples"],
                field="Few-shot 样例数",
                minimum=0,
                maximum=10,
            )

    repair = payload.get("repair")
    if repair is not None:
        if not isinstance(repair, dict):
            raise ValueError("修复智能体配置必须为对象")
        if "max_iterations" in repair:
            config.iter_nums = _bounded_integer(
                repair["max_iterations"],
                field="最大修复迭代次数",
                minimum=0,
                maximum=5,
            )

    routing = payload.get("routing")
    if routing is not None:
        if not isinstance(routing, dict):
            raise ValueError("路由智能体配置必须为对象")
        if "candidate_rank_limit" in routing:
            config.ROUTING_CANDIDATE_RANK_LIMIT = _bounded_integer(
                routing["candidate_rank_limit"],
                field="候选排序 Top-K",
                minimum=1,
                maximum=10,
            )

    executor = payload.get("executor")
    if executor is not None:
        if not isinstance(executor, dict):
            raise ValueError("执行智能体配置必须为对象")
        if "timeout_seconds" in executor:
            config.DB_QUERY_TIMEOUT_SECONDS = _bounded_float(
                executor["timeout_seconds"],
                field="数据库查询超时",
                minimum=5,
                maximum=180,
            )

    return serialize_agent_config()
