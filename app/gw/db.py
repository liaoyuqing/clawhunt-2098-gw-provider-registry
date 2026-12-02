"""数据库引擎与会话工厂。

连接串只从环境变量 GW_DATABASE_URL 读取；可选的 GW_DB_SCHEMA 指定 schema，
让测试数据与其它工单的数据隔离开。
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from gw.models import Base


def build_engine(database_url: str | None = None, schema: str | None = None) -> Engine:
    """按连接串建引擎；schema 非空时把 search_path 指过去。"""
    url = (database_url or os.environ.get("GW_DATABASE_URL") or "").strip()
    if not url:
        raise RuntimeError("未设置环境变量 GW_DATABASE_URL，拒绝使用默认连接串")
    kwargs: dict = {"future": True, "pool_pre_ping": True}
    if schema:
        if url.startswith("postgresql"):
            kwargs["connect_args"] = {"options": "-csearch_path=" + schema}
        else:
            kwargs["connect_args"] = {"init_command": "ATTACH DATABASE ':memory:' AS " + schema}
    return create_engine(url, **kwargs)


def create_schema(engine: Engine, schema: str) -> None:
    """在库中创建 schema（幂等）。"""
    with engine.connect() as conn:
        conn.execute(text("CREATE SCHEMA IF NOT EXISTS " + schema))
        conn.commit()


def drop_schema(engine: Engine, schema: str) -> None:
    """删除测试用 schema（幂等）。"""
    with engine.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS " + schema + " CASCADE"))
        conn.commit()


def create_all(engine: Engine) -> None:
    """按 ORM 定义建表（测试用；生产走 Alembic 迁移）。"""
    Base.metadata.create_all(engine)


def drop_all(engine: Engine) -> None:
    Base.metadata.drop_all(engine)


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """事务性会话上下文。异常时回滚。"""
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
