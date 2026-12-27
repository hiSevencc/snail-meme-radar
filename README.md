[![蜗牛 Meme 雷达 · Snail Meme Radar｜BSC 与 SOL 双链信号筛选、风险复核、首推跟踪 · 点击进入 Telegram 频道](snail-radar.png)](https://t.me/WoniuTuGou)

**给 BNB Smart Chain（BSC）和 Solana（SOL）搭一台自己的链上预警雷达。** 它定时扫描 GMGN 信号和热榜，检查流动性、持仓分布与合约权限，把通过复核的代币发到你的 Telegram。后续涨幅始终对照第一次预警的价格，不把反复上榜当成新机会。

**[📡 看公开预警频道](https://t.me/WoniuTuGou)** · [网页浏览历史消息](https://t.me/s/WoniuTuGou) · [下载 v0.2.1](https://github.com/hiSevencc/snail-meme-radar/releases/tag/v0.2.1) · [Agent 部署](AGENTS.md) · [筛选规则](STRATEGY.md) · [API 指南](API.md)

只想看信号？直接打开频道，无需申请 API。想自己部署？**一把 GMGN API Key 就能扫描两条链**。启用消息推送再配 Telegram 机器人。雷达本身不连接钱包、不签交易，也不依赖大模型。有自动交易需求？可让 [Agent 接入独立交易工具](#agent-trading)。

## 一条预警是怎么产生的？

1. **发现候选。** 两条链都看聪明钱买入、KOL 买入和 5 分钟热榜。SOL 还看价格急涨和新高信号。热榜只提供候选，排名不决定是否推送。
2. **先去重，再查细节。** 按链和合约地址识别代币，不按名字合并。主扫描对带触发时间的信号检查 10 分钟时效。BSC 已首推的合约不再占用每轮两个深查名额；SOL 优先处理新鲜、流动性达标的候选。
3. **按链筛选。** 重新读取当前报价、交易池、持仓和安全数据。BSC 采用分档，SOL 初筛通过后重建数据再评分。下表列出两条链的主要区别。
4. **发送前复核。** 例如，在有效持仓样本中，单个普通钱包占比超过 15%，或带老鼠仓标签的普通钱包合计超过 10%，都会暂缓推送。必需数据不完整时不放行；可选证据缺失不代表安全。
5. **确认首推，再跟踪。** Telegram 回执确认后才建立基准。24 小时内，采样价格相对首推价达到 +50%、+100%、此后每增加 100 个百分点，可触发跟踪提醒。一次跨多档只报最高新档。未确认的发送不会自动重发。

| 主要条件 | 🟡 BSC | 🟣 SOL |
|---|---|---|
| 市值（美元） | 7 万～70 万 | 10 万～70 万 |
| 流动性（美元） | 至少 2 万；市值超过 30 万或持有人超过 1,000 时至少 3 万 | 至少 3 万 |
| 持有人 | 300～2,500 | 已知时不超过 2,000 |
| 钱包信号 | 聪明钱与 KOL 合计至少 1 个；信号类型 12、20 有例外 | 聪明钱至少 8 个，KOL 不能替代 |
| 近 5 分钟 | 买卖金额比用于风险提示，不单独否决 | 成交额至少 2 万美元，涨幅非负，买入笔数为正且不少于卖出笔数的 1.2 倍 |
| 安全检查举例 | 非蜜罐、已开源、已放权，买卖税各不超过 10%，综合 Top10 持仓不超过 50% | 检查增发、冻结权限及刷量，Top10 持仓不超过 35% |
| 进入发布复核 | A、B 档均可，C 档跳过 | 至少 80 分，且所有硬性条件通过 |

例如，SOL 热榜可能收录流动性 2.5 万美元的币，但正式筛选需要 3 万美元。即使评分很高，也不能用分数抵消流动性不足。**聪明钱是数据商的钱包标签，不代表这些钱包此刻仍在净买入。**

逐项核对：[完整阈值、例外和缺失处理](STRATEGY.md) · [BSC 评级](bsc.py) · [SOL 评分](sol.py) · [复核与首推登记](public_observation.py)

## 频道历史案例：首推后 1 小时发生了什么？

点击币名可打开原始预警，核对时间、合约地址和当时报价。下表选取 **2026 年 12 月 1～26 日** 有完整分钟行情的高倍数案例，北京时间，价格单位为美元。

| 首推原帖 | 链 | 首推时间 | 首推价 | 1 小时内观测最高价 | 最高倍数 | 窗口末涨跌 |
|---|---|---|---:|---:|---:|---:|
| [善绵绵](https://t.me/WoniuTuGou/4216) | BSC | 12-17 18:37 | 0.000081254 | 0.001018204 | **12.53×** | +988.1% |
| [해치](https://t.me/WoniuTuGou/4276) | BSC | 12-22 02:53 | 0.000077376 | 0.000481171 | **6.22×** | +89.5% |
| [CCB](https://t.me/WoniuTuGou/4182) | BSC | 12-14 15:41 | 0.000079154 | 0.000484045 | **6.12×** | +244.0% |
| [XUEQIU](https://t.me/WoniuTuGou/4280) | BSC | 12-22 12:26 | 0.000109684 | 0.000455369 | **4.15×** | +239.6% |
| [QEPE](https://t.me/WoniuTuGou/4089) | SOL | 12-10 08:01 | 0.000117583 | 0.000483401 | **4.11×** | +197.8% |
| [MOONCAT](https://t.me/WoniuTuGou/4124) | SOL | 12-11 11:04 | 0.000113128 | 0.000313415 | **2.77×** | −9.2% |

**为什么同时列出窗口末涨跌？** MOONCAT 在 11:15 这一分钟冲到首推价的 2.77 倍，但到窗口末已经低于首推价 9.2%。短暂的高点不一定能成交，定时扫描也可能错过它。

同期本地回执记录了 **167** 个双链首推合约，其中 **117** 个可完整复核，另 **50** 个不计入统计。在这 117 个里，**27** 个曾达到首推价的 2 倍，**65** 个曾跌至首推价的一半或更低，**82** 个在窗口末低于首推价。三组可以重叠。上表是精选案例，不代表典型结果。

<details>
<summary>数据来源与计算方法</summary>

- 合并两路已确认的频道发送回执，按链和合约地址取最早记录，再与首推登记核对。首推仅指本频道，不代表全市场最早发现。
- 从 Telegram 确认时间起算 60 分钟，只取完全落在窗口内的本地归档 1 分钟 K 线，剔除跨边界的分钟。缺线不算零收益，样本覆盖不全可能引入偏差。
- 最高倍数＝窗口内最高价 ÷ 首推报价；窗口末涨跌＝最后一根完整分钟线的收盘价 ÷ 首推报价 − 1。用原始精度计算，表中价格四舍五入。频道原帖证明首推，后续行情来自归档，并非原帖预知的结果。
- 这是频道历史行情，不是 v0.2.1 的实盘收益或回测承诺。未模拟成交、滑点、手续费、税费及卖出限制。开源版不附带频道数据库。

</details>

## API 配置：最佳配置 vs 最低配置

**想手机收预警，选最佳配置；只想在本地看筛选结果，选最低配置。** 两档使用相同的双链筛选和风控规则。Telegram 负责通知，不提供额外行情。

| 对比项 | 最佳配置 · 自动预警 | 最低配置 · 本地预览 |
|---|---|---|
| 外部服务 | 2 个：[GMGN Free](https://gmgn.ai/ai) + [Telegram Bot API](https://core.telegram.org/bots/api) | 1 个：GMGN Free |
| 需要填写 | `GMGN_API_KEY`、`TG_BOT_TOKEN`、数字 `TG_CHAT_ID` | 只填 `GMGN_API_KEY`，两条链共用 |
| 能做什么 | 双链筛选、Telegram 首推、基于首推价的涨幅跟踪 | 双链筛选、查看本地评估记录，不发送消息 |
| 启动方式 | 先预览，确认目标后再加 `--publish` | 默认模式，不加 `--publish` |

只跑离线自检需要 **0 个 API**。两档均可从免费额度起步，无需付费 RPC。详见 [申请步骤与缺少接口时的替代方案](API.md)。

### 程序具体查什么？

| 接口或 CLI 命令 | 用途 | 每次读取权重 |
|---|---|---:|
| `market signal` / `market trending` | 钱包买入、价格事件与热榜 | 1 / 3 |
| `token info` / `token pool` | 现价、供应量、持有人、交易笔数和流动性 | 1 / 1 |
| `token security` | 合约权限、税率、蜜罐、刷量及风险指标 | 1 |
| `token holders` / `token traders` | 持仓集中度、钱包标签、KOL 与聪明钱买卖 | 5 / 5 |
| `market kline` | BSC 近 20 分钟的 1 分钟行情 | 2 |
| `track smartmoney` | 预算允许时补查链上聪明钱活动 | 1 |
| Telegram `sendMessage` | 仅开启推送后发送首推与跟踪消息 | 独立限流 |

GMGN Free 按权重共享额度，不是每个接口每秒都能调用 5 次。按[接入指南](API.md)核验时的免费档，容量为 5，每秒恢复 5，雷达按每秒 4 权重节流。遇到限流先等恢复。普通 Telegram 通知免费，服务器和网络成本另计，实际额度以服务商为准。

**没接其他 API 也能运行。** Chainstack / PublicNode 可查 BSC 区块，Jupiter / DEX Screener 可比较 SOL 报价，Honeypot.is / GoPlus 可辅助查 BSC 风险。这些是独立实验的备选来源，本版不会自动切换，也不能靠它们完整替代 GMGN。不需要 OKX Web3 OnchainOS、交易所密钥或付费 RPC。

## 怎么搭建？

### 方式一：把这段话交给有终端权限的 Agent

> 请部署 https://github.com/hiSevencc/snail-meme-radar 。先审阅 README、AGENTS.md、API.md、STRATEGY.md 和源码。在独立普通用户下安装，不覆盖旧目录或服务。先做离线测试，再用 GMGN 只读预览。凭据由我在服务器本地填写，禁止读取、回显或上传。报告双链候选数、深查数、错误及停止命令。我确认 Telegram 目标并明确要求启用后才能发送。不要交易或开通付费服务。

### 方式二：在 Linux 上手动部署

准备独立的非 root 用户、Git、Python 3.10+、Node.js 22、npm 和 systemd 用户会话。GMGN 需要 IPv4 出口。以下命令分步执行，失败先停；已有同名目录、服务或配置时先查看 [AGENTS.md](AGENTS.md)，不要覆盖。

**1. 下载源码，先做不联网的自检。**

```bash
git clone https://github.com/hiSevencc/snail-meme-radar.git ~/snail-radar
cd ~/snail-radar
/usr/bin/python3 -B test_radar.py
systemd-analyze --user verify snail-radar.service
```

看到 `offline OK` 后安装项目专用 CLI。Python 部分只使用标准库。

```bash
npm install --prefix . --no-save --ignore-scripts --no-audit --no-fund gmgn-cli@1.5.2
./node_modules/.bin/gmgn-cli --version
umask 077
mkdir -p ~/.config/snail-radar ~/.config/systemd/user
test -e ~/.config/snail-radar/env || printf 'GMGN_API_KEY=\nTG_BOT_TOKEN=\nTG_CHAT_ID=\n' > ~/.config/snail-radar/env
chmod 600 ~/.config/snail-radar/env
```

**2. 申请数据权限，先不开通知。** 按 [GMGN 官方说明](https://docs.gmgn.ai/index/gmgn-agent-api)申请 Free 档。申请时如需生成密钥对，只上传公钥。用本地编辑器打开 `~/.config/snail-radar/env`，只填写 `GMGN_API_KEY`，其余留空。不要把凭据发给 Agent 或提交到 Git。

**3. 启动预览，检查两条链。** 确认 Node 在 [服务文件](snail-radar.service) 的 PATH 内。不要同时手动启动第二份。

```bash
install -m 600 snail-radar.service ~/.config/systemd/user/snail-radar.service
systemctl --user daemon-reload
systemctl --user enable --now snail-radar.service
journalctl --user -u snail-radar.service -n 30 --no-pager
```

首轮完成后看 `bsc rows` 和 `sol rows`。`rows` 是候选数，`deep` 是深查数，`qualified` 是进入发布流程的数量，`sent` 是确认发送数。预览时 `sent` 应为 0。若出现 `error` 异常或 `Read incomplete`，先查网络、额度和 CLI 版本。服务显示 `active` 不代表行情读取成功。

**4. 可选：发到自己的 Telegram。** 在 [BotFather](https://t.me/BotFather) 创建机器人。私聊先启动机器人，频道只授予必要的发帖权限。把机器人凭据和目标数字 ID 填入本地配置，确认目标后，按 [AGENTS.md 第 5 步](AGENTS.md) 为服务添加 `--publish` 并重启。不要用公开频道做测试。

停止并取消自启动：`systemctl --user disable --now snail-radar.service`。恢复预览、升级和回滚前先备份状态，详见 [运维清单](AGENTS.md)。

<a id="agent-trading"></a>

## 可选扩展：让 Agent 执行自动交易

雷达负责筛选和预警。**本仓库不含下单模块，`--publish` 只开启 Telegram 推送。** 如需自动交易，可以让具备交易能力的 Agent 另行接入独立交易工具，在你明确授权的范围内执行。不要把交易凭据填进雷达配置，也不要在聊天中发送私钥或助记词。

可直接复制给 Agent：

> 请把蜗牛 Meme 雷达接入我的独立交易工具，先做模拟，不动用资金。只处理本地已确认的新首推，按链和合约地址去重，忽略历史消息和涨幅跟踪。下单前重新检查报价、流动性、合约风险和滑点。请一次列出需要我确认的交易对、方向、订单类型与价格条件、单笔及每日限额、杠杆（如有）、最大滑点、止盈止损、最大可承受损失和有效期。给出模拟结果和紧急停止方法。只有我明确授权具体操作后才能执行；缺少参数、报价过期或风险不明时不下单，成交状态不明时先查单，不重复提交。

交易工具须单独配置最小权限，不开放提现。链上交易可能产生网络费和交易费；低流动性下止损也可能无法按预期价格成交。

## 运行与复盘

- **多久扫一次？** [主程序](radar.py) 每轮双链扫描结束后等待 360 秒，等待期间按分钟尝试 SOL 早期候选。它不是逐笔行情流。没有合格信号时不推送。
- **为什么与频道不同步？** 开源版复用筛选函数，采用单进程和简化文本卡片。没有频道历史库、私有调度、推荐链接或交易模块。采样时间、历史和可用证据都会影响结果。
- **怎么复盘？** `~/.local/state/snail-radar/` 按预览或目标隔离。`ticks.jsonl` 记录评估，`first.sqlite` 登记首推，`receipts.sqlite` 保存发送状态。回执不明时先人工核对，不要删库重发。定期检查磁盘，不要公开日志和数据库。
- **五个实验策略会发消息吗？** 不会。[shadow.py](shadow.py) 从本地初始化起静默记录 14 天，分别观察早期启动、聪明钱共振、放量突破、回调企稳和同名领涨。结果保存在 `shadow.sqlite`，不改变正式预警门槛。

[MIT 许可证](LICENSE) 适用于本项目代码。行情使用与转发须遵守对应服务条款。Meme 币可能因撤池、集中抛售、合约限制或极端滑点导致损失甚至归零。预警仅供研究，不构成投资建议。
