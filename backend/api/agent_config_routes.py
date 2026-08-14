"""智能体运行时配置接口。"""

from flask import Blueprint, jsonify, request

from management.auth import require_admin_request
from management import agent_config_service


agent_config_bp = Blueprint("agent_config", __name__, url_prefix="/api/admin")


@agent_config_bp.route("/agent-config", methods=["GET", "PUT", "OPTIONS"])
def manage_agent_config():
    if request.method == "OPTIONS":
        return "", 204
    _, error = require_admin_request()
    if error:
        return error
    if request.method == "GET":
        return jsonify(agent_config_service.serialize_agent_config())
    try:
        config = agent_config_service.update_agent_config(request.get_json(silent=True) or {})
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    return jsonify({"success": True, "config": config})
