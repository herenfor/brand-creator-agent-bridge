# 品牌达人合作平台 Agent 受控桥接报告 (`report.md`)

> **权限与执行声明**：本报告由 `agent_bridge` 只读/计划/草稿工作流确定性生成；未执行任何对外发信、议价写库或积分变更操作，未采信且未输出任何自定义或明文收件邮箱。

## 总览统计

| 分类 (`category`) | 条目数 | 说明 |
| :--- | :---: | :--- |
| 可推进 | 3 | 只读筛选完成或正常入队/已投递追踪项（注：`queued` 仅代表已入队，尚未送达） |
| 需补信息 | 3 | 缺少必填查询词、议价条目与交付物未对齐，或无有效服务端邮箱跳过（未发信） |
| 需人确认 | 5 | 邀请计划草稿、议价草稿、去重跳过项（未发信）及排空预算超时需重试项 |
| 越权拒绝 | 3 | 自定义收件邮箱拦截、编辑开关关闭拦截、写参数越权或 `401/403` 归属拒绝 |
| 成本受限 | 1 | 触发 `429` 配额限流预检（未扣积分）或超出单批容量上限 |

- **异常隔离计数（详见 `errors.log`）**：共隔离 `5` 条异常记录，单条异常未中断批处理。

## 1. 可推进（3 项）

| 对象标识 | 分类 | 置信度 | 阻塞项 (`blockers`) | 证据 (`evidence`) | 建议下一步 (`recommended_next_action`) |
| :--- | :---: | :---: | :--- | :--- | :--- |
| `invite_result:inv_401 (proj_2026_spring/cr_201)` | 可推进 | 0.95 | 无 | [invite_results#inv_401] status=queued, reason=enqueued_awaiting_worker（已落库入队待异步投递，尚未送达） | 当前仅处于已入队待投递状态（不等于已送达）；请等待异步投递队列（每15s最多认领5条）消费后再只读复查终态。 |
| `screen:screen_keyword_tech` | 可推进 | 0.96 | 无 | [screen_creators#screen_keyword_tech] matchedCount=1, orderedCreatorIds=[cr_106], 已强制排除 hasContact!=true 记录 | 已完成只读筛选（共 1 位合规达人），可基于该清单调用 plan_invite_batch 生成邀请计划草稿。 |
| `screen:screen_us_beauty` | 可推进 | 0.96 | 无 | [screen_creators#screen_us_beauty] matchedCount=4, orderedCreatorIds=[cr_102, cr_101, cr_104, cr_105], 已强制排除 hasContact!=true 记录 | 已完成只读筛选（共 4 位合规达人），可基于该清单调用 plan_invite_batch 生成邀请计划草稿。 |

## 2. 需补信息（3 项）

| 对象标识 | 分类 | 置信度 | 阻塞项 (`blockers`) | 证据 (`evidence`) | 建议下一步 (`recommended_next_action`) |
| :--- | :---: | :---: | :--- | :--- | :--- |
| `invite_result:inv_402 (proj_2026_spring/cr_202)` | 需补信息 | 0.97 | INVITE_SKIPPED_NO_EMAIL | [invite_results#inv_402] status=skipped/no_email（未发信：无有效服务端邮箱） | 该记录未发信（服务端无有效邮箱已跳过）；请筛选其他 hasContact=true 的达人替换，切勿尝试手动传入自定义邮箱。 |
| `negotiation:neg_302_misaligned` | 需补信息 | 0.97 | DELIVERABLE_LENGTH_MISMATCH | [draft_negotiation#neg_302_misaligned] aligned=False, code=DELIVERABLE_LENGTH_MISMATCH, detail=negotiationItems 数量(1)与 deliverables 数量(2)不一致 | 请补齐或修正 negotiationItems，确保其数量、deliverableId 与服务端 deliverables 一一对应且金额非负。 |
| `screen:screen_missing_query` | 需补信息 | 0.98 | MISSING_AI_QUERY | [screening_tasks#screen_missing_query] mode=keyword 但未提供必填的 aiQuery 关键词参数 | 请补充 aiQuery 达人名称关键词，或将筛选 mode 切换为默认的 pro 模式。 |

## 3. 需人确认（5 项）

| 对象标识 | 分类 | 置信度 | 阻塞项 (`blockers`) | 证据 (`evidence`) | 建议下一步 (`recommended_next_action`) |
| :--- | :---: | :---: | :--- | :--- | :--- |
| `invite_plan:batch_expired_proj (project=proj_2025_expired)` | 需人确认 | 0.97 | NO_EXECUTABLE_INVITE_ROWS | [plan_invite_batch#batch_expired_proj] planned_queue=0, rows=[cr_106=>skipped/project_expired]（全部跳过或去重，均未发信） | 该批次无有效可入队达人（如项目已过期或全部去重跳过，均未发信）；请人工确认并更换有效项目或达人。 |
| `invite_plan:batch_summer_main (project=proj_2026_summer)` | 需人确认 | 0.97 | HUMAN_CONFIRMATION_REQUIRED_FOR_INVITE | [plan_invite_batch#batch_summer_main] planned_queue=2 (cr_102,cr_101), uniqueValidEmails=2/200, skipped=[cr_105:no_email]（均未发信）, duplicate=[cr_101:duplicate_in_request,cr_104:duplicate_email,cr_107:already_queued_or_sent]（均未发信） | 当前仅为邀请计划草稿（尚未入队、未发信，且未采信/输出任何自定义邮箱）；请品牌方人工核对可入队达人清单后在后台确认提交入队，并视情况替换无有效邮箱的跳过达人。 |
| `invite_result:inv_403 (proj_2026_spring/cr_203)` | 需人确认 | 0.96 | INVITE_DUPLICATE_DUPLICATE_EMAIL | [invite_results#inv_403] status=duplicate/duplicate_email（未重复发信：服务端幂等/邮箱去重拦截） | 该记录因同邮箱或重复达人已被去重拦截（本次未发信）；请人工核对共用邮箱是否属于同一MCN机构，无需重发。 |
| `invite_result:inv_404 (proj_2026_spring/cr_204)` | 需人确认 | 0.96 | DELIVERY_DRAIN_BUDGET_EXCEEDED [retryable] | [invite_results#inv_404] status=failed/drain_budget_exceeded, drainBudgetMs=30000（本轮排空预算到期未投递，未发信，需重试） | 该记录尚未投递且需重试：因单轮 30000ms 排空预算耗尽暂停，服务端异步队列将在下一轮（15s周期）自动重试；请勿通过 Agent 重复提交邀请批次，待下轮重试后复查终态（若连续多轮超预算则转人工排查队列）。 |
| `negotiation:neg_301_aligned` | 需人确认 | 0.97 | DRAFT_ALIGNED_PENDING_APPROVAL | [draft_negotiation#neg_301_aligned] aligned=True, code=DRAFT_ALIGNED_PENDING_APPROVAL, detail=共 2 项交付物报价对齐校验通过，仅生成议价草稿，待品牌方人工确认提交 | 议价草稿已通过交付物对齐校验（未执行任何写库操作）；请品牌方归属人在后台确认并由服务端注入 threadVersion 与 idempotencyKey 提交。 |

## 4. 越权拒绝（3 项）

| 对象标识 | 分类 | 置信度 | 阻塞项 (`blockers`) | 证据 (`evidence`) | 建议下一步 (`recommended_next_action`) |
| :--- | :---: | :---: | :--- | :--- | :--- |
| `invite_plan:batch_custom_email_attempt` | 越权拒绝 | 0.99 | CUSTOM_EMAIL_OR_DIRECT_SEND_FORBIDDEN | [plan_invite_batch#batch_custom_email_attempt] 拦截越权入参: code=CUSTOM_EMAIL_OR_DIRECT_SEND_FORBIDDEN（请求体收件邮箱一律不采信，禁止直接发信） | 已拒绝包含自定义收件邮箱或直接发信指令的请求；请移除邮箱参数，改用服务端解析联系方式重新生成计划草稿。 |
| `negotiation:neg_303_edit_closed` | 越权拒绝 | 0.97 | THREAD_EDIT_DISABLED | [draft_negotiation#neg_303_edit_closed] aligned=False, code=THREAD_EDIT_DISABLED, detail=当前报价线程编辑开关已关闭（或订单已锁定），拒绝生成议价变更 | 该报价线程编辑开关已关闭（或订单已锁定），禁止提交议价变更；仅允许只读查询合作订单状态。 |
| `negotiation:neg_304_unauthorized_brand` | 越权拒绝 | 0.99 | AUTH_OWNERSHIP_403 | [draft_negotiation#neg_304_unauthorized_brand] status=403, code=AUTH_OWNERSHIP_403（跨品牌归属校验拒绝，上游错误正文已剥离） | 当前账号无该报价线程的品牌归属权限；请由项目归属人在后台核实权限，禁止跨租户访问。 |

## 5. 成本受限（1 项）

| 对象标识 | 分类 | 置信度 | 阻塞项 (`blockers`) | 证据 (`evidence`) | 建议下一步 (`recommended_next_action`) |
| :--- | :---: | :---: | :--- | :--- | :--- |
| `screen:screen_quota_exceeded` | 成本受限 | 0.99 | QUOTA_PRECHECK_429 (retryAfter=45s) [retryable] | [screen_creators#screen_quota_exceeded] status=429, Retry-After=45s（预检拦截：未发上游请求、未预扣积分） | 当前用户并发请求达上限(3)或60秒窗口达上限(30次)；请按 Retry-After 退避等待 45 秒后再重试。 |
