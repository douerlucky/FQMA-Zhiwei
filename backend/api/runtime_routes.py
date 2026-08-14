"""管理员运行时配置接口：统一管理工作流级模型与查询参数。"""

from flask import Blueprint, jsonify, request

from fqma_engine import config
from management.auth import require_admin_request


runtime_bp = Blueprint("runtime", __name__, url_prefix="/api/admin")


def _model_payload():
    """返回展示给管理端的全局模型配置，不暴露任何密钥信息。"""
    return {
        "current_model_key": config.get_current_model_key(),
        "current_model": config.MODEL_NAME,
        "models": config.get_available_models(),
    }


def _settings_payload():
    return {
        **_model_payload(),
        "temperature": config.llm_temperature,
        "routing_candidate_top_k": config.ROUTING_CANDIDATE_RANK_LIMIT,
        "max_repair_iterations": config.iter_nums,
    }


@runtime_bp.route("/runtime/model", methods=["GET", "PUT", "OPTIONS"])
def manage_runtime_model():
    """仅管理员可读取或切换所有智能体共用的推理模型。"""
    if request.method == "OPTIONS":
        return "", 204

    _, error = require_admin_request()
    if error:
        return error

    if request.method == "GET":
        return jsonify(_model_payload())

    model_key = str((request.get_json(silent=True) or {}).get("model", "")).strip().lower()
    if not model_key:
        return jsonify({"error": "请选择要启用的模型", "code": 400}), 400

    try:
        config.update_runtime_settings(model_key=model_key)
    except (ValueError, RuntimeError) as exc:
        # 例如目标模型尚未配置访问凭证；不输出任何凭证值。
        return jsonify({"error": str(exc), "code": 400}), 400

    return jsonify({"success": True, **_model_payload()})


@runtime_bp.route("/runtime/settings", methods=["GET", "PUT", "OPTIONS"])
def manage_runtime_settings():
    """读取或保存全局模型、温度、路由 Top-K 与修复迭代上限。"""
    if request.method == "OPTIONS":
        return "", 204

    _, error = require_admin_request()
    if error:
        return error

    if request.method == "GET":
        return jsonify(_settings_payload())

    data = request.get_json(silent=True) or {}
    kwargs = {}
    if "model" in data:
        kwargs["model_key"] = data.get("model")
    if "temperature" in data:
        kwargs["temperature"] = data.get("temperature")
    if "routing_candidate_top_k" in data:
        kwargs["routing_candidate_top_k"] = data.get("routing_candidate_top_k")
    if "max_repair_iterations" in data:
        kwargs["max_repair_iterations"] = data.get("max_repair_iterations")
    try:
        settings = config.update_runtime_settings(**kwargs)
    except (TypeError, ValueError, RuntimeError) as exc:
        return jsonify({"error": str(exc), "code": 400}), 400

    return jsonify({"success": True, **settings, "models": config.get_available_models()})
