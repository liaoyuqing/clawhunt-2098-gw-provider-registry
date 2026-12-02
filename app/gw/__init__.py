"""模型网关的厂商注册与白名单校验包。

模块划分：
- hosts     : 境内主机白名单解析与匹配
- providers : 配置文件读取与启动期逐项校验
- sync      : 幂等同步 CLI 的实现
- api       : 只读接口 GET /api/gw/providers 与字段裁剪
- models    : gw_providers / gw_models 表定义
"""

__all__ = ["api", "db", "hosts", "models", "providers", "settings", "sync"]
