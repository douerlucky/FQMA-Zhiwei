import logging
import math
import re
import sys
import threading
import uuid
from collections import deque
from datetime import datetime
from time import monotonic, perf_counter

from flask import Blueprint, current_app, jsonify, request

from fqma_engine import config
from fqma_engine.service import FqmaQueryService
from management.auth import require_user_request
from management import query_audit_service as query_audit

query_bp = Blueprint("query", __name__, url_prefix="/api")
# sessions 暂存用户会话历史；session_owners 防止其他登录用户
# 猜到 session_id 后读取对方轨迹。
sessions, session_owners, redirectors, processor = {}, {}, {}, None
# 当前工作流使用请求期间的全局数据集配置，日志采集还会替换
# 进程级 stdout。后端必须单飞，不能只依赖前端按钮禁用。
_QUERY_SLOTS = threading.BoundedSemaphore(config.WEB_QUERY_MAX_CONCURRENCY)
_QUERY_RATE_LOCK = threading.Lock()
_QUERY_STARTS = deque()
_SOCKET_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _emit_to_request_socket(socket_server, socket_id, payload):
    """仅向发起该 HTTP 请求的 Socket.IO room 发送轨迹。

    socket_id 缺失/断开时不广播；最终结果仍会通过 HTTP 响应返回。
    这样断线不会弄丢答案，也不会把查询轨迹广播给所有公网访客。
    """
    if not socket_id:
        return
    try:
        socket_server.emit("thinking", payload, to=socket_id)
    except Exception:
        # 浏览器刷新或 VPN 瞬断只影响流式轨迹，不能让联邦查询失败。
        logging.info("Socket.IO 客户已断开，将仅依赖 HTTP 返回最终结果", exc_info=True)


def _reserve_query_budget(now=None):
    """为本次查询预留全局小时额度；返回 (是否通过, 重试秒数)。"""
    current = monotonic() if now is None else float(now)
    cutoff = current - 3600.0
    with _QUERY_RATE_LOCK:
        while _QUERY_STARTS and _QUERY_STARTS[0] <= cutoff:
            _QUERY_STARTS.popleft()
        if len(_QUERY_STARTS) >= config.WEB_QUERY_HOURLY_LIMIT:
            retry_after = max(1, math.ceil(3600.0 - (current - _QUERY_STARTS[0])))
            return False, retry_after
        _QUERY_STARTS.append(current)
    return True, 0


class PrintRedirector:
    """把算法模块原本 print 到终端的思考过程，转发成 Socket.IO 实时消息。"""
    # 原始行很可能包含数十条数据库记录或长 SQL；完整结果会在最终表格展示，
    # 轨迹只保留足够排错的片段，避免把答辩界面撑成一面日志墙。
    MAX_VISIBLE_LOG_CHARS = 1600

    def __init__(self, socketio, message_id, socket_id):
        self.socketio, self.message_id, self.socket_id, self.is_active = socketio, message_id, socket_id, True
    def write(self, text):
        if self.is_active and text.strip():
            visible_text = text.strip()
            if len(visible_text) > self.MAX_VISIBLE_LOG_CHARS:
                visible_text = (
                    visible_text[:self.MAX_VISIBLE_LOG_CHARS]
                    + "\n…（执行日志过长，已折叠；完整查询结果请看下方结果表）"
                )
            _emit_to_request_socket(
                self.socketio,
                self.socket_id,
                {"type": "thinking", "message_id": self.message_id, "data": visible_text},
            )
    def flush(self): pass
    def __enter__(self): self.original = sys.stdout; sys.stdout = self; return self
    def __exit__(self, *_): sys.stdout = self.original; self.is_active = False


def socketio(): return current_app.extensions["socketio"]
def user_only():
    _, error = require_user_request()
    return error
def get_processor():
    # 延迟创建查询服务：后端刚启动时不立即加载复杂的 Agent/数据库资源。
    global processor
    if processor is None: processor = FqmaQueryService()
    return processor


def _request_boolean(data, field, default):
    """开关只接受 JSON boolean，避免字符串 ``"false"`` 被 Python 当成 True。"""
    if field not in data:
        return bool(default), None
    if not isinstance(data[field], bool):
        return None, (jsonify({"error": f"{field} 必须是布尔值", "code": 400}), 400)
    return data[field], None


def _query_busy_response():
    return jsonify({
        "error": "系统正在执行另一条联邦查询，请等当前查询完成后重试",
        "code": "QUERY_BUSY",
        "retryable": True,
    }), 429


def _query_rate_limited_response(retry_after):
    response = jsonify({
        "error": "演示服务本小时查询次数已达上限，为保护模型额度已暂停新查询",
        "code": "QUERY_RATE_LIMITED",
        "retryable": True,
        "retry_after": retry_after,
    })
    response.headers["Retry-After"] = str(retry_after)
    return response, 429


@query_bp.route("/query", methods=["POST", "OPTIONS"])
def handle_query():
    # 1. 跨域预检请求不执行真实查询。
    if request.method == "OPTIONS": return "", 204
    actor, error = require_user_request()
    if error: return error

    # 2. 接收用户问题、前端消息 ID 与本体/修复开关。
    data = request.get_json(silent=True) or {}
    question = str(data.get("question") or "").strip()
    message_id = str(data.get("message_id") or "").strip()
    socket_id = data.get("socket_id")
    if socket_id is not None:
        socket_id = str(socket_id).strip()
        if not _SOCKET_ID_PATTERN.fullmatch(socket_id):
            return jsonify({"error": "socket_id 格式无效", "code": 400}), 400
    if not question: return jsonify({"error": "问题不能为空", "code": 400}), 400
    if len(question) > config.MAX_WEB_QUERY_LENGTH:
        return jsonify({
            "error": f"问题过长，请精简到 {config.MAX_WEB_QUERY_LENGTH} 个字符以内",
            "code": 400,
        }), 400

    # 模型由管理员在“智能体管理”中统一配置。普通用户不能通过请求参数
    # 切换全局模型，避免不同用户的查询相互影响系统运行状态。
    if "model" in data:
        return jsonify({"error": "普通用户不可指定模型，请由管理员在智能体管理中配置", "code": 403}), 403

    # 本体和修复开关是本请求的不可变运行选项，绝不能写回全局 config；
    # 否则两个用户并发查询会互相切换实验条件，ON/OFF 演示无法复核。
    use_ontology, option_error = _request_boolean(data, "use_ontology", config.is_ontology)
    if option_error: return option_error
    use_repair, option_error = _request_boolean(data, "use_repair", config.is_use_repair)
    if option_error: return option_error

    requested_dataset = str(data.get("dataset") or config.CURRENT_DATASET).strip().upper()
    if requested_dataset not in config.DATASETS:
        return jsonify({"error": "不支持的数据集", "code": 400}), 400

    # 非阻塞单飞：重复点击直接返回可重试状态，不排队、不调用 LLM。
    if not _QUERY_SLOTS.acquire(blocking=False):
        return _query_busy_response()

    budget_available, retry_after = _reserve_query_budget()
    if not budget_available:
        _QUERY_SLOTS.release()
        return _query_rate_limited_response(retry_after)

    # 3. 复用已有会话；第一次提问则创建新的 session_id 与历史列表。
    requested_session_id = str(data.get("session_id") or "").strip()
    username = actor["username"]
    if (
        requested_session_id in sessions
        and session_owners.get(requested_session_id) == username
    ):
        session_id = requested_session_id
    else:
        session_id = str(uuid.uuid4())
        sessions[session_id] = []
        session_owners[session_id] = username

    # 4. 查询期间把 Agent 的思考过程实时推送给前端，而不必等全部完成。
    trace_messages = []

    redirector = PrintRedirector(socketio(), message_id, socket_id) if message_id else None

    def emit_thinking(message):
        # 审计保存结构化 Agent 轨迹；Socket.IO 仍负责向用户实时推送。
        query_audit.append_trace_message(trace_messages, message)
        _emit_to_request_socket(
            socketio(),
            socket_id,
            {"type": "thinking", "message_id": message_id, "data": message},
        )

    started_at = perf_counter()
    try:
        if redirector: redirector.__enter__()
        # 数据集切换与完整查询共用同一把锁，保证 GMQA/RODI 不会串库。
        FqmaQueryService.switch_dataset(requested_dataset)
        query_service = FqmaQueryService(
            use_ontology=use_ontology,
            use_repair=use_repair,
        )
        result = query_service.run(question, thinking_callback=emit_thinking)
    except Exception as exc:
        logging.exception("处理查询异常"); result = {"success": False, "code": 500, "error": str(exc)}
    finally:
        if redirector: redirector.__exit__(None, None, None)
        _QUERY_SLOTS.release()
    duration_ms = (perf_counter() - started_at) * 1000
    # Socket.IO events disappear after a reload. Persist the request-local
    # workflow events (rather than global stdout) so history can replay the
    # same validation failures and repair attempts without cross-request logs.
    result = query_audit.attach_execution_trace(result, trace_messages)
    # 5. 推送最终结果，同时把本次问答写入该会话的内存历史。
    _emit_to_request_socket(
        socketio(),
        socket_id,
        {"type": "result", "message_id": message_id, "data": result},
    )
    record = {"id": str(uuid.uuid4()), "question": question, "response": result, "timestamp": datetime.now().isoformat()}; sessions[session_id].append(record)
    try:
        audit_event = query_audit.record_query_audit(query_audit.build_query_audit(
            question=question,
            result=result,
            dataset=requested_dataset,
            model=str(config.MODEL_NAME),
            username=actor["username"],
            duration_ms=duration_ms,
            trace_messages=trace_messages,
            backend_instance_id=current_app.config["SERVER_INSTANCE_ID"],
        ))
    except Exception:
        # 审计不可用不能让已经完成的查询在 API 层被误报为失败。
        logging.exception("写入查询审计记录失败")
        audit_event = None
    return jsonify({
        "session_id": session_id,
        "query_id": record["id"],
        "audit_id": audit_event["id"] if audit_event else None,
        "backend_instance_id": current_app.config["SERVER_INSTANCE_ID"],
        "result": result,
    })


@query_bp.route("/history/<session_id>", methods=["GET", "OPTIONS"])
def history(session_id):
    # 根据 session_id 返回该用户本次会话内已完成的问答记录。
    if request.method == "OPTIONS": return "", 204
    actor, error = require_user_request()
    if error: return error
    if (
        session_id not in sessions
        or session_owners.get(session_id) != actor["username"]
    ):
        # 不区分“不存在”和“属于其他用户”，避免泄露会话 ID。
        return jsonify({"error": "会话不存在", "code": 404}), 404
    return jsonify({"session_id": session_id, "history": sessions[session_id]})


@query_bp.route("/health", methods=["GET", "OPTIONS"])
def health():
    # 健康检查供前端判断后端是否重启，以及旧 token 是否应失效。
    if request.method == "OPTIONS": return "", 204
    return jsonify({
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "instance_id": current_app.config["SERVER_INSTANCE_ID"],
    })


@query_bp.route("/models", methods=["GET", "OPTIONS"])
def available_models():
    """返回普通用户可见的当前运行状态，不提供模型选择列表。"""
    if request.method == "OPTIONS": return "", 204
    if (error := user_only()): return error
    return jsonify({
        "current_model": config.MODEL_NAME,
        "is_ontology": config.is_ontology,
        "is_use_repair": config.is_use_repair,
    })


@query_bp.route("/switch-dataset", methods=["POST", "OPTIONS"])
def switch_dataset():
    # 普通用户切换查询数据集后，清空旧 processor，使下一次查询按新数据集重新初始化。
    if request.method == "OPTIONS": return "", 204
    if (error := user_only()): return error
    dataset = str((request.get_json(silent=True) or {}).get("dataset") or "").strip().upper()
    if not _QUERY_SLOTS.acquire(blocking=False):
        return _query_busy_response()
    try:
        FqmaQueryService.switch_dataset(dataset)
        global processor; processor = None
        return jsonify({"success": True, "current_dataset": config.CURRENT_DATASET})
    except ValueError:
        return jsonify({"error": "不支持的数据集"}), 400
    finally:
        _QUERY_SLOTS.release()
