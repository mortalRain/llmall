# 同城生活电商平台 · llmall + AI

![Java 11](https://img.shields.io/badge/Java-11-007396)
![Spring Boot 2.7](https://img.shields.io/badge/Spring%20Boot-2.7-6DB33F)
![Vue 3](https://img.shields.io/badge/Vue-3-42B883)
![Python](https://img.shields.io/badge/Python-Agent-3776AB)
![LangGraph](https://img.shields.io/badge/LangGraph-Workflow-176B65)
![DeepSeek](https://img.shields.io/badge/DeepSeek-LLM-4D6BFE)
[![CI](https://github.com/mortalRain/llmall/actions/workflows/verify.yml/badge.svg)](https://github.com/mortalRain/llmall/actions/workflows/verify.yml)

基于 Spring Cloud Alibaba 的同城生活电商平台，覆盖从门店浏览到到店核销的消费链路，并集成基于 LangGraph 与 DeepSeek 的商家 AI 经营助手。

- **电商链路** · 商品、购物车、订单、余额支付、优惠券和员工核销按业务域拆分。
- **商家 Copilot** · 用对话对比门店经营，追问差异，生成并修改营销方案，再交由门店 OWNER 审批。
- **工程验证** · 在明确的测试边界内验证重复扣款防护、消息幂等、实时模型接线与会话恢复。

[项目全景](#项目全景) · [核心业务](#核心业务) · [AI 商家 Copilot](#ai-商家-copilot) · [系统架构](#系统架构)

[技术栈与工程亮点](#技术栈与工程亮点) · [关键实测](#关键实测) · [快速开始](#快速开始) · [文档导航](#文档导航)

## 项目全景

| 子系统 | 谁在使用 | 典型路径 |
| --- | --- | --- |
| 同城生活电商 | 顾客、门店员工 | 浏览门店和商品 → 加购、下单及支付 → 领券或到店核销 → 评价与互动 |
| AI 商家 Copilot | 有门店权限的商家、门店 OWNER | 对话分析 → 多门店对比与连续追问 → 营销草案与调整 → 人工审批 → 隔离发布和观察性复盘 |

![商城商品列表](docs/images/frontend-mall.png)

<details>
<summary>查看更多真实业务界面</summary>

| 购物车 | 订单 |
| --- | --- |
| ![购物车](docs/images/frontend-cart.png) | ![订单列表](docs/images/frontend-orders.png) |

[登录](docs/images/frontend-login.png) · [门店列表](docs/images/frontend-shops.png) · [门店评价](docs/images/review-author.png) · [发布评价](docs/images/review-form.png) · [移动端商城](docs/images/mobile-mall.png) · [移动端门店](docs/images/mobile-shop.png)

</details>

## 核心业务

| 业务域 | 主要能力 |
| --- | --- |
| 用户 | 登录、地址、余额、支付口令、积分和签到 |
| 门店 | 门店详情、收藏、访问统计、热度榜和附近门店 |
| 商品 | 商品及团购套餐、分类、库存变更记录 |
| 购物车 | 加购、数量修改、勾选结算、多商品下单 |
| 交易 | 实物及团购订单、状态流转、到店核销、取消与退款协同 |
| 支付 | 申请支付单、余额扣退、回调、异常恢复与对账 |
| 优惠券 | 领券、付费购券、秒杀限量发放、订单用券、退款退券 |
| 内容 | 评价、笔记、评论、点赞、关注和 Feed |
| 搜索 | 门店检索、热词、搜索建议和搜索历史，支持 MySQL 读模型回落 |
| 员工管理（门店域） | OWNER / MANAGER / STAFF 分级管理，同店员工核销和最后一位 OWNER 保护 |

顾客在订单里出示核销码，员工在核销台操作。交易服务在核销前向门店服务核对员工关系，非本店员工或权限查询失败时拒绝核销。[核销权限](docs/核销权限-门店员工.md) · [员工角色与管理](docs/员工角色与员工管理.md)

<details>
<summary>交易状态、用券与员工权限</summary>

- 交易服务用状态条件更新约束并发迁移。团购券订单支付成功后进入待核销状态，完成核销后保留终态；取消和退款按相应业务条件处理。
- 单门店订单按门店和活动条件筛选优惠券；多门店结算仅展示通用券。付费购券和订单余额支付各自记录支付与退款证据。
- OWNER 可管理门店成员及角色，MANAGER 的管理权限不包含授予或撤销 OWNER。STAFF 使用核销台。系统禁止删除或降级最后一位 OWNER。

[商城与多门店结算](docs/商城-购物车-收藏与评价.md) · [订单输入约束](docs/order-input-boundaries.md) · [付费券可靠性](docs/voucher-purchase-reliability.md)

</details>

## AI 商家 Copilot

商家从工作台进入聊天页面，选择有权限的门店即可用自然语言询问经营情况。用户可以围绕同一份经营报告继续追问，转入营销草案，再直接修改预算或优惠金额。

| 对话步骤 | 示例 |
| --- | --- |
| 经营分析 | 「请分析三家门店的经营差异」 |
| 连续追问 | 「为什么这些门店的问题不同？」 |
| 方案生成 | 「为 708 门店拟定提高核销率的营销方案」 |
| 方案调整 | 「预算从 200 元改到 150 元，单券优惠改成 0.80 元」 |

示例来自合成门店验证。核销建议引用经过核验的核销指标。只有领券数据时，助手可以建议后续观察核销，页面不会把领券数展示为核销数。

**模型负责理解与建议，Java 负责业务事实与规则，OWNER 负责最终人工决策。**

- **DeepSeek** 通过已有开发 Adapter 参与经营分析、追问和营销方案建议。确定性路由识别确认、审批等业务动作，模型结果必须匹配已授权的证据引用和结构约束。
- **LangGraph** 管理任务阶段、提案版本和审批中断。会话、任务和 Thread 关联保存，Checkpoint 持久化后可重新加载历史上下文并从中断点恢复。
- **Java** 负责从门店、交易、优惠和评价服务读取证据，校验预算、发券量、提案版本和当前门店权限。模型无权直接写业务数据、批准提案或发布活动。
- **OWNER** 在产品页面确认审批，Java 重新验证角色与提案绑定。隔离验证中的审批会明确标注为模拟审批，发布入口还需要 Java 开启隔离环境权限。

### Agent 工作流

~~~mermaid
flowchart TD
    UI["Vue 3 对话界面"] --> GW["Gateway"]
    GW --> API["Java Copilot API"]
    API --> GRAPH["Python LangGraph"]
    GRAPH --> TOOLS["Java 业务工具"]
    TOOLS --> DATA["授权经营数据与证据核验"]
    DATA --> LLM["DeepSeek 分析与方案生成"]
    LLM --> VALIDATE["结构化输出与证据校验"]
    VALIDATE --> RULES["Java 预算、提案版本及权限校验"]
    RULES --> APPROVE["OWNER 人工审批"]
    APPROVE --> RESUME["Java 重新校验并恢复任务"]
    RESUME --> REVIEW["隔离发布与观察性复盘"]
    GRAPH --> CP[("PostgreSQL Checkpoint")]
    APPROVE -. "审批中断" .-> CP
    CP -. "加载状态与恢复" .-> RESUME
~~~

隔离发布复用 Java 活动券及交易链路。复盘按活动记录领券、关联订单、确认支付、核销、退款和退券，反映观察到的事实。经营增量与营销因果效果需要独立验证。

### 业务状态如何衔接

| 阶段 | 系统依据 |
| --- | --- |
| 分析与追问 | Java 返回当前门店范围内的经营报告和证据 ID。模型观察值须与原指标一致，未核验的数据按缺失处理 |
| 草案与调整 | 修订归属于原任务，保留上下文及前一版条款。Java 以预算、单券优惠和发放数量重新计算成本 |
| 确认与审批 | 确认动作绑定草案版本，审批绑定提案 ID、版本和内容哈希。对话文本不会触发 OWNER 批准 |
| 恢复与复盘 | 恢复时再查角色和提案状态。活动观察值来自领券记录及关联交易，用于复盘已发生的现象 |

**代码入口** · [Vue 对话页](frontend/src/views/MerchantCopilot.vue) · [Java Copilot API](llmall-shop-service/src/main/java/com/llmall/shop/merchant/MerchantCopilotApi.java) · [LangGraph](llmall-ai-agent/merchant_slice/merchant_copilot.py) · [实时开发入口](scripts/next57_live_adapter.py) · [活动复盘](llmall-ai-agent/merchant_slice/campaign_evaluation.py)

## 系统架构

![llmall 微服务分层架构](docs/diagrams/01-architecture.png)

### 服务与数据归属

一个 Gateway 对接客户端，后端划分为九个 Java 业务域。各域维护自己的业务库。同步调用使用 `llmall-api` 中的 Feign 契约，交易后的积分、内容热度等异步处理使用 RabbitMQ。

| 运行单元 | 端口 | 数据归属 |
| --- | --- | --- |
| `llmall-gateway` | 8080 | 路由和接入鉴权 |
| `llmall-user-service` | 8084 | `llmall-user` |
| `llmall-shop-service` | 8087 | `llmall-shop` |
| `llmall-item-service` | 8081 | `llmall-item` |
| `llmall-cart-service` | 8082 | `llmall-cart` |
| `llmall-trade-service` | 8085 | `llmall-trade` |
| `llmall-pay-service` | 8086 | `llmall-pay` |
| `llmall-promotion-service` | 8088 | `llmall-promotion` |
| `llmall-content-service` | 8089 | `llmall-content` |
| `llmall-search-service` | 8093 | `llmall-search` 与 Elasticsearch 索引 |

MySQL 存放领域业务数据，Redis 支撑缓存、排行榜和领取预扣减，Elasticsearch 提供门店检索。Nacos 管理配置与服务发现。

Python Agent 作为商家经营工作流与 Java 协作，使用 PostgreSQL 保存任务相关状态与 Checkpoint。它通过经过授权的 Java 业务工具取得事实。订单、支付、券和核销继续由现有 Java 领域服务执行。

部署时，Docker 网络承载服务间访问，应用使用容器名定位中间件。Gateway 是应用的对外接入点，运维和监控端口按部署场景管理。本地演示脚本依次准备中间件、演示数据库、Nacos 路由和搜索索引，然后启动应用并执行冒烟。

[架构设计](docs/架构设计.md) · [服务依赖图](docs/diagrams/08-service-dependency.png) · [部署拓扑](docs/diagrams/06-deploy-topology.png) · [容器启动流程](docs/diagrams/10-deploy-flow.png)

### 本地运行形态

| 形态 | 适用场景 | 入口 |
| --- | --- | --- |
| Docker 中间件 + IDE 运行服务 | 日常开发和单服务调试 | [轻量中间件编排](docker/docker-compose-infra-lite.yml) |
| Docker 容器化应用 | 完整演示和部署联调 | [应用编排](deploy/docker-compose-apps.yml) |
| 监控与故障演练 | 核对 HTTP、JVM 及支付、鉴权等业务指标 | [监控配置与演练方式](docs/可观测性-看板与告警.md) |

Gateway 使用 8080，Sentinel 控制台如需运行应单独指定 8090。数据初始化和 Nacos 导入顺序见 [SQL 初始化](sql/merged/README.md) · [Nacos 配置入口](nacos-config/README.md)。

## 技术栈与工程亮点

| 分类 | 技术 |
| --- | --- |
| 后端 | Java 11、Spring Boot 2.7、Spring Cloud Alibaba、OpenFeign |
| 前端 | Vue 3、TypeScript、Vite、Pinia、Element Plus |
| AI | Python、LangGraph、LangChain、DeepSeek |
| 数据 | MySQL、Redis、Elasticsearch；PostgreSQL 用于 Agent 状态持久化 |
| 消息 | RabbitMQ |
| 部署与监控 | Docker Compose、Prometheus、Grafana |

| 工程能力 | 实现 |
| --- | --- |
| 支付幂等与资金安全 | 用支付尝试记录和业务幂等键关联扣款及回调。扣款结果未知时保留状态，优先查证并对账，避免盲目重复扣款。[支付可靠性](docs/payment-reliability.md) |
| MQ 消息可靠性 | 业务写入与本地消息表同事务提交，确认失败时由重试和扫描补偿。消费记录和业务唯一键处理重复投递。[MQ 可靠性](docs/通用MQ可靠性-20261030.md) |
| Redis 缓存治理 | 门店详情覆盖穿透、热点重建和过期抖动，配合回源与失效保护。[缓存可靠性](docs/shop-detail-cache-reliability.md) |
| 统一身份与角色权限 | Gateway 清除客户端身份头，服务端对核销、员工管理和 OWNER 操作做门店级校验。[鉴权时序](docs/diagrams/02-auth-sequence.png) |
| 受约束的 Agent | Python 校验模型结构与经营证据，Java 按业务规则校验，LangGraph 保存 Checkpoint 并等待 OWNER 决策。[AI 架构](docs/next56/ARCHITECTURE.md) |

补充阅读 · [支付一致性时序](docs/diagrams/03-pay-consistency.png) · [订单状态机](docs/diagrams/05-order-state.png) · [评价与门店排序](docs/diagrams/04-review-ranking.png) · [工程验证闸门](gates/README.md) · [Prometheus / Grafana 看板](docs/可观测性-看板与告警.md)

<details>
<summary>可靠性链路的设计细节</summary>

- **支付回调与消息** · 不同领域各自提交本地事务。订单状态更新、积分消费和重试均关联业务标识，通过条件更新和唯一键保护重复执行。
- **检索与缓存** · 检索支持 Elasticsearch 优先与 MySQL 读模型回落。重复或乱序的投影事件通过版本约束处理。门店详情则使用独立的缓存失效与回源策略。
- **前端会话** · Vue 在并发 401 时复用刷新流程，对订单等长整型 ID 使用安全解析，避免 Java Long 在浏览器中丢失精度。
- **验证与观察** · 自动化闸门检查数据字典、配置、事务和服务依赖等契约。Prometheus 采集系统与业务指标，Grafana 用于观察鉴权降级、扣款未知和搜索回落等情况。

[检索事件顺序](docs/search-event-ordering.md) · [注释规范](docs/注释规范.md) · [规范验收](docs/注释验收清单-2026-10-15.md) · [历史闸门流水线](docs/diagrams/07-gate-pipeline.png)

</details>

## 关键实测

以下为项目在隔离环境或专项测试中的验证结果。

| 验证项 | 观察结果 | 证据 |
| --- | --- | --- |
| 隔离交易闭环 | 经真实 Gateway 和 Java 服务完成领券、下单、余额支付及到店核销；另一合成交易验证退款和退券 | [隔离交易说明](docs/next56/DEMO.md) |
| 并发防重复扣款 | 对同一支付单发起 100 个并发请求，重复验证三轮，每轮均只有一次成功扣款和一条扣款流水 | [HTTP / MySQL 组件验证](docs/pay100-component-verification.md) |
| MQ 重复投递 | 对同一订单支付事件重复投递，验证积分只增加一次、积分流水仅一条 | [积分消费幂等演练](docs/internal/M5-进展与验收-亮点B可靠消息.md) |
| DeepSeek 实时接线 | 最终开发验收发出 8 次请求，7 次通过校验，1 次因结构不合法被拦截，0 次超时 | [请求与校验代码](scripts/next57_live_adapter.py) |
| 多轮与状态恢复 | 同一产品会话首轮使用 Java 核验的报告，随后追问、生成草案和修订连续 3 轮调用实时模型。隔离回归验证重载后的模拟审批状态、发布门禁及越权拒绝 | [产品浏览器验证](scripts/closeout_browser.cjs) · [角色回归探针](scripts/closeout_probe.py) |

实时模型测试仅使用 707、708、709 合成门店。实时回归与审批展示回归分开执行，后者使用回放，验证权限和页面状态；模型结果和审批记录因此可以分别核对。并发扣款测试采用单 JVM 的 HTTP/MySQL 组件环境，服务间调用使用测试适配器。更完整的测试口径见 [基准测试](benchmark/README.md) 和 [验证证据索引](docs/简历专项证据索引-2026-10-29.md)。

<details>
<summary>浏览器和可观测性验证入口</summary>

浏览器脚本覆盖商城加购、门店收藏与评价、多门店用券约束及非员工核销拒绝。移动端检查包含商城和门店页面，截图随仓库保留。

~~~bash
cd frontend
npm run test:e2e
npm run test:mobile
~~~

这些检查需要已启动的网关和对应的演示数据。监控演练可查看 [鉴权降级看板](docs/images/auth-degrade-grafana.png) 与 [告警状态](docs/images/auth-degrade-alerts.png)，历史闸门结果见 [运行截图](docs/images/gates-green.png) 和 [验证规则](gates/README.md)。

</details>

## 快速开始

### 1. 启动 Java 服务与中间件

准备 Docker（含 Compose v2）、JDK 11、Maven 和 PowerShell。克隆仓库后，在仓库根目录执行：

~~~powershell
pwsh -File demo.ps1
~~~

脚本构建镜像、初始化演示库、导入配置并启动服务。默认启动完整演示配置，网关入口为 `http://localhost:8080`。本地运行检查：

~~~powershell
curl.exe http://localhost:8080/actuator/health
~~~

停止演示可用 `pwsh -File demo.ps1 -Down`。本机中间件加 IDE、低内存配置和镜像重建步骤见 [部署说明](deploy/部署说明.md) · [容器重建注意事项](deploy/容器重建注意事项.md) · [ES 与 Seata 环境](docker/ES与Seata环境说明.md)。

### 2. 启动前端

使用 Node.js 20.19+（推荐 22.x）及 npm。前端开发服务器默认代理 `/api` 至本机网关。

~~~bash
cd frontend
npm ci
npm run dev
~~~

访问 `http://localhost:5173`。网关地址可通过 `LLMALL_API_TARGET` 覆盖，详见 [前端开发说明](frontend/README.md)。

### 3. 配置与演示边界

- `demo.ps1` 参考 [部署变量示例](deploy/.env.example) 生成本地配置。真实凭据和 JWT 私钥只存放在本机，对外部署前替换所有演示凭据。参见 [部署说明](deploy/部署说明.md)。
- AI 工作台按 [隔离演示说明](docs/next56/DEMO.md) 配置。常规电商启动和隔离回放无需 DeepSeek 凭据，实时演示使用已有开发 Adapter 和私有配置。
- 压测与业务冒烟会写入订单、余额、库存等数据。请使用可丢弃的独立环境，执行清卷或重置前核对环境并保留证据。[测试数据安全](docs/test-data-safety.md)

## 文档导航

| 想了解 | 阅读入口 |
| --- | --- |
| 系统设计及面试追问 | [架构设计](docs/架构设计.md) · [设计决策问答](docs/设计决策问答.md) · [项目亮点索引](docs/项目亮点索引.md) |
| AI 设计、演示及评测 | [AI 架构](docs/next56/ARCHITECTURE.md) · [隔离演示](docs/next56/DEMO.md) · [早期独立模型评测](docs/next56/AI-EVALUATION.md) |
| 本地部署和前端开发 | [部署说明](deploy/部署说明.md) · [前端开发](frontend/README.md) · [商城与评价实现](docs/商城-购物车-收藏与评价.md) |
| 压测方法与一致性取舍 | [基准测试](benchmark/README.md) · [支付单耗时定位](docs/P-01-申请支付单耗时定位-2026-10-17.md) · [商品列表容量](docs/P-02-商品列表容量与建议阈值-2026-10-17.md) · [Seata AT 对照](docs/P-03-Seata-AT对照-2026-10-17.md) |
| 验证及维护 | [闸门说明](gates/README.md) · [已知偏差](docs/已知偏差台账-2026-10-15.md) · [可观测性演练](docs/可观测性-演练记录-2026-10-24.md) · [全部文档](docs/README.md) |

### 主要目录

| 位置 | 内容 |
| --- | --- |
| [frontend/](frontend/) | 顾客、员工和商家工作台的 Vue 页面 |
| [llmall-api/](llmall-api/) · [llmall-common/](llmall-common/) | Feign 接口及共享基础组件 |
| [llmall-ai-agent/](llmall-ai-agent/) | Python 工作流、证据合同与 Agent 运行组件 |
| [deploy/](deploy/) · [docker/](docker/) · [sql/](sql/) | 服务部署、中间件编排和数据库初始化脚本 |
| [docs/](docs/) · [benchmark/](benchmark/) · [gates/](gates/) | 技术文档、实测记录和验证闸门 |

## 许可

[MIT](LICENSE)。仓库自带的示例商品和经营数据用于本地演示。
