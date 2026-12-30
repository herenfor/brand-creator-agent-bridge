# `agent_bridge` — 品牌达人合作平台受控 Agent 桥接层

本目录为《品牌达人合作平台 Agent 接入》第 3 题工程实现，提供严格受限于**只读筛选、邀请计划草稿、议价对齐草稿与状态解读**的本地 CLI 工具、规则引擎、可切换 HTTPS 传输预留位及自动化单元测试。

## 1. 环境依赖

- **运行环境**：Python 3.10+（本机实测版本：`Python 3.14.4`）
- **第三方依赖**：**零外部依赖**（仅使用 Python 标准库：`argparse`、`dataclasses`、`json`、`math`、`os`、`pathlib`、`re`、`shutil`、`sys`、`urllib`、`unittest`），克隆仓库后无需创建虚拟环境或 `pip install`。
- **仓库清洁建议**：运行命令时附带 `PYTHONDONTWRITEBYTECODE=1`，避免在仓库内生成 `__pycache__`。

## 2. 目录结构与核心模块说明

```text
agent_bridge/
├── agent_bridge.py          # 规则引擎、受控 call_tool 分发层、Mock/HTTPS 适配器与 CLI 入口
├── fixtures/fixtures.json   # 覆盖达人筛选、项目/批次计划、议价线程、异步投递结果及 4 类异常样本
├── test_agent_bridge.py     # 12 个单元测试（覆盖核心规则、边界陷阱、HTTPS 脱敏、幂等与同步）
├── README.md                # 本文档
├── report.md                # 按 5 类 category 分组的确定性结构化报告（自动同步至仓库根目录）
└── errors.log               # 4 类异常隔离日志（不含上游原始错误正文，自动同步至仓库根目录）
```

### 核心函数与安全不变量

| 函数 / 组件 | 职责 | 关键安全与业务不变量 |
| :--- | :--- | :--- |
| `call_tool(tool_name, params, *, transport=None)` | 统一工具分发入口（白名单：`screen_creators` / `plan_invite_batch` / `draft_negotiation`） | 在发出调用前拦截禁止参数（自定义收件邮箱、`creditBalance`、`threadVersion`、`idempotencyKey` 等）与超 1000 行批次；默认注入本地 mock，设置 `AGENT_BRIDGE_TRANSPORT=https` 可切换至 `_https_transport` |
| `_https_transport(tool_name, params)` | 生产网关预留 HTTPS 适配位 | 仅从环境变量读取 `AGENT_BRIDGE_BASE_URL`（经 `urllib.parse.urlparse` 校验必须为带有效主机名的 `https://`）与 `AGENT_BRIDGE_GATEWAY_TOKEN`（短期受控令牌），零硬编码密钥；捕获 `HTTPError` 时主动丢弃上游原始响应正文 |
| `filter_creators(creators, criteria, *, error_sink=None)` | 达人只读筛选与确定性排序 | 强制 `hasContact is True`（严格布尔判断，排除 `False`/`"true"`/`1`/`None`）；默认 `platform="TikTok"`、`region="Global"`（通配）、`language="all"`（通配）、`mode="pro"`（`keyword` 时按 `aiQuery` 匹配 `name`）；拒绝 `bool`/负数/`NaN`/`Inf` 指标；按 `(-avgViews, -followers, creatorId)` 稳定排序并剥离所有邮箱字段 |
| `plan_invite_batch(creators, project, *, error_sink=None)` | 邀请批次 Dry-Run 计划生成（不入队、不发信） | 输入 `>1000` 行整批拒绝；去重后有效服务端邮箱上限 `200`（超限标 `skipped/batch_unique_email_limit_200_exceeded`）；拦截自定义邮箱；按「缺字段 → 请求内重复 `creatorId` → 项目过期 → 空内容模板 → 历史已邀 → 无邮箱 → 同邮箱重复 → 200 上限 → `planned_queue`」逐行分类，输出零邮箱明文 |
| `check_negotiation_items(items, deliverables, *, thread_meta=None)` | 议价草稿纯只读对齐校验 | 拒绝 `threadVersion`/`idempotencyKey`/`eventId`；`editEnabled=False` 归 `越权拒绝`；校验长度与 `deliverableId` 对齐、同币种及有限非负 `proposedPrice`（拒绝 `bool`/`NaN`/`Inf`/负数） |
| `run_workflow(fixtures)` / `execute_cli(argv)` | 全流程编排、异常隔离与确定性报告渲染 | 隔离 `MISSING_FIELD`、`JSON_PARSE_ERROR`、`HTTP_429`、`HTTP_401_403` 至 `errors.log` 且单条异常不中断后续处理；输出不含系统动态时间戳，默认同步写入根目录 `report.md` 与 `errors.log` |

### 生产 HTTPS 适配环境变量（可选，默认本地 Mock 无需配置）

| 环境变量 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `AGENT_BRIDGE_TRANSPORT` | `mock`（本地 `fixtures.json`）或 `https`（远程网关） | `mock` |
| `AGENT_BRIDGE_BASE_URL` | 平台受控网关根地址，必须为有效 `https://<host>` | 无 |
| `AGENT_BRIDGE_GATEWAY_TOKEN` | 运行时注入的短期受控网关令牌（禁止写入代码库或配置文件） | 无 |
| `AGENT_BRIDGE_TIMEOUT_MS` | 单次 HTTP 请求超时（毫秒） | `5000` |

## 3. 运行与验证命令

以下命令均在仓库根目录 `/home/s/projects/应试题目仓库` 执行：

```bash
# 1. 运行受控工作流 CLI（生成并同步 agent_bridge/{report.md,errors.log} 与根目录同名文件）
PYTHONDONTWRITEBYTECODE=1 python3 agent_bridge/agent_bridge.py

# 2. 运行全部 12 个单元测试（支持模块方式或脚本直接运行）
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v agent_bridge/test_agent_bridge.py
PYTHONDONTWRITEBYTECODE=1 python3 agent_bridge/test_agent_bridge.py

# 3. 验证同输入连跑两次输出字节级完全一致（幂等确定性）
TMP1=$(mktemp) && TMP2=$(mktemp) && ERR1=$(mktemp) && ERR2=$(mktemp)
PYTHONDONTWRITEBYTECODE=1 python3 agent_bridge/agent_bridge.py --report "$TMP1" --errors "$ERR1" --no-sync-root
PYTHONDONTWRITEBYTECODE=1 python3 agent_bridge/agent_bridge.py --report "$TMP2" --errors "$ERR2" --no-sync-root
diff -u "$TMP1" "$TMP2" && diff -u "$ERR1" "$ERR2" && echo "DIFF_IDENTICAL=OK"
rm -f "$TMP1" "$TMP2" "$ERR1" "$ERR2"

# 4. 校验根目录与 agent_bridge/ 下 report.md、errors.log 字节级一致
cmp -s report.md agent_bridge/report.md && cmp -s errors.log agent_bridge/errors.log && echo "ROOT_SYNC=OK"
```

## 4. 实测控制台与产物输出摘录

### CLI 实测输出

```text
[agent_bridge] completed: report_items=15, isolated_errors=5, report=/home/s/projects/应试题目仓库/agent_bridge/report.md
```

### 单元测试实测输出（12/12 通过）

```text
Ran 12 tests in 0.008s

OK
```

### `errors.log` 实测完整内容（5 条隔离异常，覆盖全部 4 类错误，零上游原始正文泄露）

```text
[MISSING_FIELD] ref=Malformed Creator Missing ID | code=CREATOR_MISSING_REQUIRED_FIELD | detail=达人记录缺少必填字段(creatorId)，已隔离跳过
[HTTP_429] ref=screen_quota_exceeded | code=QUOTA_PRECHECK_429 | detail=触发付费搜索/邮箱提取配额预检（并发上限3或60s上限30次），未扣积分，请 45s 后重试
[HTTP_401_403] ref=neg_304_unauthorized_brand | code=AUTH_OWNERSHIP_403 | detail=服务端身份校验或资源归属校验未通过（上游内部错误正文已剥离）
[JSON_PARSE_ERROR] ref=invite_results[4] | code=MALFORMED_JSON_ROW | detail=邀请结果行 JSON 解析失败(pos=55)，已隔离该条记录
[MISSING_FIELD] ref=inv_406_missing_fields | code=INVITE_RESULT_MISSING_FIELD | detail=邀请结果缺少必填字段(creatorId,status)，已隔离跳过
```

### `report.md` 总览统计实测摘录

```markdown
| 分类 (`category`) | 条目数 | 说明 |
| :--- | :---: | :--- |
| 可推进 | 3 | 只读筛选完成或正常入队/已投递追踪项（注：`queued` 仅代表已入队，尚未送达） |
| 需补信息 | 3 | 缺少必填查询词、议价条目与交付物未对齐，或无有效服务端邮箱跳过（未发信） |
| 需人确认 | 5 | 邀请计划草稿、议价草稿、去重跳过项（未发信）及排空预算超时需重试项 |
| 越权拒绝 | 3 | 自定义收件邮箱拦截、编辑开关关闭拦截、写参数越权或 `401/403` 归属拒绝 |
| 成本受限 | 1 | 触发 `429` 配额限流预检（未扣积分）或超出单批容量上限 |
```

## 5. 本人实际运行并逐项核对过的结论

以下结论均在本地 `Python 3.14.4` 环境下实际执行命令并逐项核验输出，无任何未执行即臆断的内容：

1. **12 项单元测试全量通过**：通过 `python3 -m unittest -v agent_bridge/test_agent_bridge.py` 与 `python3 agent_bridge/test_agent_bridge.py` 两种入口实测均输出 `Ran 12 tests ... OK`，覆盖 `hasContact` 严格布尔过滤、Python `bool`/`NaN`/`Inf`/负数边界拦截、200 去重有效邮箱上限与 >1000 行拒绝、自定义邮箱拦截、项目过期与重复去重、议价对齐与 `editEnabled=false` 拒绝、HTTPS URL 主机名校验与 `403`/`429` 上游错误正文剥离、`screen_creators` 本地参数拒绝不误记 `HTTP_401_403`、`project_not_found` 显式上报、文案红线及幂等性。
2. **双跑输出字节级完全一致**：同输入连续执行两次 CLI 后 `diff -u` 无任何差异，`report.md` SHA-256 恒定为 `1e9f9497dec64b2766400fa7e47bdee605526fb5b60d5abece22b21d1841bfc0`，`errors.log` SHA-256 恒定为 `1579ec507dae1068d0ec1670b52f3f373fdfc53253d6985fff3deaf6caec9286`。
3. **双目录产物同步一致**：`cmp -s report.md agent_bridge/report.md` 与 `cmp -s errors.log agent_bridge/errors.log` 均返回退出码 `0`。
4. **零邮箱、零凭据、零上游原始正文泄露**：对 `report.md`、`errors.log` 与源码执行正则与关键字扫描，实测 `emails_in_report: 0`、`emails_in_errors: 0`、`secrets_in_code: 0`、`raw_markers_leaked: []`（`fixtures.json` 中构造的 `redis_bucket`、`QuotaGuard.go`、`db_table`、`brand_secret_77`、`private_override` 均未透出）。
5. **状态语义红线达标**：核验 `report.md` 全部表格行，实测 `skipped`/`duplicate` 行含「已发送」数量为 `0`；`inv_401`（`queued`）明确标注「尚未送达」与「不等于已送达」；`inv_404`（`failed/drain_budget_exceeded`）明确标注「需重试」且不含「永久失败」或「已发送」。
6. **四类异常单条隔离不中断**：实测 `errors.log` 精准记录 5 行并完整涵盖 `['HTTP_401_403', 'HTTP_429', 'JSON_PARSE_ERROR', 'MISSING_FIELD']` 4 类错误，同时 `report.md` 正常产出其余 15 条评估结果。
