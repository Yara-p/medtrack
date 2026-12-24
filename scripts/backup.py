"""备份数据库和上传的检查单图片（第 11 步）。

    cd path\\to\\medtrack
    .venv\\Scripts\\python.exe -m scripts.backup              # 备份到 backups\\YYYY-MM-DD\\
    .venv\\Scripts\\python.exe -m scripts.backup --keep 30    # 只保留最近 30 份（默认 14）
    .venv\\Scripts\\python.exe -m scripts.backup --dest D:\\医迹备份

服务器运行中也可以备份：数据库用 SQLite 的 backup 接口复制（不会复制到写了一半的状态）。
恢复：停掉服务器，把备份里的 health.db 放回 data\\，uploads 文件夹放回项目根目录。
"""
import argparse
import re
import shutil
import sqlite3
from datetime import date
from pathlib import Path
from typing import Optional

DAY_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}(-\d+)?$")


def sqlite_path(database_url: str, base: Path) -> Path:
    """sqlite:///./data/health.db 或 sqlite:///C:/... → 文件路径（相对路径按项目根目录算）。"""
    if not database_url.startswith("sqlite:///"):
        raise ValueError("只支持 SQLite 数据库")
    p = Path(database_url[len("sqlite:///"):])
    return p if p.is_absolute() else base / p


def _target(dest: Path, today: date) -> Path:
    """当天第一份 = YYYY-MM-DD，同一天再备份 = YYYY-MM-DD-2、-3…（不覆盖）。"""
    name = today.isoformat()
    t, n = dest / name, 1
    while t.exists():
        n += 1
        t = dest / f"{name}-{n}"
    return t


def backup(db: Path, uploads: Path, dest: Path, today: Optional[date] = None, keep: int = 14) -> Path:
    if not db.exists():
        raise FileNotFoundError(f"找不到数据库：{db}")
    target = _target(dest, today or date.today())
    target.mkdir(parents=True)
    src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = sqlite3.connect(target / db.name)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    if uploads.exists():
        shutil.copytree(uploads, target / uploads.name)
    prune(dest, keep)
    return target


def prune(dest: Path, keep: int) -> list[Path]:
    """只删本脚本建的日期文件夹，按名字（日期）排序，保留最新的 keep 份。"""
    if keep < 1:
        return []
    dirs = sorted((d for d in dest.iterdir() if d.is_dir() and DAY_DIR.match(d.name)), key=_sort_key)
    old = dirs[:-keep]
    for d in old:
        shutil.rmtree(d)
    return old


def _sort_key(d: Path):
    return d.name[:10], int(d.name[11:] or 1)


def main() -> None:
    from app.config import BASE_DIR, settings
    ap = argparse.ArgumentParser(description="备份医迹的数据库和上传文件")
    ap.add_argument("--dest", type=Path, default=BASE_DIR / "backups")
    ap.add_argument("--keep", type=int, default=14, help="保留最近几份（默认 14）")
    a = ap.parse_args()
    uploads = Path(settings.upload_dir)
    if not uploads.is_absolute():
        uploads = BASE_DIR / uploads
    t = backup(sqlite_path(settings.database_url, BASE_DIR), uploads, a.dest, keep=a.keep)
    print(f"备份完成：{t}")


if __name__ == "__main__":
    main()
