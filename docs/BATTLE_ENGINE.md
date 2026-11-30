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
旧 `legacy / DEEP` 的 15,000 节点、无搜索墙钟截止配置保留作历史复验；不影响已封存批次或桌面配置。
切换时用实际生产 worker 和校验层强制回放同一批已修复动作：A1 32 例、A15 51 例在两种策略下均匹配历史回执。
这是共享模拟、动作和回执校验的回归证据，范围不包括尚未修复的选牌续接和未回验状态。

| 参数 | Windows JVM 属性 | 原生请求 / Linux agent |
|---|---|---|
| 遍历方式 | `battleai.searchPolicy` | `search_policy` / `--combat-search legacy或layered-v1` |
| 首动作排序（layered） | `battleai.tacticalOrdering` | `tactical_ordering` / `--[no-]tactical-ordering` |
| 回合内复用步数上限 | `battleai.segmentLength` | `segment_length` / `--segment-length 1、2或4` |
| 去重 | `battleai.dedupMode` | `dedup_mode` / `--dedup-mode default或new_turn` |
| 预算 | Mod 内 FAST/BALANCED/DEEP；`battleai.maxExpansions`、`battleai.clientBudgetMs` 可显式覆盖 | `max_expansions`、`timeout_ms`；采集器按角色无关的房间/策略配置传参 |

`legacy` 在此指 **C++ 基线算法**，不是旧 Java 搜索。仓库默认不代表服务器实际配置。两端即使同源，在预算、完整状态、RNG 或墙钟截止时刻不同时，也不保证逐步选择一样。若比较训练质量，固定模型、拆分、预算和种子。

默认单动作提交；不代表每步从头遍历。状态和身份匹配时可命中已有搜索路径。可选分段仅预览本回合可验证的保守后缀，当前限基础打击、防御；每步仍核对真实状态、牌实例、目标和执行结果。出现选牌、召唤、阶段切换、终局等边界会截断；后缀不匹配则丢弃并重新搜索，已经执行的动作失配则停止并留样。新回合去重仅是 legacy 的可选实验：减少构键也可能重复展开同回合不同顺序到达的节点；默认策略未切换。

## 验证命令

```sh
python -m unittest discover -s battle_engine/tests -t .
python -m unittest discover -s sts_ai_framework/tests -t .
```

Maven JNI 契约和隔离的游戏实战见[实机步骤](../AUTOFIGHT.md)。Linux 整局验收单独进行：验证胜、负、异常隔离及下一局继续；检查 episode 验证器的终局证据。正常战败属于有效完整对局；中断、引擎失配或缺失终局不属于有效样本。

历史故障及可复验入口见[防错验收证据](REGRESSION_EVIDENCE.md)。单步回执优先离线回放，只有最终发布验收需要整局。

## 第二阶段：对照实测后再切策略

1. 在实际服务器用 `python -m battle_engine.tools.native_evidence freeze --help` 冻结两个实验臂。提供部署 worker、由对应源码构建的 Windows DLL、模型、真实策略与开关、预算 JSON（MONSTER/ELITE/BOSS 各含 max_expansions、timeout_ms）、运行配置 JSON（机器、CPU 配额、并发、游戏版本、非战斗策略、进阶）。保存输出中的 runtime_id；从服务器取得实际值，不从仓库默认值反推。
2. `python -m battle_engine.tools.a10_corpus <快照目录> --holdout 10 --freeze a10.json`。四角色 × 普通/精英/Boss，每格 3 个调试种子、至少 10 个独立留出种子；既有每格 20 个的清单也支持。只在 pilot 调参。样本不足以证明非劣时增加独立留出集，勿反复调参后继续使用同一留出集。
3. 逐个留出快照以两个冻结配置运行 Windows oracle：传各自 `--battle-jar --search-policy --profile --budget-ms --max-expansions --dedup-mode --segment-length --full-fight` 等参数。每次只改变一个因素。用 `native_evidence assemble` 将真实 `battle-result.json` 合为一臂；检查快照、DLL、配置、样本覆盖。一臂的单点冒烟不是 A/B 证据。
4. 用相同的 Linux 运行配置、预算及种子采集基线与候选，给采集器显式传 `--runtime-id`、同一份 `--budgets-file` 和足够的 `--rounds`（每轮每个指定角色一个独立种子）。保留每个 collection-batch 报告（勿用末次记录覆盖历史），固定并发，按包含失败尝试的总墙钟计算吞吐。
5. `python -m battle_engine.tools.native_gate --manifest a10.json --baseline baseline.json --candidate candidate.json --baseline-batch baseline-batch.json --candidate-batch candidate-batch.json --output decision.json`。胜率差点估计须非负，95% 区间下界至少 −2 个百分点；共同获胜局的失血和用药不得恶化。在未完成率、整局胜率和终局楼层无退步的前提下，每小时有效完整局数还须增加。不自动发布候选。

引擎角色和机制覆盖记录见 [NATIVE_CHARACTER_SUPPORT.md](NATIVE_CHARACTER_SUPPORT.md)；[旧架构报告](BATTLE_ENGINE_HISTORICAL.md)中的端口和命令不再是启动方式。

## A10 非战斗价值规则配对

`--value-rule` 默认是 `legacy`。仅实验用的 `reach34-v1` 在 34 层前使用
`(E[终止楼层] + 3 P(碎心) + 8 P(到达 34 层)) / 68`，之后恢复旧分数。
只切换 V4 推理评分；地图、战斗、checkpoint、规则动作保持不变。
第二档 `reach34-v2` 把 8 改为 24、分母改为 84；加 `--candidate reach34-v2`
即与 `legacy` 比较。两档共用种子表，调权重后的同种子结果用于探索，不当作独立留出验证。

从本地 `.env` 的 `STS_VALUE_CHECKPOINT` 文件取得 SHA-256，只传哈希，不复制 `.env`。
在已同步实验源码的当前服务器运行：

```bash
W="$(realpath -e /home/ubuntu/headless-spire-poc/current-collector)"
bash "$W/repo/deploy/headless/run-value-ab.sh" --model-sha256 <本地模型SHA256>
bash "$W/repo/deploy/headless/run-value-ab.sh" --model-sha256 <本地模型SHA256> --run
```

第一条只预检；其他采集任务仍在运行时退出。第二条以两条单核采集路先跑四职业各一对冒烟，
通过后才跑独立的 80 对 A10 正式种子。正式种子按职业平衡 A→B／B→A 次序，不用冒烟结果调权重。
报告和轨迹保存在当前项目的 `reports/value-ab/<批次>/`，不接入训练；结束后收回实验创建的许可。
`comparison.json` 分列终局楼层差及二幕 Boss 通过率差。楼层只比较两臂都验证终局的对局；
Boss 通过以已独立回放的击杀回执为准。中止前已击杀仍算通过，其余未知单列。
同时保留完整种子表、小样本的配对区间和逐局凭证；结果不自动发布为默认策略。

## A15 战斗搜索三臂对照

在同一个服务器采集目录的 `reports/combat-search-ab/<批次>/overlay` 放置实验 Python 源码：
`sts_ai_framework/`、`battle_engine/`、`selectcard/` 的跟踪 Python 文件，以及
`battle_engine/tests/fixtures/ironclad.json`、`selectcard/policy/vanilla_catalog.json`、
`deploy/headless/run-combat-search-ab.sh`。把 `overlay/cardcrawl` 链接到当前运行目录的
`repo/cardcrawl` 以复用内容目录。不复制模型、凭据、档案或可执行游戏。
把候选 Release worker 与其 `.release.json` 放到该批次的 `native-bin/`，不要覆盖现役 worker。
运行以下命令，传入服务器上固定的 A15 `epoch-3.pth` 绝对路径：

```bash
W="$(realpath -e /home/ubuntu/headless-spire-poc/current-collector)"
bash "$W/reports/combat-search-ab/$B/overlay/deploy/headless/run-combat-search-ab.sh" "$B" "$CHECKPOINT" --preflight
bash "$W/reports/combat-search-ab/$B/overlay/deploy/headless/run-combat-search-ab.sh" "$B" "$CHECKPOINT" --run
```

三臂使用同一候选 Release worker：`legacy / DEEP`、`layered-v1` 和 `mcts` 各占一条单核进程线，
每路限 1 GiB、禁用 swap。每步 5 秒、最多 100 万次展开，关闭路径复用和分段。
实验 legacy 和 layered 两臂在整路内存到 896 MiB 时提前返回已找到的动作，单独报告 `memory_limit_hit`。
两种回合搜索均用完整 MessagePack 键和轻量路径记录；layered 仍按首动作分开去重，已访问键保留到搜索结束，
剪枝时立即释放该分支待展开的战斗状态。
Linux glibc 下，下一手起搜前若整路已达 768 MiB，先尝试归还上一手留下的空闲分配页，再判断软线。
冒烟须包含原触顶种子 `202611270950000` 并核验其终局；两条回合搜索路峰值须低于或等于 960 MiB，
三臂均要求无 OOM、worker 退出或回执失配。

`--run` 先跑 12 局独立冒烟，通过后自动运行 80 组同种子正式对照（共 240 局）；
`--smoke-only` 通过后停止；`--formal-only` 保留模型、worker 和配置预检，但直接启动 240 局正式对照。
新批次 manifest 冻结候选哈希、软线和实际要跑的阶段。
`status.json` 记录阶段，`smoke/comparison.json` 和 `comparison.json` 分别记录冒烟、正式结果，
包括 worker RSS 峰值、内存提前停止频率和展开数。中止不是战败，搜索计数单位不跨算法比较。
报告只用于评估，生产默认、训练数据和只读服务保持原样。
