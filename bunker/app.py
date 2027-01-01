"""Точка входа приложения «Бункер»."""
import os

from flask import Flask, request, session

from config import Config
from database import init_db
from extensions import socketio
from routes.api_routes import bp as api_bp
from routes.auth_routes import bp as auth_bp
from routes.page_routes import bp as pages_bp
from services import auth_service, game_service
import sockets  # noqa: F401  — регистрирует обработчики Socket.IO


def create_app(config_object=Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object)

    init_db(app.config["DATABASE_PATH"])
    with app.app_context():
        game_service.sync_modifier_names()
        game_service.ensure_missing_traits()

    app.register_blueprint(pages_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(api_bp)

    @app.context_processor
    def inject_current_user():
        user_id = session.get("user_id")
        user = auth_service.get_user(user_id) if user_id else None
        return {"current_user": user}

    @app.after_request
    def add_no_store_header(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    socketio.init_app(app)
    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    socketio.run(
        app,
        host="0.0.0.0",
        port=port,
        debug=True,
        allow_unsafe_werkzeug=True,
    )
