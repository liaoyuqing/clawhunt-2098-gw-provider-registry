"""pytest 夹具。

数据库后端由环境变量 GW_DATABASE_URL 决定：
- 指向 PostgreSQL 16 时，用 GW_TEST_SCHEMA 指定的独立 schema 隔离测试数据；
- 未设置时退回到临时 SQLite 文件，便于没有数据库的环境也能跑一遍。

两种后端跑的是同一套用例，验收标准 3 的「记录数不变」在两种后端都被验证。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from gw.db import build_engine, create_all, create_schema, drop_all, drop_schema, session_scope
from gw.models import Base

TEST_SCHEMA = (os.environ.get("GW_TEST_SCHEMA") or "gw_test_2098").strip()


def _database_url() -> str:
    url = (os.environ.get("GW_DATABASE_URL") or "").strip()
    if url:
        return url
    fallback = Path(os.environ.get("GW_TEST_SQLITE_PATH") or (Path(__file__).resolve().parent / ".pytest-gw.db"))
    return "sqlite+pysqlite:///{0}".format(fallback)


@pytest.fixture(scope="session")
def database_url() -> str:
    """本轮测试使用的数据库连接串（来自环境变量）。"""
    return _database_url()


@pytest.fixture(scope="session")
def backend_name(database_url: str) -> str:
    return "postgresql" if database_url.startswith("postgresql") else "sqlite"


@pytest.fixture(scope="session")
def engine(database_url: str, backend_name: str):
    """建表并保证测试结束后清理。"""
    if backend_name == "postgresql":
        eng = build_engine(database_url, schema=TEST_SCHEMA)
        create_schema(eng, TEST_SCHEMA)
        create_all(eng)
        try:
            yield eng
        finally:
            drop_all(eng)
            drop_schema(eng, TEST_SCHEMA)
            eng.dispose()
    else:
        eng = build_engine(database_url)
        drop_all(eng)
        create_all(eng)
        try:
            yield eng
        finally:
            drop_all(eng)
            eng.dispose()


@pytest.fixture()
def session(engine):
    """每个用例一个干净的事务性会话。"""
    with session_scope(engine) as s:
        yield s


@pytest.fixture()
def clean_session(engine):
    """每个用例前清空两表；用例内写入的数据在用例结束时清掉。

    会话本身按需 commit —— 需要让另一个会话（或 HTTP 接口）看见数据时，
    用例显式调用 commit，而不是依赖夹具的隐式行为。
    """
    from sqlalchemy import delete

    from gw.models import GwModel, GwProvider

    with session_scope(engine) as s:
        s.execute(delete(GwModel))
        s.execute(delete(GwProvider))
    with session_scope(engine) as s:
        yield s
    with session_scope(engine) as s:
        s.execute(delete(GwModel))
        s.execute(delete(GwProvider))


@pytest.fixture()
def demo_env() -> dict:
    """虚构的厂商环境变量取值。"""
    return {
        "DEMO_VENDOR_A_BASE_URL": "https://gw-internal.example/v1/chat",
        "DEMO_VENDOR_A_API_KEY": "demo-key-alpha-not-a-real-secret",
        "DEMO_VENDOR_B_BASE_URL": "https://gw-internal.example:8443/v2",
        "DEMO_VENDOR_B_API_KEY": "demo-key-beta-not-a-real-secret",
        "DEMO_VENDOR_C_BASE_URL": "https://gw-internal.example/v3",
        "DEMO_VENDOR_C_API_KEY": "demo-key-gamma-not-a-real-secret",
        "DEMO_OFFSHORE_BASE_URL": "https://offshore-node.example.net/v1",
        "DEMO_EVIL_BASE_URL": "https://evil-allowed.example.com/v1",
    }


@pytest.fixture()
def allowed_hosts():
    from gw.hosts import parse_allowed_hosts

    return parse_allowed_hosts("gw-internal.example,.gw-internal.example")
