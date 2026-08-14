import re

from flask import current_app, jsonify, request
from itsdangerous import URLSafeTimedSerializer


VALID_ROLES = {"admin", "user"}


def serializer():
    # Serializer 负责把 Python 字典签名成 token，或验证 token 是否被篡改。
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="fqma-auth")


def user_roles(raw_role):
    """将 users.role 规范为可登录的角色列表。

    旧账号保持 ``admin`` 或 ``user`` 即可：管理员天然继承普通用户权限，
    因而可在登录页选择任一工作台；也兼容显式写为 ``admin,user`` 或
    ``admin|user``。令牌只保存本次选择的身份，因此管理员会话不会获得查询
    工作台入口，反之亦然。
    """
    roles = []
    # 数据库字段通常是字符串；已签发令牌中的 roles 则是列表，两种格式都兼容。
    values = raw_role if isinstance(raw_role, (list, tuple, set)) else re.split(r"[\s,;|/]+", str(raw_role or "").lower())
    for value in values:
        value = str(value).strip().lower()
        if value in VALID_ROLES and value not in roles:
            roles.append(value)
    # 管理员可以选择以普通用户身份进入查询台，但该会话会签发 user 令牌，
    # 不会把管理权限带进查询工作台。
    if "admin" in roles and "user" not in roles:
        roles.append("user")
    return roles or ["user"]


def make_token(user, active_role=None):
    # token 中只保存用户 ID、用户名和本次选择的身份，不保存密码等敏感信息。
    roles = user_roles(user.get("role"))
    role = active_role if active_role in roles else roles[0]
    return serializer().dumps({
        "id": user.get("id"),
        "username": user["username"],
        "role": role,
        "roles": roles,
    })


def require_token_request():
    """验证登录令牌，但不限制当前会话处于哪一种身份。"""
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith("Bearer "):
        return None, (jsonify({"error": "未登录或登录已失效", "code": 401}), 401)

    try:
        payload = serializer().loads(
            authorization.removeprefix("Bearer ").strip(),
            max_age=12 * 60 * 60,
        )
    except Exception:
        return None, (jsonify({"error": "登录凭证无效或已过期", "code": 401}), 401)
    return payload, None


def require_role_request(allowed_roles):
    """验证当前请求令牌是否处于允许访问该工作台的身份。"""
    # 1. 从 HTTP 请求头读取前端携带的 Authorization: Bearer <token>。
    # 2. 验证 token 签名与有效期；这里设为 12 小时。
    payload, error = require_token_request()
    if error:
        return None, error
    # 3. 同一个双身份账号在不同登录会话中只能访问当前选择的工作台。
    if payload.get("role") not in allowed_roles:
        expected = "管理员" if "admin" in allowed_roles else "普通用户"
        return None, (jsonify({"error": f"需要{expected}身份登录", "code": 403}), 403)

    # 4. 返回当前身份，路由可用于写操作日志。
    return payload, None


def require_admin_request():
    return require_role_request({"admin"})


def require_user_request():
    return require_role_request({"user"})
