"""Unbuffered, timestamped logging utility ([HH:MM:SS] format)."""

from datetime import datetime
import sys
import threading

_LOCK = threading.Lock()


def log(level: str, component: str, message: str) -> None:
    """Emit a timestamped, unbuffered log line to stdout."""
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] [{level.upper():<5}] [{component}] {message}"
    with _LOCK:
        print(line, file=sys.stdout, flush=True)


def info(component: str, message: str) -> None:
    log("INFO", component, message)


def warn(component: str, message: str) -> None:
    log("WARN", component, message)


def error(component: str, message: str) -> None:
    log("ERROR", component, message)
