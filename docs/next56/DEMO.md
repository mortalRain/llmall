# NEXT56 隔离演示

本演示使用专属 Docker Compose 项目、内部网络、合成 MySQL 和独立测试余额。当前验证从已封存的 WP53 黄金提案开始。夹具驱动运行现有 Java 业务校验并提供批准及 Dry Run 事件形状。领券、订单、余额支付、门店核销和订单退款均通过真实 Java 服务和 Gateway。

## 商家工作台演示顺序

1. 商家登录，进入「AI 门店经营分析」，选择三家获授权门店。
2. 输入「分析我管理的几家门店最近一周的经营情况，找出转化下降的门店，并给出差异化营销方案。」
3. 打开历史 WP53 三店经营报告和 WP55 六店差异化样本，依次展示计划、Java 证据、诊断和提案。展示当前真实 DeepSeek 评测，说明它是在独立评测入口运行。
4. 打开历史 H1 OWNER 审批与 Dry Run 记录。当前工作台截图显示新发布及复盘按钮，使用夹具 HTTP 回放。
5. 执行下方隔离交易脚本。第一个合成用户领券并下单、支付，由门店 OWNER 核销。第二个合成用户领同一活动模板的独立券实例、下单、支付、退款。退款后券状态回到可用，历史订单关联仍可追溯。
6. 展示复盘的 monitor → evaluate → finish 轨迹及六项证据。讨论观察到的交易数与尚待验证的经营增量。

当前产物覆盖真实交易和复盘。产品正常入口仍需用同一 Task 串演示步骤 1–6。

## 重放隔离交易

从分支根目录运行 PowerShell。使用本机 JDK、Maven、本地 Docker 镜像和一个空闲的内部 CIDR。命令使用唯一项目名。

~~~powershell
mvn -o -B -pl llmall-shop-service,llmall-trade-service,llmall-pay-service,llmall-promotion-service,llmall-user-service,llmall-item-service,llmall-gateway -am '-DskipTests' package
$project = 'llmall-next56-trade-local'
$compose = '../trade-local.private.json'
py -3.14 -B scripts/next56/compose_trade_fixture.py $compose --subnet 198.19.54.0/27
docker compose -p $project -f $compose up -d db redis mq nacos
$runner = (Resolve-Path scripts/next56).Path
docker run --rm --network ($project + '_isolated') --mount "type=bind,src=$runner,dst=/fixture,readonly" --entrypoint /opt/venv/bin/python llmall-agent-next48-worker:next48-20261126-6fa8bc51 -B /fixture/register_gateway_routes.py
docker compose -p $project -f $compose up -d user shop item trade pay promotion gateway
docker compose -p $project -f $compose logs --tail 12 gateway user shop item trade pay promotion
~~~

Java 服务启动之后运行。每次重放创建新的合成提案 ID 和券模板，旧券实例及历史订单仍可查看。

~~~powershell
& scripts/next56/run-trade.ps1 -ComposeFile $compose -Project $project -Evidence ../trade-local-evidence
docker compose -p $project -f $compose down -v
~~~

通过判据为两个不同用户获得不同的券实例和订单。核销订单终态 7，退款订单终态 5，退券状态 1。复盘数值为领取 2、订单 2、支付 2、核销 1、退款 1、退券 1。Compose 配置与临时 JKS 由启动器生成，保留在本地执行目录。

## 工作台配置

沿用 WP15 容器私网和 WP53 营销 API 配置，隔离 Shop 增加 llmall.merchant-agent.next56-isolated-campaign-enabled=true。Shop 数据源必须使用 mysql-fixture:3306/llmall-shop。对该隔离 MySQL 单独应用 sql/agent/next56/next56_campaign.sql，Shop 的数据库主体需要在同一个 MySQL 实例读门店角色及活动关联交易，并写入活动券模板与发行映射。Promotion 需要 llmall.promotion.next56-isolated-campaign-enabled=true，才接受活动模板领券。

Broker 设置 MERCHANT_NEXT56_ISOLATED_CAMPAIGN=true，沿用已有内部营销认证。前端同时开启 VITE_MERCHANT_MARKETING 和 VITE_NEXT56_ISOLATED_CAMPAIGN。正向链路由 POST /merchant-agent/proposals/{id}/synthetic-campaign 发布，GET 同路径按活动读取复盘。

DeepSeek 评测的三次调用记录保留在交付目录。重放交易与 Chrome 夹具截图无需模型调用。

## Copilot 冻结后的个人演示

- Copilot 默认使用隔离回放。需要实时演示时，使用已有的 DeepSeek 开发 Adapter 和全新的私有 mailbox，按
  `ANALYSIS → FOLLOWUP → DRAFT → REVISE` 顺序完成单个三店合成会话。每次演示最多四次请求，超时或用量不明时停止本轮发送。
- 开发 watcher 使用 `scripts/next57_live_adapter.py --spool <私有目录> --dev-agent <已有开发Agent目录>`。
  保留既有开发环境配置。生成的 mailbox 和日志保存在本机。
- 使用供应商返回的输入及输出 Token 复核每次用量。日志中的 `providerContextTokens` 是模型上下文上限。
  `peakUsd` 是根据响应 Token 数计算的参考估算。
- Java 返回的模拟审批状态会在 Copilot 标明隔离性质。只有 Java 明确开启隔离发布入口并通过门店 OWNER 权限校验后，
  页面才显示「继续发布隔离活动券」。
- 离线验证审批显示可使用 `scripts/next57_run.py <证据目录> --subnet <空闲CIDR> --copilot --approval-only`。
  该模式依赖既有隔离测试夹具，完成审批及越权验证后停止。
