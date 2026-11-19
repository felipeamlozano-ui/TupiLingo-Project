"""TupiLingo Voice Pipeline Observatory dashboard package."""

from voice_pipeline.dashboard.router import (
    BatchTriggerRequest,
    create_dashboard_app,
    create_dashboard_router,
)

__all__ = [
    "BatchTriggerRequest",
    "create_dashboard_app",
    "create_dashboard_router",
]
