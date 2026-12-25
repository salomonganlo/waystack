"""The app's own log lines, shown from INFO up. The server (FastAPI CLI, uvicorn) sets up its
own loggers only, and leaves the root at WARNING without a handler: the INFO lines of `app`,
the cost of each paid call among them, would go nowhere. The root keeps its level, because
other libraries log URLs and content at INFO.
"""

import logging

_app_logger = logging.getLogger("app")
_handler = logging.StreamHandler()
_handler.setFormatter(logging.Formatter("%(levelname)s [%(name)s] %(message)s"))
# When whoever runs the app gave the root a handler, that one shows our lines.
_handler.addFilter(lambda _: not logging.getLogger().handlers)


def show_app_logs() -> None:
    """Safe to call again; a level already set on the `app` logger stays."""
    if _app_logger.level == logging.NOTSET:
        _app_logger.setLevel(logging.INFO)
    _app_logger.addHandler(_handler)  # the same handler is only added once
