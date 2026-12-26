"""The app's own log lines, shown from INFO up. The server (FastAPI CLI, uvicorn) sets up its
own loggers only, and leaves the root at WARNING without a handler: the INFO lines of `app`,
the cost of each paid call among them, would go nowhere. The root keeps its level, because
other libraries log URLs and content at INFO.

The server's lines about a request lose the query of every address: the one of `/auth/callback`
holds a sign-in code, and others may hold what someone typed.
"""

import logging

_app_logger = logging.getLogger("app")
_handler = logging.StreamHandler()
_handler.setFormatter(logging.Formatter("%(levelname)s [%(name)s] %(message)s"))
# When whoever runs the app gave the root a handler, that one shows our lines.
_handler.addFilter(lambda _: not logging.getLogger().handlers)
# Requests, and WebSocket requests.
_server_loggers = (logging.getLogger("uvicorn.access"), logging.getLogger("uvicorn.error"))


def _without_query(record: logging.LogRecord) -> bool:
    """Take the query out of a line of uvicorn's, which has the address among its arguments. Every
    path, because one path has many spellings (`/auth/%63allback`)."""
    if isinstance(record.args, tuple):
        record.args = tuple(
            argument.partition("?")[0] if isinstance(argument, str) else argument
            for argument in record.args
        )
    return True


def set_up_logs() -> None:
    """Show the app's lines, and keep queries out of the server's. Safe to call again; a level
    already set on the `app` logger stays."""
    for logger in _server_loggers:
        logger.addFilter(_without_query)  # the same filter is only added once
    if _app_logger.level == logging.NOTSET:
        _app_logger.setLevel(logging.INFO)
    _app_logger.addHandler(_handler)  # the same handler is only added once
