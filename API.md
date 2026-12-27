# 雷达 API：免费只读接入

## 最佳配置与最低配置

按外部服务计，不按接口条数计。两档使用相同的 BSC / SOL 筛选和风控规则。仅做离线自检（`python3 -B test_radar.py`）不需要 API。

### 最佳配置：GMGN Free + Telegram Bot API（2 个服务）

适合持续接收预警。先按最低配置验证两链读取，再通过 [BotFather](https://t.me/BotFather) 创建机器人。在服务器本地的 `~/.config/snail-radar/env` 中补填 `TG_BOT_TOKEN` 和数字 `TG_CHAT_ID`。目标 ID 不是第三个 API。确认收件目标后按 [部署清单第 5 步](AGENTS.md) 添加 `--publish` 并重启。只有确认送达的首推才会建立涨幅跟踪基准。

### 最低配置：GMGN Free（1 个服务）

适合首次部署或只看本地评估。两条链共用一把 `GMGN_API_KEY`。在上述文件中只填这一项，Telegram 两项留空，按 [部署清单](AGENTS.md) 启动默认预览，不加 `--publish`。检查日志中的 `bsc rows`、`sol rows` 和 `error`；预览时 `sent` 应为 0。

## 缺少 API 时怎么办？

| 缺少的服务 | 当前可用做法 | 替代范围与限制 |
|---|---|---|
| GMGN | 无 Key 只能离线自检；限流等恢复 | 无即插即用替代。报价、区块和蜜罐接口不能复现候选分组、聪明钱标签和完整审核 |
| Telegram | 不启用发布，查看本地日志 | 不影响双链筛选；其他通知渠道需另写发送和回执适配，预览不补发 |
| Chainstack / PublicNode | 两者都可省 | 实验中可用另一方查 BSC 最新区块，不保证历史查询或 WSS 等价 |
| Jupiter / DEX Screener | 两者都可省 | 可交叉查 SOL 报价，须核对 mint、交易池、时间和美元口径 |
| Honeypot.is / GoPlus | 两者都可省 | 可交叉核对 BSC 风险；风险字段与卖出模拟不等价，缺证不能判安全 |
| OKX Web3 OnchainOS | 直接省略 | 本版行情走 GMGN，无需另申请 |

后三组配对仅说明实验中可替代的单项能力，**不是本包自动切换功能**。部署 Agent 不要为补齐表格申请额外服务。

核验日期：2026-12-27。基础扫描可用 GMGN Free；需要推送时再接 Telegram。备用源不是启动条件。

## GMGN：申请与权限

按[官方申请说明](https://docs.gmgn.ai/index/gmgn-agent-api)在本地[生成密钥对](https://docs.gmgn.ai/index/generate-public-key)，到 [GMGN AI](https://gmgn.ai/ai) **只上传公钥**，创建 API Key，使用 Free 档。官方注明请求仅支持 IPv4。

免费不等于免鉴权。这里的“只读”指扫描进程只配置 API Key，只调用无需签名的查询接口；不提供私钥，不启用交易。不能仅凭接口是 GET 判断权限，例如 `portfolio holdings` 仍需私钥签名。

## GMGN：按权重限流

[官方限流说明](https://github.com/GMGNAI/gmgn-skills/blob/main/skills/gmgn-portfolio/SKILL.md#rate-limit-handling)按套餐列出「每秒恢复权重 / 桶容量」：**Free 5/5**、Plus 20/20、Pro 50/50。不同查询共用预算，不是每个接口各有 5 次/秒。

| 官方命令组 | 每次权重 1 | 每次权重 2 | 每次权重 3 | 每次权重 5 |
|---|---|---|---|---|
| [market](https://github.com/GMGNAI/gmgn-skills/blob/main/skills/gmgn-market/SKILL.md#rate-limit-handling) | `signal`、`search` | `trenches`、常规 `kline` | `trending`、`hot-searches` | — |
| [token](https://github.com/GMGNAI/gmgn-skills/blob/main/skills/gmgn-token/SKILL.md#rate-limit-handling) | `info`、`security`、`pool` | — | — | `holders`、`traders` |
| [portfolio](https://github.com/GMGNAI/gmgn-skills/blob/main/skills/gmgn-portfolio/SKILL.md#rate-limit-handling)（仅 API Key） | — | `created-tokens`、`info`、`token-balance` | `activity`、`stats`、`profits` | — |

`portfolio created-tokens` 对应 `GET /v1/user/created_tokens`，**权重 2，无需签名**。单独使用 Free 时，理论持续约 2.5 次/秒，满桶最多连续 2 次。遇到 429 暂停，按 `X-RateLimit-Reset` 或封禁响应的 `reset_at`（Unix 秒）恢复，不连续重试。1 秒 K 线仅限 Pro。

## Telegram：普通通知免费

[机器人平台免费](https://core.telegram.org/bots)。通过 @BotFather 创建机器人，私聊由用户先发起，频道需授予发帖权限。调用 [sendMessage](https://core.telegram.org/bots/api#sendmessage) 时不传 `allow_paid_broadcast`，不启用付费广播。

按[官方发送限制](https://core.telegram.org/bots/faq#broadcasting-to-users)，同一聊天建议每秒不超过 1 条，同一群每分钟最多 20 条，批量广播总计约每秒 30 条。遇到 429，按 [retry_after](https://core.telegram.org/bots/api#responseparameters) 指定的秒数等待。

## 本仓库实际调用范围

安装 `gmgn-cli@1.5.2`，仅注入 `GMGN_API_KEY`。行情发现：`market signal/trending`；深筛：`token info/security/pool/holders/traders` 和 `market kline`；终审可补读 `token holders` 与 [track smartmoney](https://github.com/GMGNAI/gmgn-skills/blob/main/skills/gmgn-track/SKILL.md)（本地记 1）。上表是接口参考，不要求接入 portfolio、付费 K 线或其他白名单命令。默认串行按每秒 4 权重节流，冷却后短时减速；429 停读，不换身份绕限。核心字段失败不使用备用行情冒充安全数据；可选复核未知不构成安全证明，详见 STRATEGY.md。Telegram 另配 `TG_BOT_TOKEN`、`TG_CHAT_ID`，回执不明隔离，不自动补发。

## 备用源：本仓库不必接

OKX Web3 OnchainOS 开发者 API（不是交易所 API）、自建 RPC、币安和大模型均不是本版运行依赖，未内置自动切备。以下说明只解释独立实验，不用开户或开通超额计费。

静态核对 `radar_v2.py` 的 `run`、`observe` 和 `route`：这是独立的 14 天只读试验，读取已有扫描记录，不调用 GMGN，也不发布信号卡。箭头表示前者不可用时尝试后者：

- BSC 最新区块：Chainstack → PublicNode。
- SOL 候选报价：Jupiter → DEX Screener。
- BSC 候选蜜罐检查：Honeypot.is → GoPlus。

不运行该试验即可省去这六个来源。它们不能替代 GMGN 发现新候选；缺少安全检查结果也不代表安全。
