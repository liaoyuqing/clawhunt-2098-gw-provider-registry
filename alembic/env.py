"""Alembic 迁移环境。

连接串只从环境变量 GW_DATABASE_URL 读取，仓库里不写死任何地址或口令；
可选的 GW_DB_SCHEMA 指向独立 schema，便于把本单的测试数据与其它工单隔开。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool, text

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from gw.models import Base  # noqa: E402

config = context.config
if config.config_file_name is not None:
    try:
        from logging.config import fileConfig

        fileConfig(config.config_file_name)
    except Exception:
        pass

url = (os.environ.get("GW_DATABASE_URL") or "").strip()
if not url:
    raise RuntimeError("未设置环境变量 GW_DATABASE_URL，拒绝使用默认连接串执行迁移")
config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

schema = (os.environ.get("GW_DB_SCHEMA") or "").strip()
if schema and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
    raise RuntimeError("GW_DB_SCHEMA 只允许字母、数字与下划线")
if schema:
    config.set_main_option("version_table_schema", schema)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema=schema or None,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        if schema:
            # 建 schema 并把连接会话的 search_path 指过去，
            # 这样迁移里未加 schema 前缀的建表语句也落在该 schema 内。
            connection.execute(text("CREATE SCHEMA IF NOT EXISTS " + schema))
            connection.execute(text('SET search_path TO "' + schema + '", public'))
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=bool(schema),
            version_table_schema=schema or None,
        )
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
