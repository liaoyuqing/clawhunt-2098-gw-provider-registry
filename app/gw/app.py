"""FastAPI 应用装配：启动校验 + 只读接口。

启动流程：
1. 读运行参数（数据库连接串、白名单、令牌全部来自环境变量）；
2. 读厂商配置并逐项校验，任一厂商不合格就打印全部问题并以非零退出码结束；
3. 校验通过才挂载接口并启动。
"""
from __future__ import annotations

import os
import sys

from fastapi import FastAPI

from gw.api import register_routes
from gw.providers import ConfigError, StartupValidationError, format_issues, load_config, validate_providers
from gw.settings import Settings, get_settings


def create_app(settings: Settings | None = None, engine=None) -> FastAPI:
    """装配应用。启动校验失败时抛 StartupValidationError。"""
    settings = settings or get_settings()

    if settings.validate_on_startup:
        try:
            specs = load_config(settings.config_path)
        except ConfigError as exc:
            raise StartupValidationError([]) from exc
        issues = validate_providers(specs, settings.allowed_hosts)
        if issues:
            raise StartupValidationError(issues)

    app = FastAPI(
        title="会员空间平台 · 模型网关厂商注册服务",
        version="1.0.0",
        description="已备案国产模型白名单与厂商注册校验",
    )
    register_routes(app, settings, engine=engine)
    return app


def main() -> int:
    """启动入口；校验不通过时打印全部问题并返回非零退出码。"""
    settings = get_settings()
    try:
        create_app(settings)
    except StartupValidationError as exc:
        if exc.issues:
            sys.stderr.write(format_issues(exc.issues) + "\n")
        else:
            # 配置文件本身不可用：只打固定文案，绝不回显异常原文（原文可能含地址/密钥片段）。
            sys.stderr.write("厂商配置文件不可用，请检查结构与字段名。\n")
        sys.stderr.write("服务启动被拒绝：厂商注册校验未通过。\n")
        return 2
    import uvicorn

    run_kwargs = {"port": int(os.environ.get("GW_HTTP_PORT", "8000"))}
    if os.environ.get("GW_HTTP_HOST"):
        run_kwargs["host"] = os.environ["GW_HTTP_HOST"]
    uvicorn.run(create_app(settings), **run_kwargs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
