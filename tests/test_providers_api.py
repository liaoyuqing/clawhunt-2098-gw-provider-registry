"""AC4：GET /api/gw/providers 响应 JSON 中不含 api_key 或密钥值。

覆盖的判定口径：
- 响应里不存在 api_key / secret / token 之名的键（递归遍历全部键名）；
- 响应里不存在以 http 开头的完整地址字符串（只允许主机名）；
- 每个厂商都带 filing_no；
- 配置了密钥环境变量的厂商与未配置的厂商结构一致（无差异字段）；
- 模型名含特殊字符时原样返回不报错；
- 未认证访问返回 401 且不含数据。
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from gw.api import build_provider_payload, create_app
from gw.models import GwModel, GwProvider, STATUS_ENABLED
from gw.providers import ModelSpec, ProviderSpec
from gw.settings import Settings
from gw.sync import sync_once

FORBIDDEN_KEY_TOKENS = ("api_key", "apikey", "secret", "token", "password", "authorization")


def _specs() -> list[ProviderSpec]:
    return [
        ProviderSpec(
            code="demo-vendor-a",
            display_name="示例厂商甲",
            base_url_env="DEMO_VENDOR_A_BASE_URL",
            api_key_env="DEMO_VENDOR_A_API_KEY",
            filing_no="DEMO-0001",
            models=(
                ModelSpec(name="demo-model-a1", display_name="示例模型甲一号"),
                ModelSpec(name="demo-model-a2", display_name="示例模型甲二号"),
            ),
        ),
        ProviderSpec(
            code="demo-vendor-b",
            display_name="示例厂商乙",
            base_url_env="DEMO_VENDOR_B_BASE_URL",
            api_key_env="DEMO_VENDOR_B_API_KEY",
            filing_no="DEMO-0002",
            models=(ModelSpec(name="demo-model-b1", display_name="示例模型乙一号"),),
        ),
    ]


def _walk(node, path="$"):
    """递归遍历 JSON，产出 (路径, 键名或字符串值)。"""
    if isinstance(node, dict):
        for key, value in node.items():
            yield (path, key)
            yield from _walk(value, path + "." + str(key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, path + "[" + str(index) + "]")
    elif isinstance(node, str):
        yield (path, node)


@pytest.fixture()
def seeded(clean_session, demo_env):
    """写入两家厂商与三个模型。"""
    sync_once(clean_session, _specs(), now=datetime.now(timezone.utc), env=demo_env)
    clean_session.commit()
    return clean_session


def _settings(token: str = "") -> Settings:
    return Settings(
        database_url="",
        allowed_hosts=(),
        org_id="demo-org",
        site_id="demo-site",
        api_token=token,
        config_path="config/gw_providers.yaml",
        validate_on_startup=False,
    )


def test_payload_has_no_secret_keys(seeded):
    """响应里递归搜不到 api_key / secret / token 之类的键名。"""
    payload = build_provider_payload(seeded)
    keys = [value.lower() for _path, value in _walk(payload) if value]
    for token in FORBIDDEN_KEY_TOKENS:
        assert not any(token in key for key in keys if isinstance(key, str)), "响应不应包含 %r 字样" % token


def test_payload_has_no_full_url(seeded):
    """响应里不存在以 http 开头的完整地址字符串。"""
    payload = build_provider_payload(seeded)
    for path, value in _walk(payload):
        if isinstance(value, str) and value.lower().startswith("http"):
            raise AssertionError("响应在 {0} 处出现完整地址: {1}".format(path, value))


def test_payload_contains_host_only(seeded):
    """base_url 只以主机名出现，不含路径与查询串。"""
    payload = build_provider_payload(seeded)
    hosts = [item.get("base_url_host") for item in payload]
    assert all(hosts), "每个厂商都应有 base_url_host"
    assert "gw-internal.example" in hosts
    for host in hosts:
        assert "/" not in host
        assert "?" not in host
        assert ":" not in host


def test_every_provider_has_filing_no(seeded):
    """每个厂商都带备案编号。"""
    payload = build_provider_payload(seeded)
    assert payload
    for item in payload:
        assert item.get("filing_no"), "厂商 {0} 缺少 filing_no".format(item.get("code"))
        assert item["filing_no"].startswith("DEMO-")


def test_payload_whitelist_fields_only(seeded):
    """响应对象只含白名单字段。"""
    payload = build_provider_payload(seeded)
    for item in payload:
        assert set(item) == {"code", "display_name", "status", "filing_no", "base_url_host", "models"}
        for model in item["models"]:
            assert set(model) == {"model_name", "display_name", "status", "filing_no"}


def test_endpoint_returns_200_without_token(seeded, engine):
    """未配置访问令牌时接口可直接读取。"""
    app = create_app(settings=_settings(), engine=engine)
    client = TestClient(app)
    response = client.get("/api/gw/providers")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == len(body["providers"]) == 2


def test_endpoint_returns_401_with_token_configured(seeded, engine):
    """配置了令牌时，未认证访问返回 401 且不含数据。"""
    app = create_app(settings=_settings(token="demo-internal-token"), engine=engine)
    client = TestClient(app)
    response = client.get("/api/gw/providers")
    assert response.status_code == 401
    body = response.json()
    assert "providers" not in body
    assert "total" not in body


def test_endpoint_accepts_correct_bearer(seeded, engine):
    """带正确令牌时接口返回 200。"""
    app = create_app(settings=_settings(token="demo-internal-token"), engine=engine)
    client = TestClient(app)
    response = client.get(
        "/api/gw/providers",
        headers={"Authorization": "Bearer demo-internal-token"},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 2


def test_response_structure_identical_with_and_without_key(seeded):
    """有无密钥环境变量的厂商，响应结构完全一致。"""
    payload = build_provider_payload(seeded)
    shapes = {item["code"]: tuple(sorted(item.keys())) for item in payload}
    assert shapes["demo-vendor-a"] == shapes["demo-vendor-b"]


def test_special_character_model_name_round_trips(seeded):
    """模型名含特殊字符时原样返回不报错。"""
    tricky = "demo-model-中文-α/β+v1.2"
    seeded.add(
        GwModel(
            org_id="demo-org",
            site_id="demo-site",
            provider_code="demo-vendor-a",
            model_name=tricky,
            display_name="特殊字符模型",
            status=STATUS_ENABLED,
            filing_no="DEMO-0001",
            created_at=datetime.now(timezone.utc),
            created_by="test",
            updated_at=datetime.now(timezone.utc),
        )
    )
    seeded.commit()
    payload = build_provider_payload(seeded)
    names = [m["model_name"] for item in payload for m in item["models"]]
    assert tricky in names


def test_disabled_provider_still_listed_with_status(seeded):
    """被停用的厂商仍在列表里，status 如实反映。"""
    row = seeded.query(GwProvider).filter_by(code="demo-vendor-b").one()
    row.status = "disabled"
    seeded.commit()
    payload = build_provider_payload(seeded)
    by_code = {item["code"]: item for item in payload}
    assert by_code["demo-vendor-b"]["status"] == "disabled"
    assert by_code["demo-vendor-a"]["status"] == "enabled"


# ---------------------------------------------------------------------------
# 入参校验与令牌头格式（安全评审新增）
# ---------------------------------------------------------------------------


def test_unknown_query_param_is_rejected_with_400(seeded, engine):
    """除 status 外的任何查询参数都返回 400，且响应体不含数据。"""
    app = create_app(settings=_settings(), engine=engine)
    client = TestClient(app)
    response = client.get("/api/gw/providers?unexpected=1")
    assert response.status_code == 400
    body = response.json()
    assert "查询参数" in body.get("detail", "")
    assert "providers" not in body


def test_request_body_is_rejected_with_400(seeded, engine):
    """带非空请求体返回 400，且响应体不含数据。"""
    app = create_app(settings=_settings(), engine=engine)
    client = TestClient(app)
    response = client.request(
        "GET",
        "/api/gw/providers",
        content=b'{"unexpected": true}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body.get("detail") == "本接口不接受请求体"
    assert "providers" not in body


def test_status_enabled_filter_returns_only_enabled(seeded, engine):
    """status=enabled 时只返回启用中的厂商，停用厂商被过滤掉。"""
    row = seeded.query(GwProvider).filter_by(code="demo-vendor-b").one()
    row.status = "disabled"
    seeded.commit()
    app = create_app(settings=_settings(), engine=engine)
    client = TestClient(app)
    response = client.get("/api/gw/providers?status=enabled")
    assert response.status_code == 200
    body = response.json()
    codes = [item["code"] for item in body["providers"]]
    assert codes == ["demo-vendor-a"]
    assert all(item["status"] == "enabled" for item in body["providers"])


def test_status_disabled_filter_returns_only_disabled(seeded, engine):
    """status=disabled 时只返回停用的厂商。"""
    row = seeded.query(GwProvider).filter_by(code="demo-vendor-b").one()
    row.status = "disabled"
    seeded.commit()
    app = create_app(settings=_settings(), engine=engine)
    client = TestClient(app)
    response = client.get("/api/gw/providers?status=disabled")
    assert response.status_code == 200
    codes = [item["code"] for item in response.json()["providers"]]
    assert codes == ["demo-vendor-b"]


def test_default_lists_all_providers_including_disabled(seeded, engine):
    """不带 status 时默认返回全部厂商（含已停用），每条都带 status。"""
    row = seeded.query(GwProvider).filter_by(code="demo-vendor-b").one()
    row.status = "disabled"
    seeded.commit()
    app = create_app(settings=_settings(), engine=engine)
    client = TestClient(app)
    response = client.get("/api/gw/providers")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    statuses = {item["code"]: item["status"] for item in body["providers"]}
    assert statuses == {"demo-vendor-a": "enabled", "demo-vendor-b": "disabled"}


def test_bogus_status_value_is_rejected_with_400(seeded, engine):
    """status 取值不是 enabled/disabled 时返回 400。"""
    app = create_app(settings=_settings(), engine=engine)
    client = TestClient(app)
    response = client.get("/api/gw/providers?status=bogus")
    assert response.status_code == 400
    body = response.json()
    assert "status" in body.get("detail", "")
    assert "providers" not in body


def test_lowercase_bearer_prefix_is_rejected_with_401(seeded, engine):
    """Bearer 前缀大小写敏感：小写 bearer 视为未认证。"""
    app = create_app(settings=_settings(token="demo-internal-token"), engine=engine)
    client = TestClient(app)
    response = client.get(
        "/api/gw/providers",
        headers={"Authorization": "bearer demo-internal-token"},
    )
    assert response.status_code == 401
    body = response.json()
    assert "providers" not in body


def test_overlong_authorization_header_is_rejected_with_401(seeded, engine):
    """超长访问令牌请求头（>512）直接拒绝，不进入比较逻辑。"""
    app = create_app(settings=_settings(token="demo-internal-token"), engine=engine)
    client = TestClient(app)
    too_long = "Bearer " + ("a" * 600)
    response = client.get(
        "/api/gw/providers",
        headers={"Authorization": too_long},
    )
    assert response.status_code == 401
    body = response.json()
    assert "providers" not in body


def test_wrong_token_is_rejected_with_401(seeded, engine):
    """令牌不匹配返回 401（常量时间比较，结果仍是不通过）。"""
    app = create_app(settings=_settings(token="demo-internal-token"), engine=engine)
    client = TestClient(app)
    response = client.get(
        "/api/gw/providers",
        headers={"Authorization": "Bearer wrong-token-value"},
    )
    assert response.status_code == 401
    assert "providers" not in response.json()
