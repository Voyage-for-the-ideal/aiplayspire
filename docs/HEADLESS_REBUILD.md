# Linux 采集端重建（2026-12-17）

本分支基于 23fa57b，叠加退役前采集端的运行源码。以顶层 tools 的生产入口为准，不使用运行目录内较旧的入口。历史在线状态描述不再适用。本分支不含轨迹、存档、游戏、模型或原机环境。

## 另行准备

- Ubuntu、CMake、C++17、JDK 21、Python 3.11+（含 CPU PyTorch，见 deploy/linux/requirements-cpu.txt），Python 环境路径 /home/ubuntu/miniforge3/envs/spire。
- P=/home/ubuntu/headless-spire-poc。按 docs/HEADLESS_POC.md 准备原版 reference/desktop-1.0.jar、toolchains/jdk21 和 install/upstream-source.tar.gz（GaoPeng415/SlayTheSpireHeadlessEngine 的 b354a9ee8e118e906d9b9f55ba043100cc1ac6c7，SHA-256 由 patch_upstream.py 校验）。解包到 P/upstream，去掉归档顶层目录。
- 生产权重取自本地 selectcard/checkpoints/v4/a15plus_map_ablation10/multiscale/seed_42_131983/best_sts_value_model_final.pth，SHA-256 为 6215bf90230007beb0646bdcd4161943a66f2743569cb54a57dcae1b32ba6bd3。另备一份干净、独立的游戏配置目录，包含 preferences、saves 和 info.displayconfig。新配置不复现原有历史进度。

在干净的本分支仓库根目录执行，MODEL 和 PROFILE 分别为上述文件和目录的绝对路径。仅在新目录操作。

~~~bash
set -eu
P=/home/ubuntu/headless-spire-poc
W=$P/runtime-acceptance-rebuild
export PATH=/home/ubuntu/miniforge3/envs/spire/bin:$PATH
mkdir "$W"
mkdir -p "$P/reports" "$W"/{classes,native-bin,saves,reports,sessions,repo}
cp -r deploy/headless "$P/tools"
cp -r deploy/headless "$W/tools"
chmod +x "$W/tools/start-session.sh" "$P/tools/run-current-collector.sh"
bash "$P/tools/build-poc.sh" "$P"
git archive HEAD battle_engine third_party sts_ai_framework selectcard deploy/headless cardcrawl | tar -x -C "$W/repo"
bash "$W/repo/battle_engine/build.sh" 2
cp "$W/repo/battle_engine/bin/"battle-engine-worker{,.release.json} "$W/native-bin/"
"$P/toolchains/jdk21/bin/javac" -encoding UTF-8 -proc:none -cp "$P/probe-classes:$P/upstream/out:$P/upstream/lib/gson-2.8.8.jar" -d "$W/classes" \
  StSCommunicationMod/src/main/java/com/example/communicationmod/EventStateExtractor.java \
  scumthespire/src/main/java/battleaimod/networking/BattleCardPools.java \
  "$W/tools/semantics/ChoiceScreenUtils.java" "$W/tools"/Headless*.java
cp "$W/tools/combat-search.layered-v1.json" "$W/combat-search.json"
cp "$MODEL" "$W/value-format12.pth"
echo "6215bf90230007beb0646bdcd4161943a66f2743569cb54a57dcae1b32ba6bd3  $W/value-format12.pth" | sha256sum -c -
cp -r "$PROFILE" "$W/profile-baseline"
python - "$W" <<'PY'
import hashlib,json,pathlib,sys
w=pathlib.Path(sys.argv[1])
p=w/'profile-baseline'
files={str(f.relative_to(p)):hashlib.sha256(f.read_bytes()).hexdigest() for f in p.rglob('*') if f.is_file()}
assert files
(w/'profile-baseline-manifest.json').write_text(json.dumps(dict(schema='headless-profile-baseline-v1',files=files)))
PY
python "$W/tools/release_components.py" inventory "$W" > "$W/release-components.json"
ln -sT "$W" "$P/current-collector"
bash "$P/tools/run-current-collector.sh" --preflight
~~~

预检不启动采集。独立的只读 HTTP 服务见 docs/HEADLESS_HTTP_STATE.md。
