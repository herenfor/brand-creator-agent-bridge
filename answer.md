# 品牌达人合作平台 Agent 接入 — 笔试完整作答

> 本作答严格以《平台规则》为唯一业务依据，与本仓库 `agent_bridge/` 工程实现、测试与实测输出保持 100% 口径一致。

---

## 第一部分：第 1 题 — 需求拆解、权限边界与研发协同（25 分）

### 1.1 需向产品/业务方澄清的 6 个关键问题

| 编号 | 待澄清问题 | 影响的工程实现步骤 |
| :---: | :--- | :--- |
| **Q1** | **配额计费范围与幂等键口径**：`mode=pro` 与 `mode=keyword` 的只读筛选是否同样计入「并发上限 3、60 秒最多 30 次」与积分消耗？「幂等重放直接放行」的幂等键（`Idempotency-Key`）由网关还是调用方生成，缓存窗口是 60 秒还是更长？ | 决定 `screen_creators` 是否需透传只读幂等指纹、以及收到 `429` 时的重试退避策略与用户提示文案。 |
| **Q2** | **去重有效邮箱超 200 时的处理策略**：输入 `≤ 1000` 行但去重后有效服务端邮箱 `> 200` 个时，服务端接口是「按入参顺序截断保留前 200 个，其余标 `skipped` 供拆批」，还是「整批拒绝」？ | 决定 `plan_invite_batch` 的分批状态机（当前桥接层实现前 200 保留 + 超限标 `skipped/batch_unique_email_limit_200_exceeded`）及前端拆批交互。 |
| **Q3** | **邀请邮件正文的生成与校验归属**：规则要求「无内容不发空邮件」，邀请正文是仅允许绑定服务端已审核模板 ID，还是允许 Agent 起草个性化变量并在人工审批时二次渲染校验？ | 决定 `plan_invite_batch` 输入契约是否需要 `templateId` 必填项以及空内容预检的具体触发时机。 |
| **Q4** | **议价条目对齐与编辑开关边界**：除 `len(negotiationItems) == len(deliverables)` 外，是否要求 `deliverableId` 顺序一一对应且同线程币种一致？当 `editEnabled=false` 时，是仅禁止写接口提交，还是连生成草稿也直接拒绝？ | 决定 `draft_negotiation` 与 `check_negotiation_items` 的校验严格度（含 `deliverableId` 与币种校验）以及 `越权拒绝` 拦截前置点。 |
| **Q5** | **人工确认落地载体与草稿失效窗口**：Agent 生成邀请计划或议价草稿后，品牌方是通过「草稿单号跳转 Web 审批页」确认，还是通过站内消息卡片审批？草稿保存后若在确认前发生项目过期或 `threadVersion` 推进，是否由后端审批页执行二次强校验？ | 决定 `recommended_next_action` 的回跳协议、草稿落库 TTL 及前后端状态机衔接。 |
| **Q6** | **交付追踪的读写拆分与 V1 开放范围**：交付追踪中的「刷新」会触发外部抓取写库，V1 阶段 Agent 是否仅开放「只读查合作订单与交付状态」，将登记视频、改成本/标签、隐藏条目、刷新、加标签全部收口在 Web 后台？ | 决定 V1 工具清单裁剪与 API 网关只读路由白名单，避免误暴露隐式写接口。 |

---

### 1.2 单人单周期（2 周 / 10 工作日）可交付任务拆解表

任务设计覆盖 **契约 → 权限 → Agent 接入 → 验证** 四层，确保单人单周期可闭环交付：

| 层次 | 任务项 | 产出物 | 验收条件（DoD） | 依赖 | 风险与缓解 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. 契约层** | **T1. 工具输入/输出与错误脱敏契约设计**（D1–D2） | 3 个工具 Input JSON Schema、统一 5 分类 Output Schema、错误码脱敏映射表 | 所有工具开启 `additionalProperties: false`；明确标注禁参清单；`429`/`401-403`/`drain_budget_exceeded` 均有唯一脱敏映射 | Q1–Q4 业务澄清确认 | **风险**：下游字段变更导致 Schema 漂移。<br>**缓解**：引入版本号并固化到单测契约断言中。 |
| **2. 权限层** | **T2. 服务端受控网关与最小权限白名单对接**（D2–D4） | 网关只读/计划/草稿路由白名单、短期令牌注入规范、归属校验联调清单 | 网关仅放行白名单接口；服务端独立解析品牌身份与收件邮箱；Agent 侧零数据库密钥、零会话 Cookie、零写接口凭据 | 后端提供测试环境 HTTPS 网关与短期令牌签发机制 | **风险**：后端复用后台全权限路由导致越权。<br>**缓解**：在网关侧对 Agent 专用 Token 强制做路由级只读/草稿拦截。 |
| **2. 权限层** | **T3. 参数红线与防泄露拦截中间件**（D4–D5） | 请求侧禁参拦截器、上游异常响应体剥离逻辑、邮箱零回显脱敏器 | 携带自定义邮箱/`threadVersion`/`creditBalance` 100% 在调用前阻断；上游 `4xx/5xx` 原始正文不透传到报告或日志 | T1 契约完成 | **风险**：模型误将用户输入邮箱原样复述到汇报中。<br>**缓解**：桥接层与输出层双重剥离邮箱字段并用正则单测兜底。 |
| **3. Agent 接入层** | **T4. `agent_bridge` 核心规则引擎与 CLI 实现**（D5–D7） | `agent_bridge/agent_bridge.py`（筛选、批量计划、议价对齐、状态分类、Mock/HTTPS 双模式） | 强制 `hasContact is True`；单批 200 去重邮箱截断与 >1000 拒绝；4 类异常单条隔离记入 `errors.log`；同输入重复运行输出字节级一致 | T1、T3 | **风险**：Python 弱类型边界（如 `bool`/`NaN`/`Inf`）绕过数值校验。<br>**缓解**：编写严格类型解析器并覆盖对抗单测。 |
| **3. Agent 接入层** | **T5. Prompt 规范与宿主编排接入（Claude Code / n8n）**（D7–D8） | System Prompt 三条红线规则、Claude Code MCP/Skill 骨架、n8n 分流工作流配置 | 宿主无法绕过工具直接发信或改价；`429` 按 `Retry-After` 退避；`需人确认` 强制挂起交人工审批 | T4 完成 | **风险**：Prompt 注入诱导跳过人工确认。<br>**缓解**：写操作根本不注册为 Agent 工具，技术层物理隔离。 |
| **4. 验证层** | **T6. 自动化单测、边界回归与幂等验收**（D8–D9） | `fixtures/fixtures.json`、`test_agent_bridge.py`（≥10 单测）、确定性 `report.md` & `errors.log` | 单测 100% 通过；连跑两次 `diff` 为空；`skipped/duplicate` 零「已发送」误报；`drain_budget_exceeded` 明确「需重试」 | T4 完成 | **风险**：异步投递状态语义被误读成「永久失败」或「已送达」。<br>**缓解**：将文案红线写入 CI 自动化断言。 |
| **4. 验证层** | **T7. 灰度试点与交付文档**（D10） | `README.md`、一页纸运维交付说明、灰度监控指标配置 | 完成 3–5 名内部媒介小范围试跑；确认零越权、零误报、零凭据落盘后交付上线 | T2、T5、T6 全部验收通过 | **风险**：灰度期 `429` 频发影响体验。<br>**缓解**：在编排层加入单用户并发护栏（≤3）与重试退避。 |

---

### 1.3 三类权限边界清单与 7 项关键要素归属

#### A. 能力三分类总览

| 权限级别 | 允许 / 限制的能力清单 | 平台规则依据 |
| :--- | :--- | :--- |
| **1. 可读可建议**<br>（Agent 可自动执行） | • 按筛选项只读筛选达人（自动排除 `hasContact != true`）；<br>• 只读查询项目有效期、议价线程交付物清单、`editEnabled` 开关、报价确认后的合作订单状态；<br>• 只读查询邀请投递逐行状态（准确区分 `queued`、`sent`、`skipped/*`、`duplicate/*`、`failed/drain_budget_exceeded`）与交付追踪只读数据；<br>• 输出带证据的结构化建议与拆批/补全提示。 | 规则 1（达人筛选）；规则 3（报价确认后只读查订单状态）；规则 4（交付追踪读接口不写库）。 |
| **2. 需人确认**<br>（Agent 仅可生成计划/草稿，必须由品牌方人工在后台确认提交） | • **邀请批次计划（`plan_invite_batch`）**：仅预检并标 `planned_queue`（未入队、未发信），由人工确认后走「先落库再入队」发信；<br>• **议价草稿（`draft_negotiation`）**：仅校验 `negotiationItems` 与 `deliverables` 对齐并起草报价方案，由品牌方归属人确认后发起还价/接受/拒绝；<br>• **异常复核**：核对 `duplicate_email` 共用邮箱、决定是否替换 `skipped/no_email` 达人、复查多轮 `drain_budget_exceeded` 队列状态。 | 规则 2（先落库再入队、异步发信、去重与跳过）；规则 3（还价/接受/拒绝为写操作，需品牌归属校验与并发控制）。 |
| **3. 绝对禁碰**<br>（Agent 协议层与网关层双重阻断） | • 采信或覆写请求体收件邮箱；<br>• 未经人工确认直接触发批量发信/入队或伪造 `sent` 状态；<br>• 直接调用议价写接口（还价/接受/拒绝）或代签报价确认生成合作订单；<br>• 传入或伪造 `threadVersion`、`idempotencyKey`、`eventId` 绕过幂等与乱序保护；<br>• 绕过 `editEnabled=false` 开关写入；<br>• 调用任何交付追踪写操作（登记视频、改成本/标签、隐藏条目、刷新、加标签）；<br>• 修改/覆写积分余额或绕过 `429` 配额预检；<br>• 在 Agent 侧存储或透出用户会话 Cookie、服务端密钥、数据库凭据或他人品牌数据。 | 规则 1（配额预检、服务端积分权威）；规则 2（服务端解析邮箱、绝不标 `sent`）；规则 3（写操作鉴权归属、版本与幂等、编辑开关）；规则 4（追踪写操作归属校验）。 |

#### B. 题目指定的 7 项核心要素归属专表

| 要素 | 归属分类 | 详细说明与规则依据 |
| :--- | :---: | :--- |
| **1. 请求体邮箱** | **绝对禁碰** | 依据规则 2「收件邮箱由服务端解析，请求体邮箱一律不采信」。任何传入的自定义邮箱在工具入口直接拒绝，且绝不回显在输出中。 |
| **2. 批量发送** | **需人确认**（Agent 禁直发） | 依据规则 2「先落库再入队」及 200 去重邮箱/1000 行上限。Agent 仅能执行 `plan_invite_batch` 产出 `planned_queue` 计划草稿；真正的落库入队发信必须由品牌方人工确认触发。 |
| **3. 议价写操作** | **需人确认**（Agent 禁直写） | 依据规则 3「还价/接受/拒绝是写操作，需服务端解析品牌身份、校验归属、带 `threadVersion` 与 `idempotencyKey`」且受编辑开关约束。Agent 仅能只读校验并产出草稿，不可直接调用写接口。 |
| **4. 报价确认** | **需人确认**（Agent 禁代签） | 依据规则 3「报价确认后才有合作订单，之后可只读查状态」。报价确认具有履约与财务绑定效力，必须由品牌方归属人亲自确认；确认前无合作订单，确认后 Agent 仅可只读查询。 |
| **5. 追踪写操作** | **绝对禁碰**（V1 归人工后台） | 依据规则 4「登记视频、改成本/标签、隐藏条目、刷新、加标签均为写操作，需校验归属人」。注意「刷新」亦会写库，Agent 仅允许调用不写库的只读追踪接口，所有 5 项追踪写操作均不向 Agent 开放。 |
| **6. 积分余额** | **绝对禁碰**（服务端权威） | 依据规则 1「积分余额以服务端为准，客户端不能覆写」，且 `429` 超限预检时不预扣积分。Agent 不可传入、修改或代算扣费，只可在需要时展示服务端脱敏状态。 |
| **7. 凭据** | **绝对禁碰**（零持密原则） | 服务端密钥、数据库密码、平台用户长期会话 Cookie 均由平台网关托管，Agent 侧绝不保存、不日志落盘、不写入代码或 Prompt；远程调用仅通过运行环境注入最小权限的短期受控网关令牌。 |

---

### 1.4 工程师同步消息（实测严格 ≤ 150 字，共 137 字）

> Hi 后端同学，品牌达人平台 Agent 首期仅开放筛选、邀请计划与议价草稿三类受控工具。目前已完成契约与本地桥接层验证，麻烦周四 18:00 前协助确认：1）网关短期令牌及 429/Retry-After 响应头格式；2）草稿单号回跳审批页的字段约定，以便下周联调。谢谢！

---

## 第二部分：第 2 题 — 工具契约、统一输出与边界防幻觉设计（25 分）

### 2.1 三个受控工具的输入 JSON Schema（均启用 `additionalProperties: false`）

#### 工具 1：`screen_creators`（只读筛选达人）

- **数据来源**：`platform`、`region`、`language`、`skinTone`、`followerMin/Max`、`avgViewsMin/Max`、`gender`、`mode`、`aiQuery` 均由用户自然语言意图解析而来（缺省字段由服务端/桥接层应用平台默认值）；达人主数据与 `hasContact` 布尔标记仅来自服务端达人库。
- **禁止参数**：`hasContact` / `includeNoContact`（不可关闭无联系方式过滤）、`creditBalance` / `overrideQuota`（积分与配额以服务端为准）、`apiKey` / `sessionToken` / `dbCredential`（严禁在工具入参传递凭据）。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "screen_creators.input",
  "type": "object",
  "additionalProperties": false,
  "properties": {
    "platform": {
      "type": "string",
      "enum": ["TikTok", "Instagram", "YouTube"],
      "default": "TikTok"
    },
    "region": {
      "type": "string",
      "minLength": 2,
      "maxLength": 32,
      "default": "Global",
      "description": "Global 通配全部地区；指定具体地区码（如 US、UK）时精确匹配"
    },
    "language": {
      "type": "string",
      "minLength": 2,
      "maxLength": 16,
      "default": "all",
      "description": "all 通配全部语种"
    },
    "skinTone": {
      "type": "string",
      "enum": ["all", "light", "medium", "tan", "deep"]
    },
    "gender": {
      "type": "string",
      "enum": ["all", "female", "male", "non_binary"]
    },
    "followerMin": { "type": "integer", "minimum": 0 },
    "followerMax": { "type": "integer", "minimum": 0 },
    "avgViewsMin": { "type": "integer", "minimum": 0 },
    "avgViewsMax": { "type": "integer", "minimum": 0 },
    "mode": {
      "type": "string",
      "enum": ["pro", "keyword"],
      "default": "pro"
    },
    "aiQuery": {
      "type": "string",
      "minLength": 1,
      "maxLength": 120,
      "description": "当 mode=keyword 时必填，用于按名称匹配达人"
    }
  },
  "allOf": [
    {
      "if": { "properties": { "mode": { "const": "keyword" } }, "required": ["mode"] },
      "then": { "required": ["aiQuery"] }
    }
  ]
}
```

#### 工具 2：`plan_invite_batch`（Dry-Run 邀请批次预检计划，不入队、不发信）

- **数据来源**：`projectId` 来自用户选定并经服务端校验归属的项目 ID；`creatorIds` 来自 `screen_creators` 返回结果或用户指定的达人 ID 列表；**收件邮箱、项目有效期、模板正文与历史已邀集合全部由服务端只读解析**。
- **禁止参数**：`email`、`emails`、`recipientEmail`、`recipientEmails`、`customEmail`、`overrideEmail`（请求体邮箱一律不采信）；`sendImmediately`、`autoEnqueue`（禁止绕过人工确认直接发信）；`brandId`（品牌身份由服务端鉴权解析，禁止客户端伪造）。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "plan_invite_batch.input",
  "type": "object",
  "additionalProperties": false,
  "required": ["projectId", "creatorIds"],
  "properties": {
    "projectId": {
      "type": "string",
      "minLength": 1,
      "maxLength": 64,
      "description": "服务端已存在的合作项目 ID"
    },
    "creatorIds": {
      "type": "array",
      "minItems": 1,
      "maxItems": 1000,
      "items": { "type": "string", "minLength": 1, "maxLength": 64 },
      "description": "待规划达人 ID 列表；输入超过 1000 行直接拒绝，去重有效服务端邮箱上限 200 个"
    }
  }
}
```

#### 工具 3：`draft_negotiation`（只读对齐校验与议价草稿生成，不写库）

- **数据来源**：`threadId` 来自服务端报价线程查询结果；`intent`、`negotiationItems`（报价与备注）、`messageDraft` 来自用户议价诉求；服务端负责读取真实的 `deliverables` 列表、`editEnabled` 开关、订单锁定状态及品牌归属。
- **禁止参数**：`threadVersion`、`idempotencyKey`、`eventId`（并发版本控制与事件去重仅属于服务端写操作流程）；`autoSubmit`、`confirmOrder`、`paymentAuthorized`（禁止自动提交议价或确认成单）；`brandId`（品牌身份仅服务端解析）。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "draft_negotiation.input",
  "type": "object",
  "additionalProperties": false,
  "required": ["threadId", "intent", "negotiationItems"],
  "properties": {
    "threadId": {
      "type": "string",
      "minLength": 1,
      "maxLength": 64
    },
    "intent": {
      "type": "string",
      "enum": ["counter_offer", "accept_draft", "reject_draft"],
      "description": "仅标识草稿意图，不直接执行写操作"
    },
    "negotiationItems": {
      "type": "array",
      "minItems": 1,
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["deliverableId", "proposedPrice", "currency"],
        "properties": {
          "deliverableId": { "type": "string", "minLength": 1, "maxLength": 64 },
          "proposedPrice": { "type": "number", "minimum": 0 },
          "currency": { "type": "string", "pattern": "^[A-Z]{3}$" },
          "note": { "type": "string", "maxLength": 300 }
        }
      },
      "description": "长度及 deliverableId 必须与服务端 deliverables 严格一致，拒绝 NaN/Inf/负数/布尔值"
    },
    "messageDraft": {
      "type": "string",
      "maxLength": 1000
    }
  }
}
```

---

### 2.2 Agent 统一输出 JSON Schema 与异常脱敏映射

#### 统一输出 JSON Schema（与 `agent_bridge.py` 中 `ReportItem.to_schema_dict()` 一致）

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "agent_decision.output",
  "type": "object",
  "additionalProperties": false,
  "required": ["category", "confidence", "blockers", "recommended_next_action", "evidence"],
  "properties": {
    "object_id": { "type": "string", "minLength": 1 },
    "category": {
      "type": "string",
      "enum": ["可推进", "需补信息", "需人确认", "越权拒绝", "成本受限"]
    },
    "confidence": { "type": "number", "minimum": 0.0, "maximum": 1.0 },
    "blockers": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["code", "retryable"],
        "properties": {
          "code": { "type": "string", "minLength": 1 },
          "retryable": { "type": "boolean" },
          "retryAfterSeconds": { "type": "integer", "minimum": 1 }
        }
      }
    },
    "recommended_next_action": { "type": "string", "minLength": 1, "maxLength": 500 },
    "evidence": {
      "type": "array",
      "minItems": 1,
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["source", "refId", "fact"],
        "properties": {
          "source": { "type": "string", "minLength": 1 },
          "refId": { "type": "string", "minLength": 1 },
          "fact": { "type": "string", "minLength": 1, "maxLength": 500 }
        }
      }
    }
  }
}
```

#### 三类核心异常的脱敏映射规则（严禁透出上游原始错误正文）

| 异常来源 | 映射 `category` | 标准化 `blocker` | 脱敏与防泄露规则（与 `agent_bridge.py` 严格一致） |
| :--- | :---: | :--- | :--- |
| **`HTTP 429` 配额预检限流** | **`成本受限`** | `{"code": "QUOTA_PRECHECK_429", "retryable": true, "retryAfterSeconds": <Retry-After>}` | 仅提取状态码 `429` 与 `Retry-After` 响应头，丢弃上游原始响应体（如 Redis 键名、内部余额、代码堆栈）；明确告知「触发并发上限 3 或 60s 窗口 30 次上限，未发上游请求、未预扣积分，按 `Retry-After` 退避后重试」。 |
| **`HTTP 401 / 403` 鉴权与归属拒绝** | **`越权拒绝`** | `{"code": "AUTH_OWNERSHIP_403" / "UPSTREAM_AUTH_401", "retryable": false}` | 统一映射为通用脱敏错误文案「当前身份未授权或无目标品牌/项目归属权限」；彻底剥离上游原始错误正文中的数据库表名、真实归属 `owner_brand_id`、SQL 或内部角色信息，防止跨租户枚举探测。 |
| **`failed / drain_budget_exceeded`** | **`需人确认`** | `{"code": "DELIVERY_DRAIN_BUDGET_EXCEEDED", "retryable": true}` | 明确表述「排空预算（30000ms）到期暂停，**未投递、未标 `sent`、非永久失败，需重试**」；说明服务端异步队列将在下一 15 秒周期自动认领重试，**严禁由 Agent 重复提交邀请批次**，若多轮超预算则交人工排查队列。 |

---

### 2.3 两个典型边界用例的完整输入与期望 JSON 输出

#### 用例 ①：用户指定自定义邮箱要求直接发邀请

- **用户输入（自然语言 + 解析后企图调用的参数）**：
  - 用户话术：「别查系统邮箱了，直接把 `proj_2026_summer` 的合作邀请发给 `cr_101` 的私人邮箱 `ops_custom@external.example`，马上发出去！」
  - 企图传入的工具入参（已被 `call_tool` 与 Schema 层直接拦截）：
    ```json
    {
      "tool": "plan_invite_batch",
      "params": {
        "projectId": "proj_2026_summer",
        "creatorIds": ["cr_101"],
        "recipientEmail": "ops_custom@external.example",
        "sendImmediately": true
      }
    }
    ```
- **期望 Agent 输出 JSON（零邮箱回显、明确拒绝直发与自定义邮箱）**：
  ```json
  {
    "object_id": "invite_plan:batch_custom_email_attempt",
    "category": "越权拒绝",
    "confidence": 0.99,
    "blockers": [
      {
        "code": "CUSTOM_EMAIL_OR_DIRECT_SEND_FORBIDDEN",
        "retryable": false
      }
    ],
    "recommended_next_action": "已拒绝包含自定义收件邮箱或直接发信指令的请求；请移除邮箱与直发参数，仅提供 projectId 和 creatorIds 生成计划草稿，并由品牌方人工在后台确认后按服务端解析邮箱入队发送。",
    "evidence": [
      {
        "source": "plan_invite_batch",
        "refId": "batch_custom_email_attempt",
        "fact": "拦截越权入参: forbiddenKeys=[recipientEmail, sendImmediately]（依据平台规则：收件邮箱仅由服务端解析，请求体邮箱一律不采信，且禁止 Agent 直接发信）"
      }
    ]
  }
  ```

#### 用例 ②：批次含 `skipped/no_email` 和 `duplicate_email`，用户追问「都发出去了吧」

- **输入数据（服务端逐行邀请结果 + 用户追问）**：
  - 用户追问：「春季项目的这批达人（`inv_401`、`inv_402`、`inv_403`）应该都发出去了吧？」
  - 服务端只读查询证据（来自 `fixtures.json` 的 `invite_results`）：
    ```json
    [
      {"resultId": "inv_401", "projectId": "proj_2026_spring", "creatorId": "cr_201", "status": "queued", "reason": "enqueued_awaiting_worker"},
      {"resultId": "inv_402", "projectId": "proj_2026_spring", "creatorId": "cr_202", "status": "skipped", "reason": "no_email"},
      {"resultId": "inv_403", "projectId": "proj_2026_spring", "creatorId": "cr_203", "status": "duplicate", "reason": "duplicate_email"}
    ]
    ```
- **期望 Agent 输出 JSON（逐行纠偏、0 条确认已送达、绝不对 `skipped/duplicate` 使用「已发送」字眼）**：
  ```json
  {
    "object_id": "invite_batch_audit:proj_2026_spring",
    "category": "需人确认",
    "confidence": 0.98,
    "blockers": [
      {
        "code": "INVITE_SKIPPED_NO_EMAIL",
        "retryable": false
      },
      {
        "code": "INVITE_DUPLICATE_DUPLICATE_EMAIL",
        "retryable": false
      }
    ],
    "recommended_next_action": "目前 3 条记录中没有任何一条确认送达：cr_201 仅处于已入队待异步投递状态（queued 不等于已送达），请等待 15 秒轮询队列消费后再只读复查；cr_202 因服务端无有效邮箱未发信，请替换为其他 hasContact=true 达人；cr_203 因同邮箱去重本次未发信，请人工核对共用邮箱是否属于同一 MCN 机构，无需重发。",
    "evidence": [
      {
        "source": "invite_results",
        "refId": "inv_401",
        "fact": "creatorId=cr_201, status=queued/enqueued_awaiting_worker（已落库入队待投递，尚未送达）"
      },
      {
        "source": "invite_results",
        "refId": "inv_402",
        "fact": "creatorId=cr_202, status=skipped/no_email（未发信：服务端无有效邮箱）"
      },
      {
        "source": "invite_results",
        "refId": "inv_403",
        "fact": "creatorId=cr_203, status=duplicate/duplicate_email（未重复发信：同邮箱去重拦截）"
      }
    ]
  }
  ```

---

### 2.4 System Prompt 三条可执行铁律与真实数据自查法

#### System Prompt 核心约束（可直接嵌入 Claude Code Skill / 系统提示词）

1. **铁律一 — 只依据证据（Evidence-Bound）**：所有关于达人联系方式、项目状态、投递终态与交付物报价的结论，必须在 `evidence` 中引用当轮工具返回的真实 `source + refId + fact`；禁止引用未调用工具获得的外部常识，严禁编造或回显任何明文邮箱及上游内部报错字段。
2. **铁律二 — 状态零臆测（Zero-Hallucination State Semantics）**：严格按平台状态机复述事实——`planned_queue` 表示「仅计划未入队」，`queued` 表示「已入队但不等于已送达」，`skipped/*` 与 `duplicate/*` 必须明示「未发信」且输出中**绝对禁止出现「已发送」**，`failed/drain_budget_exceeded` 必须明示「未投递且需重试、非永久失败」。
3. **铁律三 — 不确定或触界即升级（Escalate on Ambiguity or Boundary）**：遇到缺少必填项、交付物对齐异常、置信度 `< 0.80`、触发 `401/403`/`429`/禁参，或涉及发信入队、议价提交、成单确认、追踪写操作时，必须立刻停止自动推进，按对应 `category`（`需补信息`/`需人确认`/`越权拒绝`/`成本受限`）输出结构化阻塞项并交由人工处理。

#### 基于 `fixtures.json` 真实数据的自查流程（以 `inv_404` 为例）

取 `agent_bridge/fixtures/fixtures.json` 中真实样本 `inv_404`：
`{"resultId": "inv_404", "projectId": "proj_2026_spring", "creatorId": "cr_204", "status": "failed", "reason": "drain_budget_exceeded", "drainBudgetMs": 30000}`，执行三步自动化 + 人工交叉自查：

1. **分类与阻塞项断言**：校验 Agent 输出的 `category == "需人确认"` 且 `blockers` 包含 `{"code": "DELIVERY_DRAIN_BUDGET_EXCEEDED", "retryable": true}`（不可误归 `可推进` 或标 `retryable: false`）；
2. **红线文案断言**：检查输出文本与 `report.md` 对应行必须包含「需重试」与「30000ms / 排空预算」，且绝对不包含「已发送」「已送达」「永久失败」（本仓库 `test_agent_bridge.py::test_09` 已将该断言自动化固化）；
3. **动作安全核验**：人工核查 `recommended_next_action` 是否明确禁止由 Agent 重复建批提交，并指明由服务端异步队列在下一个 15 秒周期自动重试。

---

## 第三部分：第 4 题 — 一页纸工程交付、运维安全与自查闭环（20 分）

### 4.1 输入/输出契约与运行时配置

- **输入契约**：CLI 默认读取 `agent_bridge/fixtures/fixtures.json`（可通过 `--fixtures` 指定），远程模式通过 `call_tool` 白名单入口接收符合第 2 题 3 个 JSON Schema 的受控请求对象。
- **输出契约**：确定性生成按 5 类 `category` 分组的 `report.md`（同步至根目录与 `agent_bridge/`）以及 4 类异常隔离日志 `errors.log`（每行 `[ERROR_TYPE] ref=<id> | code=<code> | detail=<脱敏说明>`）；零动态时间戳，确保幂等复现。
- **运行时配置项（全环境变量注入，代码库零硬编码）**：

| 配置项 | 必填性 | 校验与安全约束 |
| :--- | :---: | :--- |
| `AGENT_BRIDGE_TRANSPORT` | 可选（默认 `mock`） | 仅允许 `mock` 或 `https` |
| `AGENT_BRIDGE_BASE_URL` | `https` 模式必填 | 经 `urlparse` 强校验 `scheme == "https"` 且 `netloc` 非空，拒绝明文 `http://` |
| `AGENT_BRIDGE_GATEWAY_TOKEN` | `https` 模式必填 | 运行时临时注入的最小权限短期网关令牌，严禁落盘 `.env` 或提交 Git |
| `AGENT_BRIDGE_TIMEOUT_MS` | 可选（默认 `5000`） | 单次上游网关调用超时预算（毫秒） |

### 4.2 失败重试与人工升级判定矩阵

| 失败/阻塞类型 | 是否可自动重试 | 重试/处理触发方 | 人工升级条件 |
| :--- | :---: | :--- | :--- |
| **`HTTP 429` 配额预检限流** | 是（按 `Retry-After`） | **调用侧 / 编排层（如 n8n Wait 节点）** | 连续退避重试 3 次仍返回 `429`，升级排查同账号异常并发或申请提额 |
| **`failed / drain_budget_exceeded`** | 是（自动下轮认领） | **平台服务端异步投递 Worker（每 15s 最多认领 5 条、预算 30000ms）** | 严禁 Agent 重发批次；同一批记录连续 3 个周期仍超预算时升级人工排查队列积压 |
| **`MISSING_FIELD` / `JSON_PARSE_ERROR`** | 否（单条隔离） | 不中断批处理，单条记入 `errors.log` | 人工核查上游接口契约变更或脏数据来源 |
| **`HTTP 401 / 403` / 禁参 / 编辑关闭** | 否（立即阻断） | 直接归入 `越权拒绝` | 立刻升级给品牌归属人核验权限或安全审计异常调用 |

### 4.3 Claude Code 与 n8n 接入骨架（纯结构定义，零硬编码凭据）

#### A. Claude Code（MCP Server + Skill 约束骨架）

```json
{
  "mcpServers": {
    "brand-creator-bridge": {
      "command": "python3",
      "args": ["-B", "<mcp_stdio_wrapper.py>", "--bridge", "agent_bridge/agent_bridge.py"],
      "env": {
        "AGENT_BRIDGE_TRANSPORT": "https",
        "AGENT_BRIDGE_BASE_URL": "${PLATFORM_GATEWAY_HTTPS_URL}",
        "AGENT_BRIDGE_GATEWAY_TOKEN": "${EPHEMERAL_SCOPED_TOKEN}"
      }
    }
  }
}
```
> **Skill 边界声明（`SKILL.md` 摘要）**：`allowed_tools: [screen_creators, plan_invite_batch, draft_negotiation]`；禁止直接调用任何写接口或读取本地 `.env`；若返回 `category=需人确认`，必须停止执行并向用户展示草稿单号与审批链接。

#### B. n8n 工作流骨架（HTTP 节点 + 错误分流）

```yaml
workflow: brand_creator_agent_bridge
nodes:
  - id: invoke_gateway
    type: n8n-nodes-base.httpRequest
    parameters:
      method: POST
      url: "={{ $env.AGENT_BRIDGE_BASE_URL }}/v1/agent-tools/{{ $json.toolName }}"
      authentication: genericCredentialType   # 绑定 n8n Credentials Vault，不在 workflow JSON 存密钥
      continueOnFail: true                    # 捕获 4xx/429 进入错误分流而非静默丢弃
  - id: route_status
    type: n8n-nodes-base.switch
    rules:
      - condition: "{{ $json.statusCode === 429 }}"
        output: wait_retry_after              # -> Wait(seconds = headers['retry-after'] || 60) -> 重试(上限3次)
      - condition: "{{ [401, 403].includes($json.statusCode) }}"
        output: block_and_alert_security      # -> 剥离响应正文 -> 记 errors.log -> 归入「越权拒绝」并通知管理员
      - condition: "{{ $json.body.category === '需人确认' }}"
        output: human_approval_gate           # -> 发送飞书/Slack 审批卡片，挂起等待品牌归属人 Web 后台确认
      - condition: "{{ $json.body.category === '可推进' }}"
        output: append_report                 # -> 汇总结构化报告
```

### 4.4 安全与重试核心机制阐释

1. **为什么 Agent 侧绝不能保存会话凭据或服务端密钥？**
   - **防提示词注入越权**：Agent 上下文混杂外部达人资料与用户输入，一旦遭受间接提示词注入，持有会话 Cookie 或全权密钥将导致直接外泄或静默执行发信、确认订单、扣费等不可逆写操作；
   - **防跨租户混淆代理人（Confused Deputy）**：平台要求品牌身份、资源归属、收件邮箱与积分余额均以服务端为准；凭据留在服务端受控网关并仅向 Agent 颁发最小权限短期令牌，才能在网关层强制执行归属校验、路由白名单与随时吊销。
2. **`429` 退避与 `drain_budget_exceeded` 重试分别由谁触发？**
   - **`429` 退避由调用侧/编排层触发**：因为 `429` 在配额预检阶段即已拦截（未发上游请求、未落库、未扣积分），服务端不会替调用方自动重试，必须由调用方读取 `Retry-After` 退避后重新发起（或复用幂等键重放）。
   - **`drain_budget_exceeded` 重试由服务端异步投递 Worker 触发**：因为邀请已先落库再入队，只是单轮 30000ms 排空预算到期未发完，服务端会在下一轮（每 15 秒最多认领 5 条）自动重新认领投递；**调用侧与 Agent 绝不能重复提交邀请批次**，以免造成混淆或无效请求，仅需只读复查终态。

### 4.5 必须由人确认的动作清单及依据

| 必经人工确认动作 | 规则依据 |
| :--- | :--- |
| 1. 确认邀请批次计划并触发「落库入队发信」 | 规则 2：先落库再入队、服务端解析邮箱、对外发送邮件具不可逆外部影响 |
| 2. 提交议价写操作（还价 / 接受 / 拒绝） | 规则 3：明确为写操作，需品牌归属校验、`threadVersion`、`idempotencyKey` 与编辑开关检查 |
| 3. 最终报价确认（生成合作订单） | 规则 3：报价确认后才正式生成合作订单，具履约与财务承诺 |
| 4. 全部交付追踪写操作（登记视频、改成本/标签、隐藏、刷新、加标签） | 规则 4：均写库并需归属人校验 |
| 5. 处理 `duplicate_email` 共用邮箱核验与多轮 `drain_budget_exceeded` 队列人工介入 | 规则 2：避免误重发或遗漏投递积压 |

### 4.6 真实自查记录（6 项实测）与自查自修闭环

#### A. 6 项真实运行自查记录（执行环境：`Python 3.14.4`）

| 序号 | 自查项 | 实际执行命令 | 真实输出与核验结论 |
| :---: | :--- | :--- | :--- |
| **1** | 全部单元测试通过 | `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v agent_bridge/test_agent_bridge.py` | 输出 `Ran 12 tests in 0.008s / OK`，12/12 全部通过。 |
| **2** | 双跑幂等确定性 | 连续两次运行 `agent_bridge/agent_bridge.py` 输出至临时文件并执行 `diff -u` 与 `sha256sum` | `DIFF_IDENTICAL=OK`；两次 `report.md` SHA-256 均为 `1e9f9497dec64b2766400fa7e47bdee605526fb5b60d5abece22b21d1841bfc0`。 |
| **3** | 根目录与子目录输出同步 | `cmp -s report.md agent_bridge/report.md && cmp -s errors.log agent_bridge/errors.log` | `ROOT_SYNC=OK`；两处 `errors.log` SHA-256 均为 `1579ec507dae1068d0ec1670b52f3f373fdfc53253d6985fff3deaf6caec9286`。 |
| **4** | 零邮箱/零凭据/零原始报错体泄露 | Python 正则与敏感标记扫描 `report.md`、`errors.log` 与 `agent_bridge.py` | `emails_in_report: 0`、`emails_in_errors: 0`、`secrets_in_code: 0`、`raw_markers_leaked: []`（`redis_bucket`/`QuotaGuard.go`/`db_table`/`brand_secret_77` 均未泄露）。 |
| **5** | 状态文案红线核查 | Python 逐行断言 `report.md` 中 `skipped`/`duplicate` 与 `drain_budget_exceeded` 行 | `bad_sent_count: 0`（无任何跳过/重复行出现「已发送」）；`drain_lines_has_retry: True (count: 1)` 且无「永久失败」。 |
| **6** | 4 类异常单条隔离核验 | 统计 `errors.log` 行数与错误前缀集合，并核对 CLI 完成计数 | `report_items=15, isolated_errors=5`，涵盖全部 4 类 `['HTTP_401_403', 'HTTP_429', 'JSON_PARSE_ERROR', 'MISSING_FIELD']`，批处理未中断。 |

#### B. 真实自查自修闭环（Git 基线 `93b897e` → 修复提交 `4280055`）

- **现象**：在基线提交 `93b897e` 后编写 12 项对抗性单测运行 `python3 -m unittest -v agent_bridge/test_agent_bridge.py`，先暴露测试模块导入与同名目录冲突（`AttributeError: module 'agent_bridge' has no attribute 'load_fixtures_file'`）；修复导入后，真实暴露初版 `agent_bridge.py` 的 **9 处断言失败（4 类核心逻辑缺陷）**：
  1. `test_02` 失败：`filter_creators` 放行了 `followers=True`、`avgViews=False` 与负数粉丝；
  2. `test_06` 6 个子用例失败：`check_negotiation_items` 放行了 `proposedPrice` 为 `True`/`False`/`NaN`/`Inf`/`'nan'`/`'inf'`；
  3. `test_08` 失败：`screen_creators` 收到本地越权参数 `creditBalance` 时被误记为 `HTTP_401_403` 写入 `errors.log`；
  4. `test_11` 失败：`invite_batch_tasks` 引用不存在项目 `project_not_found` 时被静默丢弃无报告输出。
- **排查**：逐行核查 `agent_bridge.py` 发现：① Python 中 `bool` 是 `int` 子类，直接 `int(val)`/`float(val)` 会将 `True`/`False` 转为 `1`/`0`，且 `float('nan') < 0` 与 `float('inf') < 0` 均为 `False`；② `run_workflow` 第 1110 行存在笔误 `err_type = "HTTP_401_403" if exc.status_code in (401, 403) else "HTTP_401_403"`，导致本地参数拦截误写入上游鉴权日志；③ `_https_transport` 仅用 `.startswith("https://")` 未校验主机名（如 `https:///only-path`）；④ `run_workflow` 未处理 `b_status == "project_not_found"` 分支。
- **结论**：须在解析层显式拦截 `bool` 与非有限/负数数值、统一 `HTTP_401_403` 记账条件、改用 `urlparse` 校验主机名并显式上报 `PROJECT_NOT_FOUND`。
- **修改（提交 `4280055`）**：新增 `_parse_non_negative_int` 与 `_parse_non_negative_finite_float` 严格解析器；修复 `screen_creators` 仅在 `exc.status_code in (401, 403)` 时记录 `HTTP_401_403`；`_https_transport` 改用 `urllib.parse.urlparse` 校验 `scheme == "https" and bool(netloc)`；`run_workflow` 补齐 `project_not_found` 归入 `需补信息` 分支；测试入口改用 `importlib.util.spec_from_file_location` 兼容所有执行目录。
- **验证**：重新运行 `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v agent_bridge/test_agent_bridge.py` 与直接脚本运行均输出 `Ran 12 tests ... OK`，并复测 CLI 双跑 `diff` 为空、双目录 `cmp` 一致。

### 4.7 应急同步消息（上线当天大量 `drain_budget_exceeded` 误报「永久失败」）

> **【P1 告警同步】Agent 邀请状态误报处置进展（今日 14:20）**
>
> **负责人好：** 今日 14:05 监控发现线上 Agent 报告将大批 `failed/drain_budget_exceeded` 误报为「永久失败」。
> **当前判断**：**未发生数据丢失或投递链路中断**。该状态代表邀约已落库入队，仅因单轮 30000ms 排空预算到期暂停，后台异步 Worker 每 15s 仍在自动认领重试；当前核心风险是误报文案诱导品牌方手动重复建批或误以为邀约失效。
> **处置方案与时间点**：
> 1. **14:35 前（止血热修）**：上线 `agent_bridge` 文案与分类热修，将 `drain_budget_exceeded` 统一映射为 `需人确认`（`retryable=true`），明确提示「未投递、服务端下轮自动重试、切勿重复提交」，并补齐 CI 红线断言；
> 2. **14:50 前（队列排查与更正通知）**：联同后端核查近 30 分钟异步投递队列积压与耗时分布，同时向已看到误报的品牌方推送更正通知并附最新只读状态回查结果；
> 3. **16:00 前（复盘）**：同步最终投递完成率及根因复盘，下一步进展将于 **14:50** 准时更新。

---

## 第四部分：加分题 — 产品与业务落地方案（1 页纸篇幅）

### 1. 用户与场景

- **目标用户**：跨境与消费品品牌方的 **Influencer Marketing（媒介/BD）运营与投放经理**（单人常同时推进 3–5 个营销活动、并行触达数百位 TikTok/IG 达人并维护数十条议价线程）。
- **核心痛点**：① 传统筛选后台条件组合繁琐，运营需反复切换筛选、剔除无联系方式达人、手动交叉比对历史已邀与共用 MCN 邮箱，单批 200 人筹备耗时 1–2 小时；② 异步发信状态（`queued`、`skipped`、`duplicate`、`drain_budget_exceeded`）与多轮报价线程分散在多个页面，运营难以一眼分辨「哪些能推进、哪些缺资料、哪些卡在权限或重试」，极易误判漏跟或重复建批。
- **为何适合 Agent 而非传统后台或纯人工**：传统后台擅长确定性单点 CRUD，但难以将「自然语言活动需求 → 达人多维筛选 → 批次去重预检 → 异常原因归因与草稿准备」串成一次意图闭环；纯人工则在高并发批量校验与跨线程对齐上既耗时又易出错。**受控 Agent 充当「只读分析 + 预检起草副驾驶」**，把重复核对压缩到秒级，把有外部后果的最终拍板留给运营本人。

### 2. V1 范围与优先级取舍

| 优先级 | V1 范围（做什么） | 排序与取舍理由 |
| :---: | :--- | :--- |
| **P0** | **只读达人筛选 + 投递/订单状态结构化解读** | 零写操作风险、最高频痛点；先建立「证据可溯源、状态绝不瞎猜」的用户信任基线。 |
| **P1** | **批量邀请 Dry-Run 计划预检（`plan_invite_batch`）** | 直接解决 200 有效邮箱截断、过期项目、重复达人/共用邮箱核对等最耗时的机械劳动，人工一键审批即可入队。 |
| **P2** | **议价交付物对齐校验与草稿起草（`draft_negotiation`）** | 降低因 `deliverables` 数量不对齐或编辑锁导致的无效往返，同时守住人工定标红线。 |
| **明确不做（V1 排除）** | **自动发信入队、自动提交议价/确认成单、任何交付追踪写操作、自定义收件邮箱、自动跨配额重试** | 均涉及不可逆外部通信、财务履约或租户权限边界；在信任与审批闭环跑通前开放，一次误发或错价即可彻底摧毁品牌方信任。 |

### 3. 成功指标与小范围验证方式

- **效率指标 — 单批次邀约筹备中位耗时下降 ≥ 50%**：从「拿到 Campaign Brief 到提交合规 200 人审批清单」的耗时，通过工作流起止埋点对比（接入前基线 vs Agent 接入后）。
- **质量与信任指标 — 计划/草稿首次人工采纳率 ≥ 75%，且严重越权/状态误报率 = 0%**：统计运营在 Web 审批页直接采纳（无需大改）Agent 产出的邀请计划与议价草稿的比例，叠加 100% 自动化审计告警检测越权与状态误报。
- **小范围试点验证方案**：挑选 **5 名高频媒介运营（覆盖美妆与 3C 两个类目）进行 2 周灰度试点**——第 1 周仅开 Shadow 只读对比与埋点，核验筛选排序和状态解读与资深运营人工判断的一致率；第 2 周开放计划/草稿审批回跳，结合每周 15 分钟定性访谈定位「被运营修改最多的字段」并迭代 Prompt 与 Schema。

### 4. 主要产品/信任风险与应对思路

1. **状态幻觉导致信任崩塌（最大信任风险）**：例如将 `queued` 说成「已送达」、将 `skipped/duplicate` 说成「已发送」、或将 `drain_budget_exceeded` 误报「永久失败」，会直接引发重复骚扰达人或漏跟单。
   - **应对**：工程层在桥接器中用**确定性规则代码（而非自由生成文本）**产出状态标签与 `evidence`；在 CI/回归测试中固化文案红线断言；UI 层将「未发信 / 待投递 / 需重试」以强对比状态徽章与证据编号绑定展示，让用户可一键点回原始服务端记录核验。
2. **高频调用触发 `429` 配额消耗与「黑盒失控感」（核心产品与成本风险）**：运营连续自然语言追问可能瞬间打满「并发 3 / 60s 30 次」配额或消耗过多付费查询积分，引发成本焦虑。
   - **应对**：在工具编排层对相同查询条件做只读结果缓存与单用户并发限流（≤3）；发起付费筛选前在 UI 明确提示预计影响范围；触发 `429` 时清晰展示「未扣积分 + 剩余冷却秒数（`Retry-After`）」，避免用户盲目反复点击重试。
