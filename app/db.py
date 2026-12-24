"""数据库引擎与会话。开发用 SQLite，上线把 DATABASE_URL 换成 PostgreSQL 即可。"""
from collections.abc import Iterator

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings

_is_sqlite = settings.database_url.startswith("sqlite")

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False} if _is_sqlite else {},
)

if _is_sqlite:
    # SQLite 默认不检查外键，这里打开
    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


def init_db() -> None:
    """建表（已存在的表不会被改动）。"""
    from app import models  # noqa: F401  注册所有数据表

    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    _migrate_alias_user(engine)
    SQLModel.metadata.create_all(engine)
    _add_missing_columns(engine)


# 后来加的可空列：已有的表直接 ALTER TABLE ADD COLUMN（不重建、不动数据）
_NEW_COLUMNS = {"test_items": [("base_item_id", "INTEGER REFERENCES test_items (id)"),
                               ("ref_text", "VARCHAR(128)")],
                "family_members": [("height_cm", "FLOAT"), ("weight_kg", "FLOAT")],
                "assistant_messages": [("action", "JSON")]}


def _add_missing_columns(eng) -> None:
    from sqlalchemy import inspect, text

    insp = inspect(eng)
    for table, cols in _NEW_COLUMNS.items():
        have = {c["name"] for c in insp.get_columns(table)}
        with eng.begin() as conn:
            for name, ddl in cols:
                if name not in have:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _migrate_alias_user(eng) -> None:
    """旧的 item_aliases 表没有 user_id 列：改名 → 建新表 → 原样拷回（用户别名的账户取自建项目的创建者，
    找不到就删掉，不让它变成大家共用的）→ 删旧表。只重建这一张表，其他数据不动。
    SQLite 的建表/改名不在事务里，中途出错时下次启动会从剩下的 item_aliases_old 接着做。"""
    from sqlalchemy import inspect, text

    from app.models import ItemAlias

    insp = inspect(eng)
    tables = set(insp.get_table_names())
    if "item_aliases" in tables and "user_id" not in {c["name"] for c in insp.get_columns("item_aliases")}:
        with eng.begin() as conn:
            conn.execute(text("ALTER TABLE item_aliases RENAME TO item_aliases_old"))
        tables = (tables - {"item_aliases"}) | {"item_aliases_old"}
    if "item_aliases_old" not in tables:
        return
    with eng.begin() as conn:
        # 索引跟着旧表改了名，但名字没变，会和新表的冲突
        for (name,) in conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'index' "
                                         "AND tbl_name = 'item_aliases_old' AND sql IS NOT NULL")).all():
            conn.execute(text(f'DROP INDEX IF EXISTS "{name}"'))
        ItemAlias.__table__.create(conn, checkfirst=True)
        for ix in ItemAlias.__table__.indexes:
            ix.create(conn, checkfirst=True)
        conn.execute(text(
            "INSERT INTO item_aliases (id, item_id, alias, alias_norm, context, hospital_name, source, created_at, user_id) "
            "SELECT a.id, a.item_id, a.alias, a.alias_norm, a.context, a.hospital_name, a.source, a.created_at, "
            "CASE WHEN a.source = 'user' THEN t.created_by_user_id END "
            "FROM item_aliases_old a LEFT JOIN test_items t ON t.id = a.item_id "
            "WHERE (a.source != 'user' OR t.created_by_user_id IS NOT NULL) "
            "AND a.id NOT IN (SELECT id FROM item_aliases)"))
        conn.execute(text("DROP TABLE item_aliases_old"))


def get_session() -> Iterator[Session]:
    """FastAPI 依赖：每个请求一个会话。"""
    with Session(engine) as session:
        yield session
