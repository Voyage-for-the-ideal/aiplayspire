# 共享战斗内核

Windows BattleAiMod 的 JNI 动态库和 Linux 无头 JSONL worker 均链接同一个 C++ `battle_core`。每个战斗客户端独占搜索会话和缓存。前端负责把真实状态送入搜索、执行并校验动作；没有独立 Java 搜索服务，也没有 TCP 网关。Windows 安装见[三 Mod 说明](../AUTOFIGHT.md)。

## 运行与配置

Linux 在仓库根目录构建 C++17 worker，无需 JNI/JDK 头文件：

```sh
bash battle_engine/build.sh 2
```

产物为 `battle_engine/bin/battle-engine-worker` 和配套的 `.release.json`，原有 `--serve` JSONL 协议保持不变。上述构建命令只生成候选产物，不启动或部署采集；生产预检同时核对内嵌构建类型和 SHA-256。

### Linux 当前采集入口

**服务器只留一套可运行项目。** `current-collector` 指向现有生产采集目录；发布原地更新，不切换入口、不新建并行发布目录、不留旧版备份。保持生产模型和冻结档案原样。历史批次只保留轨迹、配置和报告，不留可启动的项目副本。

执行 `bash /home/ubuntu/headless-spire-poc/tools/run-current-collector.sh --preflight` 只读检查当前入口。验收使用同一项目下的临时 session，验收轨迹归入报告，不混进采集集。发布默认不启动采集或重启只读服务；整局验收结束后收回临时许可。早期验收报告引用的独立运行目录和 `run-collection-acceptance.sh <runtime>` 命令仅为历史记录。

Linux 生产入口从采集根目录的 `combat-search.json` 读取策略。当前采用
[`layered-v1`](../deploy/headless/combat-search.layered-v1.json)：单步预算 5 秒、100 万次节点上限，
关闭路径复用和分段，整路内存软限 896 MiB。生产模型和默认进阶不变。
Windows JNI 和 Linux worker 只运行 `layered-v1`。FAST、BALANCED、DEEP 仍是预算档位，
不是不同算法。旧算法和仅限旧版的无墙钟预算、`new_turn` 去重已退出运行入口；
显式请求旧算法会被拒绝，不会悄悄换策略。历史报告和轨迹不重写。

| 参数 | Windows JVM 属性 | 原生请求 / Linux agent |
|---|---|---|
| 首动作排序（layered） | `battleai.tacticalOrdering` | `tactical_ordering` / `--[no-]tactical-ordering` |
| 回合内复用步数上限 | `battleai.segmentLength` | `segment_length` / `--segment-length 1、2或4` |
| 预算 | Mod 内 FAST/BALANCED/DEEP；`battleai.maxExpansions`、`battleai.clientBudgetMs` 可显式覆盖 | `max_expansions`、`timeout_ms`；采集器按角色无关的房间/策略配置传参 |

两端即使同源，在预算、完整状态、RNG 或墙钟截止时刻不同时，也不保证逐步选择一样。若比较训练质量，固定模型、拆分、预算和种子。

默认单动作提交；不代表每步从头遍历。状态和身份匹配时可命中已有搜索路径。可选分段仅预览本回合可验证的保守后缀，当前限基础打击、防御；每步仍核对真实状态、牌实例、目标和执行结果。出现选牌、召唤、阶段切换、终局等边界会截断；后缀不匹配则丢弃并重新搜索，已经执行的动作失配则停止并留样。

树内去重直接编码完整 MessagePack 状态键，省去每次创建 JSON 树。两种编码共用字段顺序；哈希只定位桶，判重仍比较完整字节。分支范围、公开指纹、回放校验、搜索排序和预算保持不变。

## 验证命令

```sh
python -m unittest discover -s battle_engine/tests -t .
python -m unittest discover -s sts_ai_framework/tests -t .
```

Linux Release 构建后，可执行 `cmake --build battle_engine/build/linux --target turn-search-key-test turn-search-memory-test` 和 `ctest --test-dir battle_engine/build/linux --output-on-failure`。另以相同节点上限对照指纹、展开数、重复节点和搜索结果；固定节点的提速不等同于整局吞吐。

Maven JNI 契约和隔离的游戏实战见[实机步骤](../AUTOFIGHT.md)。Linux 整局验收单独进行：验证胜、负、异常隔离及下一局继续；检查 episode 验证器的终局证据。正常战败属于有效完整对局；中断、引擎失配或缺失终局不属于有效样本。

历史故障及可复验入口见[防错验收证据](REGRESSION_EVIDENCE.md)。单步回执优先离线回放，只有最终发布验收需要整局。

## 同一搜索内的预算和参数对照

1. 在实际服务器用 `python -m battle_engine.tools.native_evidence freeze --help` 冻结两个实验臂。提供部署 worker、由对应源码构建的 Windows DLL、模型、开关、预算 JSON（MONSTER/ELITE/BOSS 各含 max_expansions、timeout_ms）、运行配置 JSON（机器、CPU 配额、并发、游戏版本、非战斗策略、进阶）。保存输出中的 runtime_id；从服务器取得实际值，不从仓库默认值反推。
2. `python -m battle_engine.tools.a10_corpus <快照目录> --holdout 10 --freeze a10.json`。四角色 × 普通/精英/Boss，每格 3 个调试种子、至少 10 个独立留出种子；既有每格 20 个的清单也支持。只在 pilot 调参。样本不足以证明非劣时增加独立留出集，勿反复调参后继续使用同一留出集。
3. 逐个留出快照以两个冻结配置运行 Windows oracle：传各自 `--battle-jar --profile --budget-ms --max-expansions --segment-length --full-fight` 等参数。每次只改变一个因素。用 `native_evidence assemble` 将真实 `battle-result.json` 合为一臂；检查快照、DLL、配置、样本覆盖。一臂的单点冒烟不是 A/B 证据。
4. 用相同的 Linux 运行配置、预算及种子采集基线与候选，给采集器显式传 `--runtime-id`、同一份 `--budgets-file` 和足够的 `--rounds`（每轮每个指定角色一个独立种子）。保留每个 collection-batch 报告（勿用末次记录覆盖历史），固定并发，按包含失败尝试的总墙钟计算吞吐。
5. `python -m battle_engine.tools.native_gate --manifest a10.json --baseline baseline.json --candidate candidate.json --baseline-batch baseline-batch.json --candidate-batch candidate-batch.json --output decision.json`。胜率差点估计须非负，95% 区间下界至少 −2 个百分点；共同获胜局的失血和用药不得恶化。在未完成率、整局胜率和终局楼层无退步的前提下，每小时有效完整局数还须增加。不自动发布候选。

引擎角色和机制覆盖记录见 [NATIVE_CHARACTER_SUPPORT.md](NATIVE_CHARACTER_SUPPORT.md)；[旧架构报告](BATTLE_ENGINE_HISTORICAL.md)中的端口和命令不再是启动方式。

### A15 双路提速批次

`deploy/headless/run_search_speed_campaign.py` 用冻结的服务器档案和 `epoch-3.pth`，
比较现役 worker／5 秒、直接编码状态键的候选 worker／5 秒、候选 worker／2.5 秒。
先比同一组快照的固定展开数结果和计时，再用每职业 12 个相同种子双路跑整局、独立回放。
分臂保留 `summary.json`，`decision.json` 按各职业正常终局、二幕通过、胜利和整批楼层、
校验故障及有效终局吞吐选择本批配置。未通过快档门槛时按验证结果退回 5 秒；
本批门槛不是生产级非劣检验。旧批次、验证和正式 800 局分别保留，生产默认模型和预算不变。

## A10 非战斗价值规则配对

`--value-rule` 默认是 `legacy`。仅实验用的 `reach34-v1` 在 34 层前使用
`(E[终止楼层] + 3 P(碎心) + 8 P(到达 34 层)) / 68`，之后恢复旧分数。
只切换 V4 推理评分；地图、战斗、checkpoint、规则动作保持不变。
第二档 `reach34-v2` 把 8 改为 24、分母改为 84；加 `--candidate reach34-v2`
即与 `legacy` 比较。两档共用种子表，调权重后的同种子结果用于探索，不当作独立留出验证。

这些已封存的 A10 配对和 A15 模型实验绑定旧战斗配置。原始报告保留实际策略和参数；
新采集使用新批次，不在当前 worker 上续跑这些冻结实验。

## 历史 A15 战斗搜索三臂对照

`reports/combat-search-ab/<批次>/` 保存旧版的三臂报告、轨迹与哈希。
旧实验的命令和口径可用 `git show 710280f:docs/BATTLE_ENGINE.md` 查看。
