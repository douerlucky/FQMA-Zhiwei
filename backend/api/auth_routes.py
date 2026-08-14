import logging

import pymysql
from flask import Blueprint, jsonify, request

from fqma_engine import config
from management.auth import make_token, require_token_request, user_roles
from management.auth_service import login as login_user, register as register_user

auth_bp = Blueprint("auth", __name__, url_prefix="/api")


@auth_bp.route("/auth-config", methods=["GET", "OPTIONS"])
def auth_config():
    """返回登录页需要的非敏感开关。"""
    if request.method == "OPTIONS":
        return "", 204
    return jsonify({"registration_enabled": bool(config.ALLOW_PUBLIC_REGISTRATION)})


@auth_bp.route("/login", methods=["POST", "OPTIONS"])
def login():
    # 浏览器跨域预检请求：不执行业务，只告知浏览器该接口可访问。
    if request.method == "OPTIONS": return "", 204

    # 1. 从前端 JSON 请求体中读取用户名和密码。
    data = request.get_json(silent=True) or {}
    username, password = str(data.get("username", "")).strip(), str(data.get("password", ""))
    requested_role = str(data.get("requested_role", "")).strip().lower()

    # 2. 先做最基础的参数校验，避免空数据进入数据库查询。
    if not username or not password:
        return jsonify({"error": "请输入用户名和密码", "code": 400}), 400
    if requested_role and requested_role not in {"admin", "user"}:
        return jsonify({"error": "请选择有效的登录身份", "code": 400}), 400

    # 3. 调用业务层验证用户名和密码；路由层不直接写 SQL。
    try: user = login_user(username, password)
    except (pymysql.MySQLError, ValueError) as exc:
        logging.exception("登录数据库连接失败"); return jsonify({"error": f"登录服务暂不可用：{exc}", "code": 503}), 503

    # 4. 账号不存在或密码错误时，不签发登录凭证。
    if not user: return jsonify({"error": "用户名或密码错误", "code": 401}), 401

    # 5. 一个账号可以在 role 字段中声明多个身份（例如 admin,user）；本次登录
    # 必须明确选择其拥有的其中一种。管理员令牌与用户令牌严格分离。
    roles = user_roles(user.get("role"))
    active_role = requested_role or roles[0]
    if active_role not in roles:
        return jsonify({
            "error": "当前账号未授予所选身份权限，请选择其已有身份后重试",
            "code": 403,
            "roles": roles,
        }), 403

    # 6. 登录成功：token 仅携带本次选择的身份，避免管理员会话进入查询台。
    return jsonify({
        "success": True,
        "token": make_token(user, active_role),
        "username": user["username"],
        "role": active_role,
        "roles": roles,
    })


@auth_bp.route("/switch-role", methods=["POST", "OPTIONS"])
def switch_role():
    """在同一双身份账号内切换工作台，并签发对应身份的新令牌。"""
    if request.method == "OPTIONS": return "", 204

    payload, error = require_token_request()
    if error:
        return error

    requested_role = str((request.get_json(silent=True) or {}).get("requested_role", "")).strip().lower()
    roles = user_roles(payload.get("roles") or payload.get("role"))
    if requested_role not in {"admin", "user"} or requested_role not in roles:
        return jsonify({"error": "当前账号未授予所选身份权限", "code": 403}), 403

    user = {
        "id": payload.get("id"),
        "username": payload.get("username"),
        "role": ",".join(roles),
    }
    return jsonify({
        "success": True,
        "token": make_token(user, requested_role),
        "username": user["username"],
        "role": requested_role,
        "roles": roles,
    })


@auth_bp.route("/register", methods=["POST", "OPTIONS"])
def register():
    # 1. 跨域预检请求直接返回成功。
    if request.method == "OPTIONS": return "", 204

    # 竞赛演示环境默认不允许公网访客自助创建可调用 LLM 的账号。
    if not config.ALLOW_PUBLIC_REGISTRATION:
        return jsonify({
            "error": "演示期间已关闭公开注册，请使用已分配账号",
            "code": 403,
        }), 403

    # 2. 读取注册表单数据。
    data = request.get_json(silent=True) or {}
    username, password = str(data.get("username", "")).strip(), str(data.get("password", ""))

    # 3. 在进入数据库前完成格式校验。
    if not 2 <= len(username) <= 50: return jsonify({"error": "用户名长度应为 2—50 个字符", "code": 400}), 400
    if len(password) < 6: return jsonify({"error": "密码至少需要 6 个字符", "code": 400}), 400

    # 4. 交给业务层检查重名、加密密码并写入 users 表。
    try: register_user(username, password)
    except ValueError as exc: return jsonify({"error": str(exc), "code": 409}), 409
    except pymysql.MySQLError as exc:
        logging.exception("注册数据库写入失败"); return jsonify({"error": f"注册服务暂不可用：{exc}", "code": 503}), 503
    # 5. 201 表示资源（新用户）创建成功。
    return jsonify({"success": True, "message": "注册成功，请登录"}), 201
