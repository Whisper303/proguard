"""SessionEnd hook: prune old temp screenshots, never touch project files."""

from __future__ import annotations

import shutil
import time

import common


def main() -> int:
    shots = common.temp_shots()
    if not shots.exists():
        return 0
    now = time.time()
    try:
        for path in shots.glob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                continue
            try:
                if now - path.stat().st_mtime > 24 * 3600:
                    path.unlink(missing_ok=True)
            except OSError:
                continue
        archive = shots / "archive"
        if archive.exists():
            for child in archive.glob("*"):
                try:
                    if now - child.stat().st_mtime > 7 * 86400:
                        if child.is_dir():
                            shutil.rmtree(child, ignore_errors=True)
                        else:
                            child.unlink(missing_ok=True)
                except OSError:
                    continue
    except OSError as exc:
        common.log(f"session_end: cleanup failed: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
