"""Shared SQLite location; default preserves existing Windows/local database."""
import os
from pathlib import Path


def db_path():
    configured=os.getenv("GROK_CORE_DB")
    if configured:
        path=Path(configured).expanduser()
        if not path.is_absolute():
            raise ValueError("GROK_CORE_DB must be an absolute path")
        return path
    return Path(__file__).with_name("core.sqlite")
