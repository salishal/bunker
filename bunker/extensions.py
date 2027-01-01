"""Общие расширения Flask (вынесены отдельно, чтобы избежать циклических импортов)."""
from flask_socketio import SocketIO

socketio = SocketIO(async_mode="threading", cors_allowed_origins=None)
