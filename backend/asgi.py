"""ASGI entry point for granian: `granian --interface asgi backend.asgi:app` (normally via `scripts/serve.sh`).

Forwarded headers are handled inside the app (`backend.api.proxy`), also for Unix-socket connections.
"""

from backend.app import create_app

app = create_app()
