"""管理员查询审计接口。"""

from flask import Blueprint, jsonify, request

from management.auth import require_admin_request
from management import query_audit_service as audit


audit_bp = Blueprint("audit", __name__, url_prefix="/api/admin")
WINDOW_OPTIONS = {7, 30, 100}


def admin_only():
    return require_admin_request()


def requested_window(value) -> int:
    try:
        window = int(value)
    except (TypeError, ValueError):
        raise ValueError("统计窗口仅支持 7、30 或 100 条查询")
    if window not in WINDOW_OPTIONS:
        raise ValueError("统计窗口仅支持 7、30 或 100 条查询")
    return window


@audit_bp.route("/query-audit", methods=["GET", "OPTIONS"])
def query_audit_list():
    if request.method == "OPTIONS":
        return "", 204
    _, error = admin_only()
    if error:
        return error
    try:
        window = requested_window(request.args.get("window", 30))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    items = audit.list_query_audits(window)
    return jsonify({
        "window": window,
        "items": items,
        "metrics": audit.query_metrics(items),
        "window_options": sorted(WINDOW_OPTIONS),
    })


@audit_bp.route("/query-audit/snapshots", methods=["POST", "OPTIONS"])
def record_query_audit_snapshot():
    if request.method == "OPTIONS":
        return "", 204
    actor, error = admin_only()
    if error:
        return error
    try:
        window = requested_window((request.get_json(silent=True) or {}).get("window", 30))
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 400}), 400
    snapshot = audit.record_accuracy_snapshot(window, actor["username"])
    return jsonify({"success": True, "snapshot": snapshot})


@audit_bp.route(
    "/query-audit/<query_id>/evaluation",
    methods=["POST", "PUT", "OPTIONS"],
)
def update_query_audit_evaluation(query_id):
    if request.method == "OPTIONS":
        return "", 204
    actor, error = admin_only()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("is_correct"), bool):
        return jsonify({"error": "is_correct 必须是布尔值", "code": 400}), 400
    try:
        item = audit.update_evaluation(query_id, data["is_correct"], actor["username"])
    except ValueError as exc:
        return jsonify({"error": str(exc), "code": 404}), 404
    return jsonify({"success": True, "item": item})
