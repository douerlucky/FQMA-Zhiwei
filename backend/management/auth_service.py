"""用户认证业务；数据库访问不放在 Flask 路由中。"""

import hashlib
import hmac
import os
import threading

import pymysql
from pymysql.cursors import DictCursor
from werkzeug.security import check_password_hash, generate_password_hash

from fqma_engine import config


# 当前是单进程演示服务；公开注册时仍可能收到两个并发请求。
# 旧表若不是 AUTO_INCREMENT，其 MAX(id)+1 逻辑需在进程内串行。
_REGISTER_LOCK = threading.Lock()


def get_manage_db_connection():
    # 所有用户管理数据库操作统一从这里获取连接，避免把账号配置散落到路由文件。
    return pymysql.connect(
        host=os.getenv("FQMA_MANAGE_MYSQL_HOST", "127.0.0.1"),
        port=int(os.getenv("FQMA_MANAGE_MYSQL_PORT", "3306")),
        user=os.getenv("FQMA_MANAGE_MYSQL_USER", config.MySQL_user),
        password=os.getenv("FQMA_MANAGE_MYSQL_PASSWORD", config.MySQL_pwd),
        database=os.getenv("FQMA_MANAGE_MYSQL_DATABASE", "FQMA_Manage"),
        charset="utf8mb4",
        cursorclass=DictCursor,
        connect_timeout=5,
        read_timeout=10,
        write_timeout=10,
    )


def get_user_columns(cursor):
    # 兼容已有 users 表的不同列名，例如 id/user_id、password/password_hash。
    cursor.execute("SHOW COLUMNS FROM users")
    names = {item["Field"] for item in cursor.fetchall()}
    def choose(*candidates): return next((item for item in candidates if item in names), None)
    columns = {"id": choose("id", "user_id"), "username": choose("username", "name", "user_name", "account"), "password": choose("password_hash", "password", "passwd"), "role": choose("role", "user_role")}
    if not all((columns["username"], columns["password"], columns["role"])):
        raise ValueError("users 表需要包含用户名、密码和角色字段")
    return columns


def password_matches(stored, submitted):
    # 优先按 Werkzeug 的加密密码格式校验；兼容旧表可能保存的明文或 SHA-256 值。
    stored = str(stored or "")
    try:
        if check_password_hash(stored, submitted): return True
    except (ValueError, TypeError):
        pass
    sha256 = hashlib.sha256(submitted.encode("utf-8")).hexdigest()
    return hmac.compare_digest(stored, submitted) or hmac.compare_digest(stored, sha256)


def login(username, password):
    # 1. 查询指定用户名的一条用户记录。
    with get_manage_db_connection() as connection:
        with connection.cursor() as cursor:
            cols = get_user_columns(cursor)
            selected_id = f"`{cols['id']}` AS id," if cols["id"] else "NULL AS id,"
            cursor.execute(f"SELECT {selected_id} `{cols['username']}` AS username, `{cols['password']}` AS password, `{cols['role']}` AS role FROM users WHERE `{cols['username']}` = %s LIMIT 1", (username,))
            user = cursor.fetchone()
    # 2. 用户不存在或密码不匹配，统一返回 None，避免泄露账号是否存在。
    if not user or not password_matches(user["password"], password):
        return None

    # 3. 规范化角色字段后，把用户信息交还给路由层签发 token。
    user["role"] = str(user["role"] or "user").lower()
    return user


def register(username, password):
    with _REGISTER_LOCK:
        # 1. 先检查用户名是否已存在。
        with get_manage_db_connection() as connection:
            with connection.cursor() as cursor:
                cols = get_user_columns(cursor)
                cursor.execute(f"SELECT 1 FROM users WHERE `{cols['username']}` = %s LIMIT 1", (username,))
                if cursor.fetchone():
                    raise ValueError("用户名已存在")
                # 2. 新密码只保存哈希值，数据库里不存可直接读取的明文密码。
                names, values = [cols["username"], cols["password"], cols["role"]], [username, generate_password_hash(password), "user"]
                if cols["id"]:
                    cursor.execute(f"SELECT COALESCE(MAX(`{cols['id']}`), 0) + 1 AS next_id FROM users")
                    names.insert(0, cols["id"]); values.insert(0, cursor.fetchone()["next_id"])
                fields = ", ".join(f"`{name}`" for name in names)
                placeholders = ", ".join(["%s"] * len(values))
                cursor.execute(f"INSERT INTO users ({fields}) VALUES ({placeholders})", values)
            # 3. commit 后，插入操作才会真正写入数据库。
            connection.commit()
