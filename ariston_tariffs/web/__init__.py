"""Web page and JSON API. See app.py for the routes."""

from .app import create_app, main, serve
from .api import COLLECTOR_KEY, CONFIG_KEY, STARTED_KEY

__all__ = ["create_app", "serve", "main", "STARTED_KEY", "CONFIG_KEY", "COLLECTOR_KEY"]
