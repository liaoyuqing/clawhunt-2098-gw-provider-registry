# 已备案国产模型白名单与厂商注册校验

会员空间平台「模型网关与 AI 复核队列」模块的厂商注册组件。本仓库对应工单 S5-GW-002，
范围是：厂商配置模板、启动期逐项校验、幂等同步 CLI、只读接口与响应字段裁剪。

不包含：模型推理调用、计费与配额、厂商侧账号与备案申请。

## 一、它解决什么问题

企业级模型网关在接入国产大模型时有三类高频事故：

1. 接入了没有生成式 AI 服务备案编号的模型，上线后过不了合规审查；
2. 厂商把接口地址悄悄换到境外节点，配置文件里看不出主机名变了，数据出境无人知晓；
3. 密钥散落在代码与配置里，运维交接时被复制走。

因此这道关放在**服务启动时**：三项校验任一不满足，该厂商一律拒绝启用并以非零退出码结束，
不允许带着半个配置跑起来。另外提供幂等同步命令，把静态配置落成数据库记录；
以及一个只读接口，给运维与审计看当前启用了哪些厂商、哪些模型、备案号是多少。

## 二、目录结构

```text
app/gw/
  hosts.py      主机白名单的解析与匹配（精确域名 + 点号前缀子域）
  providers.py  配置读取、启动期逐项校验、CLI 入口
  sync.py       幂等 upsert 到 gw_providers / gw_models
  api.py        GET /api/gw/providers 与白名单字段裁剪
  app.py        FastAPI 装配与启动校验
  models.py     gw_providers / gw_models 的 ORM 定义
  settings.py   环境变量驱动的运行参数
  db.py         引擎、schema 隔离与会话工厂
config/
  gw_providers.example.yaml   配置模板（直接复制可用）
  gw_providers.yaml           运行期配置（同为虚构示意值）
  gw_providers.invalid.yaml   反例：缺 filing_no
  gw_providers.empty-filing.yaml  反例：filing_no 为空串 / 纯空白
  gw_allowed_hosts.example.txt    白名单取值示例
alembic/          数据库迁移（0001_gw_registry）
tests/            四组 AC 用例 + 配置守卫用例 + 夹具
docs/checks/      真实测试输出与机读状态表
```

## 三、环境变量

配置与密钥只从环境变量读取，仓库里不出现任何地址、口令或密钥。

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `GW_DATABASE_URL` | 是（同步与接口） | 数据库连接串；生产用 PostgreSQL 16 |
| `GW_ALLOWED_HOSTS` | 是 | 境内主机白名单，逗号/分号/空白分隔 |
| `GW_PROVIDERS_CONFIG` | 否 | 厂商配置文件路径，默认 `config/gw_providers.yaml` |
| `GW_API_TOKEN` | 否 | 配置后接口要求 `Authorization: Bearer <令牌>`，不配置则不限 |
| `GW_ORG_ID` / `GW_SITE_ID` | 否 | 写入记录的 org_id / site_id，默认 `demo-org` / `demo-site` |
| `GW_VALIDATE_ON_STARTUP` | 否 | 默认 `1`；置 `0` 可跳过启动校验（仅本地调试） |
| `GW_DB_SCHEMA` | 否 | 迁移使用的独立 schema，便于测试数据隔离 |
| `GW_HTTP_PORT` | 否 | 服务端口，默认 `8000` |

每个厂商自身还有两个环境变量，名字写在配置文件的 `base_url_env` 与 `api_key_env` 里：
前者是该厂商的接口地址，后者是密钥。**配置文件里只有变量名，没有取值。**

## 四、安装与运行

```bash
python -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

跑迁移（连接串从环境变量读，不写进配置文件）：

```bash
export GW_DATABASE_URL='postgresql+psycopg://<用户>:<口令>@<主机>:<端口>/<库名>'
python -m alembic upgrade head
```

跑测试：

```bash
export PYTHONPATH=app
python -m pytest -v
```

不设 `GW_DATABASE_URL` 时用例自动退回到临时 SQLite 文件，便于没有数据库的环境先跑一遍；
设成 PostgreSQL 16 时同一套用例在真实库上跑，`GW_TEST_SCHEMA` 指定的 schema 会被建好并在结束后删除。

同步厂商配置：

```bash
export GW_DATABASE_URL='postgresql+psycopg://<用户>:<口令>@<主机>:<端口>/<库名>'
export GW_ALLOWED_HOSTS='gw-internal.example,.gw-internal.example'
export DEMO_VENDOR_A_BASE_URL='https://gw-internal.example/v1'
export DEMO_VENDOR_A_API_KEY='<该厂商密钥>'
export DEMO_VENDOR_B_BASE_URL='https://gw-internal.example/v2'
export DEMO_VENDOR_B_API_KEY='<该厂商密钥>'
python -m gw.providers sync --dry-run   # 只校验，不写库
python -m gw.providers sync             # 校验通过后幂等写入
```

启动服务：

```bash
python -m gw
```

启动时先做厂商校验；任一厂商不合格就打印全部问题并以非零退出码结束，进程不会进入监听状态。

## 五、三条判定口径

### 1. 备案编号

`filing_no` 必填。整键缺失、空字符串、纯空白都判不合格。错误信息里带厂商 `code` 与缺项名，
方便直接定位到 yaml 的哪一行。**启动校验一次性收集全部不合格厂商再统一报错**，
不因第一个错误就中断——避免运维改一处重启一次。

### 2. 境内主机

从 `base_url` 环境变量的取值里取主机名，必须命中 `GW_ALLOWED_HOSTS` 中某一项。
白名单有两种写法，语义不同：

- `example.com` 精确域名：只放行主机名恰好等于它的厂商；
- `.example.com` 点号前缀：放行本域及其全部子域。

**绝不做后缀模糊匹配。** 只写 `allowed.example.com` 时，`evil-allowed.example.com`
既不同于它、也不是它的子域（分隔符是短横线不是点），因此不会被放行。
主机名比较前统一转小写、去掉末尾点；端口、协议、路径与查询串不参与比较。

#### 点号前缀为什么是安全的，以及什么时候不该用它

点号前缀是**显式 opt-in**，不是通配：写 `.example.com` 表示「`example.com` 本身及其以点分隔的子域」，
写 `example.com` 只表示「主机名完全等于 `example.com`」。因为子域判断用的是
`target.endswith("." + entry.value)`（带前导点），所以 `evil-example.com`、
`example.com.evil.net` 这类近似串都不会被误放行——它们不以 `.example.com` 结尾。

但有两点必须清楚，否则会自己把口子开大：

- **点号前缀只适用于「客户自有、且不对外分发子域」的根域。** 如果一个根域下挂着第三方
  可控的子域（例如 CDN、对象存储、托管前端等供应商给的 `*.cdn.example.com`），
  那么放行 `.example.com` 等于把这些第三方子域也一并放进了白名单，这不是我们的规则有问题，
  而是**这个根域本身不该用点号前缀**。
- **这种场景必须改用精确域名逐条列。** 即把真正要放行的主机名（如 `api.example.com`、
  `gw.example.com`）逐条写成精确项，**不要**图省事写 `.example.com`。

一句话：能用精确域名就别用点号前缀；要用点号前缀，先确认该根域的子域全在客户掌控之内。

### 3. 密钥

只通过环境变量读取。启动校验只判断该变量是否存在且非空，**不打印其取值**；
错误信息里只出现环境变量名。

#### 配置文件结构守卫（拒绝明文密钥与明文地址）

`load_config` 对配置做的是**字段白名单**而不是黑名单删除，因此任何想「把密钥塞进配置文件」的写法都会在读取阶段直接报错，不会被静默忽略：

- 厂商条目只允许 `code` / `display_name` / `base_url_env` / `api_key_env` / `filing_no` / `models`；
- 模型条目只允许 `name` / `display_name`；
- 顶层只允许 `providers`；
- 一旦出现 `api_key`、`base_url`、`token`、`secret`、`password`、`key` 等取值型字段，直接抛
  `ConfigError`，错误串写明「配置文件只允许写环境变量名，不得写入密钥或地址明文：<字段名>（厂商 <code>）」；
- CLI 读到这类配置时以配置错误码（非 0）退出，不进入同步。

即：**配置文件里只能出现环境变量名，明文地址与明文密钥在结构层就被拒绝。**

## 六、只读接口

```text
GET /api/gw/providers
```

返回厂商、模型、状态与备案编号。响应对象在序列化前**按白名单挑字段**，不是拿到完整记录后删键：
厂商只输出 `code` / `display_name` / `status` / `filing_no` / `base_url_host` / `models`，
模型只输出 `model_name` / `display_name` / `status` / `filing_no`。

`base_url` 只以主机名形式出现（如 `gw-internal.example`），不含路径与查询串；
任何密钥字段、环境变量取值都不在响应里。

#### 返回语义与入参白名单

**默认返回全部厂商（含 `status=disabled` 的停用厂商），每条都带 `status` 字段。**

可选查询参数 `status=enabled` / `status=disabled` 按状态过滤；这是**唯一**允许的查询参数：

- 除 `status` 之外的任何查询参数 → **400**（提示不支持的查询参数名）；
- `status` 取值不是 `enabled` / `disabled` → **400**；
- 带**非空请求体** → **400**，响应体 `{"detail": "本接口不接受请求体"}`。

之所以只放行 `status` 这一个参数，是因为需求要求「能看出哪些厂商启用、哪些停用」，
而其余入参一律没有语义，静默忽略会让调用方误以为参数生效。

#### 令牌头格式

配置了 `GW_API_TOKEN` 时，对 `Authorization` 请求头做严格校验：

- 去掉首尾空白后必须以**大小写敏感的** `Bearer ` 前缀开头（`bearer ` 小写视为未认证 → 401）；
- 整段请求头长度上限 512 字符，超长直接拒绝 → 401；
- 令牌比较使用 `hmac.compare_digest`（常量时间），不用 `!=`，避免时间侧信道；
- 未配置令牌时（本地开发）放行。

缺少、格式不对或取值错误的令牌一律返回 401，且响应体不含任何数据。

## 七、如何新增一个已备案厂商

以新增厂商 `demo-vendor-d` 为例：

1. **确认备案编号。** 该厂商的生成式 AI 服务备案编号必须已在手；没有编号不要往下做。

2. **确认接口主机在境内。** 拿到该厂商的接口地址，取出主机名，确认它是境内域名。

3. **加白名单条目。** 若主机名不在 `GW_ALLOWED_HOSTS` 里，追加进去。
   需要放行其子域时用点号前缀写法：

   ```text
   GW_ALLOWED_HOSTS=gw-internal.example,.gw-internal.example,.demo-vendor-d.example
   ```

4. **配置两个环境变量。** 在部署环境里设置（不要写进仓库）：

   ```text
   DEMO_VENDOR_D_BASE_URL=https://api.demo-vendor-d.example/v1
   DEMO_VENDOR_D_API_KEY=<该厂商密钥>
   ```

5. **在配置文件里加一段。** 只写变量名与备案编号，不写地址与密钥：

   ```yaml
   providers:
     - code: demo-vendor-d
       display_name: 示例厂商丁
       base_url_env: DEMO_VENDOR_D_BASE_URL
       api_key_env: DEMO_VENDOR_D_API_KEY
       filing_no: DEMO-0004
       models:
         - name: demo-model-d1
           display_name: 示例模型丁一号
   ```

6. **先干跑再落库。** `python -m gw.providers sync --dry-run` 看到校验通过后，
   再去掉 `--dry-run` 真正写入。重复执行不会产生重复记录。

7. **看接口确认。** `GET /api/gw/providers` 里应出现新厂商，`filing_no` 正确，
   且响应里没有任何地址或密钥。

**下线一个厂商**：从配置文件里删掉它那段，再跑一次 `sync`。该厂商与其模型的 `status`
会变成 `disabled`，记录保留，不物理删除，历史引用不断。

## 八、表结构

两张表，遵循平台统一约定（`id` UUID、`org_id`、`site_id`、`created_at`、`created_by`、
`updated_at`、`deleted_at` 软删除）：

- `gw_providers`：`code` 唯一键；`status` 为 `enabled` / `disabled`；
  `base_url_host` 只存主机名，不存完整地址；
- `gw_models`：`(provider_code, model_name)` 联合唯一键；同样用 `status` 表达启停。

同步口径：以唯一键 upsert，重复执行不新增记录，只更新可变字段；
`created_at` 不变，`updated_at` 每次同步刷新。任一厂商校验失败时整批回滚，两表记录数保持不变。

## 九、依赖与边界

- 依赖：FastAPI、SQLAlchemy 2、Alembic、psycopg 3、PyYAML、httpx、pytest。
- **不引入任何厂商官方 SDK**，接入层统一用 httpx（本单不发起模型调用，只做注册与校验）。
- 不向境外发送数据的第三方 SDK 一个都没有引入。
- 全部测试数据为虚构示意值（`demo-vendor-*`、`gw-internal.example`、`DEMO-000x`），
  不含任何真实个人信息或企业信息。
- 本单不含：模型推理调用与重试、计费与配额、厂商账号与备案申请代办、生产库迁移执行。
- 与其他工单的对接点：只读接口的令牌沿用现网关鉴权方式（当前用 `GW_API_TOKEN` 承载，
  对接时替换为网关统一的鉴权中间件即可，改动只在 `app/gw/api.py` 的 `_require_token` 一处）。

## 十、测试与证据

四组用例分别对应四条验收标准：

| 验收标准 | 用例文件 | 证据 |
| --- | --- | --- |
| 缺 filing_no 时启动校验报错并退出 | `tests/test_filing_guard.py` | `docs/checks/pytest-ac1.log` |
| 主机不在白名单内被拒绝启用 | `tests/test_host_guard.py` | `docs/checks/pytest-ac2.log` |
| sync 连续两次记录数不变 | `tests/test_sync_idempotent.py` | `docs/checks/pytest-ac3.log` |
| 接口响应不含密钥与完整地址（含 status 过滤与入参白名单） | `tests/test_providers_api.py` | `docs/checks/pytest-ac4.log` |
| 配置结构守卫：拒绝明文密钥/明文地址字段 | `tests/test_config_guard.py` | `docs/checks/pytest-config-guard.log` |
| 错误输出卫生：YAML 语法错误只报行号、启动失败只打固定文案，均不回显原文片段 | `tests/test_config_guard.py` | `docs/checks/pytest-config-guard.log` |

全量结果：SQLite 后端 60 passed（`docs/checks/pytest-sqlite.log`），
PostgreSQL 16.16 后端 60 passed（`docs/checks/pytest-postgres16.log`）。
分组：AC1 9 / AC2 11 / AC3 8 / AC4 20 / 配置结构守卫 12。
机读状态表在 `docs/checks/ac-states.log`，字段为
`AC编号｜状态项｜期望值｜实测值｜证据文件`。

### 反向对照

每条 AC 都有故意易感的反例，不只是「没崩」：

- AC1：缺 filing_no、空串、纯空白三种都断言失败，且断言错误信息里同时含两个厂商 code；
- AC2：`evil-allowed.example.com` 在只配置 `allowed.example.com` 时断言被拒；
  精确写法下子域断言被拒、点号前缀写法下断言通过；
- AC3：删模型后断言其 `status=disabled` 且总数不变；同步中途抛错后断言计数回到原值；
- AC4：递归遍历全部键名与字符串值，断言搜不到 `api_key`/`secret`/`token` 与 `http` 开头的地址。

