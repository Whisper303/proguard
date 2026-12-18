"""PreToolUse Read hook: block duplicate/large/repeated screenshot reads."""

from __future__ import annotations

import hashlib
from pathlib import Path

import common

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    inp = common.read_input()
    if str(inp.get("tool_name") or "") != "Read":
        return 0
    tool_input = inp.get("tool_input") or {}
    raw_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not raw_path:
        return 0
    path = Path(str(raw_path)).expanduser()
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        return 0
    try:
        stat = path.stat()
    except OSError:
        return 0

    cfg = common.config.load_config()
    max_mb = float(cfg.get("hooks", {}).get("max_image_mb", 8))
    if stat.st_size > max_mb * 1024 * 1024:
        common.deny(
            f"ProGuard: 图片 {path.name} 有 {stat.st_size / 1024 / 1024:.1f}MB，"
            f"超过 {max_mb:.0f}MB。先裁剪到关心的区域，或压缩后再读。"
        )

    advisor = common.is_advisor(inp)
    limit = int(
        cfg.get("hooks", {}).get(
            "max_advisor_image_reads" if advisor else "max_image_reads_per_session", 2 if advisor else 30
        )
    )
    sid = common.session_id(inp)
    agent = common.agent_key(inp)
    try:
        digest = _hash_file(path)
        conn = common.open_db()
        try:
            row = conn.execute(
                "SELECT 1 FROM image_reads WHERE session_id=? AND agent_key=? AND sha256=?",
                (sid, agent, digest),
            ).fetchone()
            if row:
                common.deny(
                    "ProGuard: 这张截图本会话已经读过且内容没变。复用之前的分析，"
                    "或者用新的文件名裁剪/截取关心的区域；不要重复读整图。"
                )
            count = common.increase_counter(conn, sid, agent, "image_read")
            if count > limit:
                common.deny(
                    f"ProGuard: 本会话已读 {count - 1} 张图（上限 {limit}）。"
                    "优先用 --dump-dom / JS 断言验证；需要看图时只截关心的区域。"
                )
            conn.execute(
                "INSERT OR REPLACE INTO image_reads"
                "(session_id, agent_key, sha256, path, size, mtime, first_seen) VALUES(?,?,?,?,?,?,?)",
                (sid, agent, digest, str(path), stat.st_size, stat.st_mtime, common.config.iso_now()),
            )
            conn.commit()
        finally:
            conn.close()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        common.log(f"read_guard: fail-open: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
