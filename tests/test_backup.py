"""第 11 步：备份脚本（只用临时目录，不碰 data/health.db）。"""
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from scripts.backup import backup, prune, sqlite_path


def _db(p: Path) -> Path:
    c = sqlite3.connect(p)
    c.execute("create table t (x)")
    c.execute("insert into t values (42)")
    c.commit()
    c.close()
    return p


def test_sqlite_path(tmp_path):
    assert sqlite_path("sqlite:///./data/health.db", tmp_path) == tmp_path / "data" / "health.db"
    assert sqlite_path("sqlite:///C:/x/h.db", tmp_path) == Path("C:/x/h.db")
    with pytest.raises(ValueError):
        sqlite_path("postgresql://x", tmp_path)


def test_backup_copies_db_and_uploads(tmp_path):
    db = _db(tmp_path / "health.db")
    up = tmp_path / "uploads"
    (up / "1" / "2").mkdir(parents=True)
    (up / "1" / "2" / "img1.jpg").write_bytes(b"jpg")
    dest = tmp_path / "backups"
    t1 = backup(db, up, dest, today=date(2026, 11, 19))
    assert t1.name == "2026-11-19"
    c = sqlite3.connect(t1 / "health.db")
    assert c.execute("select x from t").fetchone() == (42,)
    c.close()
    assert (t1 / "uploads" / "1" / "2" / "img1.jpg").read_bytes() == b"jpg"
    t2 = backup(db, up, dest, today=date(2026, 11, 19))
    assert t2.name == "2026-11-19-2"  # 同一天不覆盖


def test_prune_keeps_newest_and_ignores_other_folders(tmp_path):
    for n in ("2026-11-01", "2026-11-02", "2026-11-02-2", "2026-11-03", "我的文件夹"):
        (tmp_path / n).mkdir()
    removed = prune(tmp_path, keep=2)
    assert sorted(d.name for d in removed) == ["2026-11-01", "2026-11-02"]
    assert sorted(d.name for d in tmp_path.iterdir()) == ["2026-11-02-2", "2026-11-03", "我的文件夹"]


def test_missing_db(tmp_path):
    with pytest.raises(FileNotFoundError):
        backup(tmp_path / "none.db", tmp_path / "uploads", tmp_path / "b")
