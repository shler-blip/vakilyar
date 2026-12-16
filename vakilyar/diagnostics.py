from pathlib import Path
import traceback


def navigation_in_progress(exc):
    text = str(exc).lower()
    return any(marker in text for marker in (
        "execution context was destroyed", "most likely because of a navigation",
        "cannot find context with specified id", "frame was detached", "frame has been detached",
    ))


def safe_error(exc, operation):
    # Never include exception text: Playwright errors often contain URLs,
    # request headers, page text or submitted input values.
    text = str(exc).lower()
    code = ("navigation_in_progress" if navigation_in_progress(exc) else
            "browser_closed" if "has been closed" in text else
            "timeout" if "timeout" in text or "timed out" in text else
            "script_error" if "evaluate" in text else "unexpected_error")
    frames = []
    for frame in traceback.extract_tb(exc.__traceback__):
        path = Path(frame.filename)
        if path.parent.name == "vakilyar":
            frames.append({"file": path.name, "function": frame.name, "line": frame.lineno})
    return {"code": code, "type": type(exc).__name__, "operation": operation, "frames": frames[-8:]}
