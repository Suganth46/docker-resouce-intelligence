"""Start a dedicated, single-worker central instance with TLS termination."""

import os
import re

from fastapi import FastAPI

from .receiver import Fleet


def create_app():
    fleet = Fleet(os.environ["DRI_FLEET_DATA"], os.environ["DRI_FLEET_REGISTRY"])
    operator = os.environ["DRI_OPERATOR_SHA256"]
    if not re.fullmatch("[a-f0-9]{64}", operator):
        raise ValueError("Expected a SHA-256 operator digest")
    app = FastAPI()
    fleet.install(app, operator)
    if os.getenv("DRI_FLEET_VIEW_SHA256") or os.getenv("DRI_USERS_FILE"):
        from .dashboard import install
        install(app, fleet)
    return app
