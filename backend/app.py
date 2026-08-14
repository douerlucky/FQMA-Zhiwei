"""应用装配入口。

这里不写业务逻辑：接口在 api，管理业务在 management，联邦查询能力在 fqma_engine。
"""

import logging
import os
import secrets
import uuid

from flask import Flask
from flask_cors import CORS
from flask_socketio import SocketIO

from api import register_blueprints


def create_app():
    # Flask 应用工厂：集中完成配置、跨域、Socket.IO 和路由注册。
    app = Flask(__name__)
    secret_key = os.getenv("FQMA_SECRET_KEY", "").strip()
    if not secret_key:
        # 绝不使用仓库中可预测的默认密钥。随机后备值会在重启后使旧
        # token 失效；正式部署应在 backend/.env 持久化 FQMA_SECRET_KEY。
        secret_key = secrets.token_urlsafe(48)
        logging.warning("FQMA_SECRET_KEY 未配置；本次进程已使用随机密钥")
    app.config["SECRET_KEY"] = secret_key
    # 每次后端进程启动生成新的标识，供前端判断旧登录状态是否应作废。
    app.config["SERVER_INSTANCE_ID"] = str(uuid.uuid4())
    # 允许前端开发服务器跨域访问后端 /api 接口。
    CORS(app, resources={r"/api/*": {"origins": "*"}})
    socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")
    app.extensions["socketio"] = socketio
    # 将登录、管理、查询三类接口挂载到 Flask 应用。
    register_blueprints(app)
    return app, socketio


logging.basicConfig(filename="app.log", level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
app, socketio = create_app()


if __name__ == "__main__":
    # 直接运行 python app.py 时，从这里启动后端服务。
    # 比赛架构要求 Python/Agent 在演示电脑本地运行；默认不对外
    # 暴露 9098。只有明确的联调环境才应设置 FQMA_HOST 覆盖。
    socketio.run(app, host=os.getenv("FQMA_HOST", "127.0.0.1"), port=int(os.getenv("FQMA_PORT", "9098")), debug=False, use_reloader=False, allow_unsafe_werkzeug=True)
