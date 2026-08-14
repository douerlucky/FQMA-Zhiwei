"""HTTP 接口层：只接收请求、调用业务层、返回 JSON。"""

from .auth_routes import auth_bp
from .asset_routes import asset_bp
from .audit_routes import audit_bp
from .agent_config_routes import agent_config_bp
from .query_routes import query_bp
from .runtime_routes import runtime_bp


def register_blueprints(app):
    app.register_blueprint(auth_bp)
    app.register_blueprint(asset_bp)
    app.register_blueprint(audit_bp)
    app.register_blueprint(agent_config_bp)
    app.register_blueprint(runtime_bp)
    app.register_blueprint(query_bp)
