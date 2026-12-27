from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path


def setup_logging(log_dir: str, level: str = "INFO") -> logging.Logger:
    # HTTP-клиенты логируют полные URL (включая webhook Slack и token Telegram).
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("marketotify")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.propagate = False
    if root.handlers:
        return root

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    file_handler = logging.handlers.RotatingFileHandler(
        directory / "marketotify.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    return root
