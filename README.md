# 🐌 蜗牛 Meme 雷达 · Snail Radar 0.2

BSC / Solana 只读预警，MIT。不是交易机器人。与 0.1 的简化规则不同，本版直接使用双链运行策略的函数。请勿将早期版的阈值表当作正式规则。

- [筛选明细](STRATEGY.md)：发现顺序、硬拒、风险提示、评分、复核、去重和跟踪。`bsc.py` 看 `evaluate`，`sol.py` 看 `candidate_ok`、`public_candidate_ok`，`public_observation.py` 看 `official_review` 和 `publish`。合格不是安全保证，仍可能归零。
- [免费 API](API.md)：GMGN 负责数据；仅发送时需要 Telegram。无需付费模型、钱包或链上签名。
- [部署和回滚](AGENTS.md)：Linux、Python 标准库、GMGN CLI、SQLite。离线运行 `python3 -B test_radar.py`。线上默认预览，不发消息。

### 复制给 Agent

> 先审阅 README、AGENTS、API、STRATEGY 和源码。按 AGENTS.md 在独立普通用户下部署，先离线自检再只读预览。密钥我在服务器本地填写，不要读取、回显或上传。不要付费、交易或改变其他服务。未确认 Telegram 目的地及启用前不发送。给我双链读取和错误计数、启动与停止方式。

### 与原运行环境的区别

这里复用筛选，不复制多进程调度、历史库、私有目标、推荐链接、付费服务或交易模块。单进程按目标共用首发库和回执库，双链共用读取预算。主扫结束后等 360 秒，期间按分钟尝试 SOL 早期队列。独立 SOL 逻辑复用同轮数据，不另起一套重复拉取。通知简化为文本，暂停用停止服务代替个人标志文件。采样时点、缓存、历史和可选证据不同均会改变名单，不能承诺与另一部署同步发卡。

`shadow.py` 自本地首次初始化起 14 天静默记录五策略，仅供对照，不影响发卡。`ticks.jsonl` 是评估记录，`shadow.sqlite` 是观察样本，`receipts.sqlite` 是发送尝试，`first.sqlite` 是唯一首发登记。缺 K 线不按收益零计算。定期检查磁盘，停服后备份整个状态目录；切勿删除首发记录来重试。不要发布运行数据。MIT 仅授权本项目代码，行情数据的使用和转发受对应服务条款约束。
