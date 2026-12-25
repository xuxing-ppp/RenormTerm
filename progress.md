# RenormTerm 重构进度

最后更新：2026-12-25（步骤 1 macOS 与 Ubuntu 重构前基线验收全部通过；步骤 1 完成，等待人工审核）

## 当前状态

- 工作分支：`refactor/dependency-model`；起点父提交：`f8debc7fa17c3e610209f632671e7972962a4404`（开始时工作区干净）。
- **步骤 1：固定基线和最终契约 — 完成（2026-12-25）。** macOS 与 Ubuntu 重构前基线验收均已完成，实际结果见下文。
- **未进入步骤 2，也未部署。** 本次仅回填 Ubuntu 验收记录并更新步骤 1 状态，未修改生产代码、正式安装、用户配置或项目数据。
- 先前已验证的测试设施/文档 checkpoint 为 `69ac65588644b0aedb1d27385eeeced80229a474`（父提交为重构前基线 `f8debc7fa17c3e610209f632671e7972962a4404`）；本次回填提交的实际 hash 不能自包含在本文件中，以 `git log -1` 为准。
- 根目录的 `plan.md`、`stages.md`、`progress.md` 与步骤 1 的四个测试文件均受 Git 追踪；基线运行阶段没有暂存或提交，之后仅进行了测试设施/文档 checkpoint 和本次验收回填提交。没有暂时停用的产品功能，也没有改写或删除现有测试。

## 重构文档与 Git checkpoint 规则

- `plan.md`、`stages.md`、`progress.md` 已从原被忽略的草稿位置移至仓库根目录并纳入 Git 追踪；原位置不再保留文档副本。`plan.md` 架构内容未变，`stages.md` 与 `progress.md` 同步了根目录路径、跟踪规则和本次提交状态。
- 三份文档仅用于本次重构：最终双平台验收完成后、合并至 `dev` 前统一删除并提交，不进入最终交付或发行包。
- 按 `stages.md` §1.2，三份根目录文档与测试设施、每个 checkpoint 一起提交；`progress.md` 记录实际进度、测试和 Ubuntu 验收结果、停用功能及下一步。提交自身哈希在后续进度更新中回填，不为自引用哈希改写已推送提交。
- 测试设施/文档 checkpoint 提交 `69ac655` 仅包含 3 个根目录 Markdown 文档和 4 个步骤 1 测试设施文件，不修改生产代码；本次验收回填仅更新 `progress.md` 的实际 Ubuntu 结果和步骤 1 状态。

## 步骤 1 的新增内容

| 文件（本次提交纳入 Git） | 用途 |
| --- | --- |
| `tests/refactor_isolation.py` | 步骤 1 隔离设施：为子进程创建独立临时 `HOME`/`XDG_*`/`TMPDIR`/runtime 目录和临时 `python3` 链接；`owned_process` 用独立进程组启动并在退出/失败时 `SIGKILL` 整个进程组并回收；`wait_until` 有界等待；`tree_snapshot` 不跟随 symlink 的元数据/内容指纹；检查解释器 ≥3.11 且支持 `tarfile.data_filter`。 |
| `tests/refactor_baseline.py` | 可复现 macOS/Ubuntu 基线运行器。记录 `HEAD`、工作区、平台、Python、工具版本、重构前格式常量、清单 SHA-256；每个现有单元套件在独立临时环境中运行、设单套件超时（默认 300s），超时杀整个进程组；支持 `--suite`、`--list`、`--json`、`--log-dir`、`--timeout`。退出码：0 全部通过，1 套件失败/超时，2 环境解释器不合格。 |
| `tests/refactor_contracts.py` | 最终行为契约注册表、步骤 1 必需检查、旧实现只读观察。`ENABLED_STEPS = frozenset({1})`；86 条契约每一条标明 `plan.md` 条款、归属内部步骤、Given、目标 Expected、旧实现证据。`python -B tests/refactor_contracts.py` 只强制当前已启用步骤的契约；未来步骤契约不在必需通过集合中，不是失败测试、不是永久 `xfail`/skip。`--observe` 单独运行观察探针并输出 `conforms`/`mismatch`/`partial`/`not-probed`/`error`，预期架构差异返回 0，观察探针自身异常返回 2。`--list` 输出决策表。 |
| `tests/refactor-display-baseline.json` | 从 `f8debc7` 的 `bin/renorm_display.py` 实际输出冻结的显示基线：25 个 grapheme/width 样本（中文、组合重音、变体选择、肤色修饰、emoji/ZWJ、家庭/职业 ZWJ、keycap、旗帜/细分旗帜、Devanagari、泰文、Hangul Jamo、CJK 扩展、全角、歧义宽度、控制字符、零宽空格、软连字符），10 组截断/尾截断/自动换行样本在多个宽度下的结果，6 组表格/紧凑布局输出（含空表）。低于 cluster 自身宽度的可疑宽度未冻结为“可接受行为”。 |

未新增依赖、未改 `scripts/release-files.txt`（测试文件不进入发行包）、未新增运行时配置或模式。

## macOS 工具链与重构前事实

- 机器：Darwin 27.2.0 / macOS 27.2.1 / arm64。
- **环境问题（非产品失败）**：PATH 默认 `/usr/bin/python3` 是系统 Python **3.9.6**，不满足项目要求 Python 3.11+ / `tarfile` extraction filters，也不能运行当前完整测试。没有安装/升级全局 Python，使用机器上已安装的 uv 缓存 CPython **3.12.16**（`uv python find 3.12` 可定位到其 `bin/python3.12`，`data_filter=true`）。运行器若被旧的 `python3` 启动会直接报 `environment: ...` 并退出 2，不会误报测试失败。
- 其他工具（仅记录，测试隔离环境不依赖正式 Renorm 安装）：git 2.54.0 (Apple Git-157)，bash 3.2.57，zellij 0.46.1，tmux 3.8a，nvim 0.13.0，node v26.15.1，npm 11.21.3，pdftotext 26.12.0。重构前显示实现通过 `ctypes` 加载 macOS 的 Homebrew `utf8proc` 动态库。
- 重构前持久格式声明（作为后续 breaking change 对照）：`CONFIG_VERSION=2`，`DEPENDENCY_SCHEMA_VERSION=3`，`INDEX_VERSION=3`，`STATUS_VERSION=3`。

重构前 `HEAD=f8debc7` 的清单 SHA-256（完整机械记录也在最终 `final-baseline.json` 的 `metadata.manifest_sha256`）：

| 文件 | SHA-256 |
| --- | --- |
| `deps/catalog.json` | `f232392f581b68a2fd3e07382a89547161b420d29eda0a868ea43d0a2d9e755b` |
| `deps/compatibility.json` | `d002fc2a053a95d4e66512693796f37c7a8ede1df7c8312f9ecbebbb6d015df0` |
| `deps/tools.json` | `c93dfb0b0d2bfee6297d9f0a2bbfe9978c7986aee09be61b985a100313013e92` |
| `deps/apt.txt` | `61ba20e631fa433634faf259a1868a0552176d4fad2530f0b3f029f3ce6f711f` |
| `deps/mason.txt` | `a0b2e319eb26d938d975883b59ca4f902ff53cec32dd2289d505eae005347179` |
| `deps/mason-optional.txt` | `a9d1f7cb803b9d2744d265a6754ff84bba4c0b322cdb4ad5d23ad97b0fb09f05` |
| `scripts/release-files.txt` | `14d06a076cefdf8d912854669e725b0dbacbbb50982603e1a53aa8d8229aaf5b` |
| `scripts/package_release.py` | `66a54bb6047c5d6e2691a102dda4bab06ef5e8e04fa06511e7dd00e1a21428f5` |

新增测试文件的 SHA-256（Ubuntu 拉取后可核对）：

```text
f0ee2585961e48f0137a643b1cd26276ce8da8688f43f9e1a4c0a8c516e9207a  tests/refactor_isolation.py
807513bb142282c8c095f56b56545c0a2dd79fccd48853b77cb27a9372a660d9  tests/refactor_baseline.py
54549b3d5593e9c749ea0c9ba83a071ad2aa518c6daf83c2612c3b24c86ee199  tests/refactor_contracts.py
35a7b549bde1805e8f1b49bf255089cee602719fce48e0ff8779d2613b34cba4  tests/refactor-display-baseline.json
```

## macOS 可复现命令

```bash
cd "$(git rev-parse --show-toplevel)"
# 本次用 RENORM_BASELINE_PYTHON 指向本机已有 uv 缓存的 CPython 3.12.16
# 其他 Mac 请指向已安装的 Python 3.11+，不要使用默认的旧系统 python3
PY="${RENORM_BASELINE_PYTHON:-python3}"
"$PY" --version

# 必需契约（步骤 1 已启用的 15 项 + 隔离设施自检）
"$PY" -B tests/refactor_contracts.py

# 现有 10 个单元套件；每个套件使用独立临时 HOME/XDG/TMPDIR 和进程组
"$PY" -B tests/refactor_baseline.py --timeout 300

# 只读观察全部 86 条契约相对旧实现；mismatch 是预期差异，error 才是探针/环境异常
"$PY" -B tests/refactor_contracts.py --observe
```

本次实际完整运行还带了 `--json`/`--log-dir` 保存结果；可加 `--suite NAME` 重跑单个套件。隔离运行只对子进程设置临时环境，不读取或写入正式用户状态；`tests/refactor_contracts.py` 的文件探针也都在新建临时目录中的假应用对象上操作。

## 现有测试基线结果（macOS 最终完整复跑）

命令：`.../python3.12 -B tests/refactor_baseline.py --log-dir <temp>/final-logs --json <temp>/final-baseline.json`。10 个套件全部退出 0；首次运行与最终完整复跑计数相同（中间仅整理新增测试代码）。

| 套件 | unittest 结果 | Ran | 通过（非 skip） | skip | 最终耗时 |
| --- | --- | ---: | ---: | ---: | ---: |
| configuration | OK | 42 | 40 | 2 | 0.714s |
| dependencies | OK | 52 | 52 | 0 | 25.929s |
| distribution | OK | 75 | 75 | 0 | 54.609s |
| maintenance | OK | 189 | 187 | 2 | 24.307s |
| manager | OK | 174 | 174 | 0 | 20.112s |
| python-runtime | OK | 12 | 12 | 0 | 1.422s |
| project-unit | OK | 102 | 102 | 0 | 5.142s |
| platform-contract | OK | 13 | 13 | 0 | 4.017s |
| settings | OK | 35 | 35 | 0 | 0.768s |
| validation | OK | 52 | 47 | 5 | 6.883s |
| **合计** | **10/10 套件通过** | **746** | **737** | **9** | **约 134s** |

- **产品失败：0**（无 failure/error，所有套件 exit 0）。
- **环境/隔离导致的未执行（skip，不计为通过）**：9 个测试依赖正式安装运行时的已选 Neovim/LuaLS 资产，而基线刻意只在隔离临时 HOME 中运行，没有把正式运行时暴露给测试：
  - `configuration` 2：`test_legacy_component_defaults_match_neovim`、`test_documented_no_backup_removal_clears_only_legacy_records`（均因隔离下无已配置可用的 Neovim/runtime assets）。
  - `validation` 5：`test_private_mason_tool_enables_live_preview_consumer`、`test_independent_contexts_keep_their_own_consumers`、`test_editor_consumers_respect_effective_availability`、`test_editor_consumers_do_not_fallback_without_checked_commands`、`test_python_generated_mason_wrappers_work_in_lua_consumers`（均因隔离下 `nvim_command()` 找不到已配置 Neovim）。
  - `maintenance` 2：`test_pinned_lua_package_relocates_after_staging_promotion`、`test_existing_pinned_lua_package_is_repaired_without_reinstall`（隔离下未提供 `RENORM_DATA` 的已安装 pinned LuaLS 包）。
- 以上 skip 是环境边界，不是产品失败；本次步骤 1 不要求运行真实终端/宿主机集成验收。未运行的更重测试（`project-darwin.py`、`project-host.py`、`workspace-ui.sh`、`user-config.sh`、真实终端 clipboard/Unicode 交互）需要已部署运行时/真实终端，留待对应实现步骤/最终双平台验收；未在本次 macOS 基线宣称它们通过。测试过程中没有访问网络、没有更新上游依赖、没有正式构建发布制品。

## 契约结果与旧实现差异

### 步骤 1 必需集合：15/15 通过

- `BASE-DISPLAY-GOLDEN`：25 个样本、10 组截断/尾截断/wrap、6 组表格与旧实现冻结输出完全一致。
- 8 个 `PROV-8-*`：选定 Provider × Shared 可兼容性 × Private 是否健康的 8 种组合；旧 `Dependencies.resolve` 只用选定 Provider，不跨 Provider 回退；Shared/PATH 首位规则正确。
- `PROV-SHARED-LEADING-INCOMPATIBLE`、`PROV-SHARED-PATH-FIRST`：Shared 首个不兼容不跳过；多个兼容按 PATH 首个。
- `BASE-FORMAT-MALFORMED-UNCHANGED`、`BASE-FORMAT-INVALID-POLICY-UNCHANGED`、`BASE-FORMAT-LEGACY-ROOT-UNCHANGED`：损坏 JSON、非法 Provider 值、历史 v1 均只读拒绝且文件字节不变。
- `LOCK-MAINTENANCE-EXCLUSIVE-BASELINE`：真实跨进程验证维护锁持有时第二个进程阻塞，释放后才取得；原有跨进程维护互斥是已接受的基线。
- `HARNESS-ISOLATION` 自检通过：临时 HOME/XDG/TMPDIR、指向 runner 解释器的临时 `python3`、自有子进程组的 `SIGKILL`/回收有效。运行后无残留 `tests/__pycache__`（已清理本次 `py_compile` 产生的 3 个 pyc）。

### 全量只读观察（不作为必需通过集合）

`python -B tests/refactor_contracts.py --observe` 结果：共 **86** 条，其中 **26** 条有可执行探针（15 条步骤 1 必需；7 条未来差异；4 条旧实现已符合的未来契约），其余是显式决策表/旧代码与现有测试证据。状态汇总：`conforms=24, mismatch=34, partial=23, not-probed=5, error=0`。另有 `HARNESS-ISOLATION=conforms` 不计入 86 条。

| 归属步骤 | 契约数 | conforms | mismatch | partial | not-probed | 范围 |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 15 | 15 | 0 | 0 | 0 | 显示快照、Provider 组合/顺序、现有只读格式拒绝、现有维护锁 |
| 4 | 4 | 0 | 1 | 3 | 0 | 独立活动证据/Manager 不依赖 |
| 5 | 6 | 0 | 3 | 1 | 2 | 启动与维护共同锁、崩溃前登记 |
| 6 | 7 | 0 | 5 | 1 | 1 | Private 记录/健康/所有权、记录格式声明 |
| 7 | 13 | 5 | 8 | 0 | 0 | 完整配置 v3、显式 Provider、初始化、v2 拒绝、配置与 Provider 独立性 |
| 9 | 6 | 0 | 4 | 2 | 0 | 首次安装/额外安装共享计划数据 |
| 10 | 11 | 1 | 5 | 4 | 1 | Install/Repair/Uninstall、警告、活动保护 |
| 11 | 11 | 3 | 2 | 6 | 0 | Upgrade 记录维护、Catalog 删除、格式预检、回滚 |
| 12 | 3 | 0 | 1 | 2 | 0 | Clean 语义与活动保护 |
| 13 | 9 | 0 | 5 | 3 | 1 | 独立 Manager、Overview/Review 派生警告、并发 Manager |
| 14 | 1 | 0 | 0 | 1 | 0 | 额外安装变化后的重新确认 |

**可执行探针直接观察到的未来步骤 mismatch（7 条，均为预期架构差异，不是本次改动引入的回归）**：

- 步骤 7：旧 `Catalog.normalized` 拒绝完整显式 v3（`CFG-V3-COMPLETE-ACCEPTED`）；接受缺失 Provider 并由静态默认推导（`CFG-MISSING-PROVIDER-REJECTED`）；接受未知顶层字段（`CFG-UNKNOWN-FIELD-REJECTED`）；默认/预设配置持久化 `preset`（`CFG-PRESET-NOT-PERSISTED`）；初始配置只有 `overrides={}` 不是完整映射（`CFG-INITIALIZER-FILLS-ALL-MISSING`）；旧代码接受自己当前 v2（`FMT-CONFIG-OLD-READ-REJECT`，这是切换新格式后必须只读拒绝旧 v2 的跨版本预期差异，不是旧代码 bug）。
- 步骤 10：活动报告存在 live workspace 时，旧 `renorm_maintenance.install`（未开启 prune）仍会调用安装器（`ACT-INSTALL-BLOCKED`）。

**决策表/现有测试与源码证据标记的 mismatch（27 条手工证据，未伪装成已执行完整端到端测试）**主要对应：

- 步骤 6/10/12：旧实现没有单一 Private 安装记录/健康模型；Provider/Feature/绑定/所有权分散；Install 与 Repair 共用旧流程；旧测试明确编码 Uninstall 级联依赖及 Clean 按 Provider/“未使用”清 Private copy，这些是最终方案要移除的旧语义（`plan.md` §4.1、§7.5 取代旧测试行为，后续对应步骤应更新契约测试和实现，而不是把旧测试继续当最终目标）。
- 步骤 7/10/11/13：配置 apply 走安装计划；活动期间 Feature/Python 配置写入没有统一 idle gate；Provider 切换会刷新/改绑定；旧警告由 missing/duplicate/unavailable feature 等派生，不是新 Overview/Review/Uninstall 规则；旧 Upgrade 按 legacy selected/policy/ownership 协调，不是完整 Private 记录。
- 步骤 9/11：CLI 只有通用 `Plan name:` 行，Manager 解析/显示通用 Install Dependencies，没有共享的结构化“用户目标 vs 额外安装”数据、类型、依赖链和升级新增 Core 高关注度披露。
- 步骤 5：旧启动只用项目索引锁和 preflight，未把从空闲到首个运行时纳入 `renorm_maintenance.locked`；旧测试甚至期望 preflight 在恢复前释放维护锁。`LOCK-CRASH-BEFORE-REGISTRATION` 和 `LOCK-NO-REENTRANT-INTERNAL` 标为 not-probed，等步骤 5 实现时启用故障注入验证。
- 步骤 4/13：旧入口在选 Python 前就导入完整应用，`activity(app)` 仍调用 `app.manager()`；无 Core 独立 Manager/no-Manager-activity 尚未实现。活动证据旧代码已有直接 socket 检查等部分能力，标为 partial，不宣称已通过最终矩阵。
- `partial`（23 条）和 `not-probed`（5 条）不是通过：分别表示旧实现只有部分设施、或规则属于尚未存在的机制/仅登记决策表；对应步骤启用时必须以最终实现重跑，失败就属于该步骤实现问题。

**现有产品问题区分**：macOS 现有测试无失败；上述目标差异全部对应 `plan.md` 明确要求后续步骤替换的旧架构行为，不把它们叫作现有产品回归。唯一实际遇到的环境问题是系统默认 Python 3.9.6 不兼容，已用显式隔离的 3.12.16 复现；9 个环境 skip 不计通过。

## Ubuntu 重构前基线验收结果（2026-12-25，实际执行）

- 机器与平台：`Ubuntu 26.04.1 LTS` / `Linux 7.0.0-56-generic x86_64`（ThinkBook-16p-XuXing）；与 macOS 的平台差异已逐项区分。
- checkout：`HEAD=69ac65588644b0aedb1d27385eeeced80229a474`，`HEAD^=f8debc7fa17c3e610209f632671e7972962a4404`，工作区开始/结束时干净；`git ls-files` 核对三份根目录文档和四个测试文件受追踪（7 个）；4 个测试文件 SHA-256 与上表完全一致。
- 工具链：`/usr/bin/python3` = Python **3.14.4**（`tarfile.data_filter=True`），`libutf8proc.so.3` 可被旧显示实现通过 `ctypes.util.find_library("utf8proc")` 找到；git 2.53.0，bash 5.3.9，nvim 0.11.6，zellij 0.46.1（`~/.local/bin`，隔离测试 PATH 会移除用户私有目录），tmux 3.6，node v24.21.0，npm 11.19.0，pdftotext 26.01.0。本机无 `zsh`，导致下列 1 个既有测试按自身条件跳过。
- 所需重构前格式常量与 macOS 一致：`CONFIG_VERSION=2`，`DEPENDENCY_SCHEMA_VERSION=3`，`INDEX_VERSION=3`，`STATUS_VERSION=3`；8 个清单 SHA-256 与上表完全一致（见 `baseline.json.metadata`）。
- 报告目录（隔离保留，可审核后删除）：`/var/tmp/rt-step1-ubuntu.2q2uAx/`。

执行与结果：

| 检查 | 命令 | 实际退出码/结果 | 报告文件 |
| --- | --- | --- | --- |
| 步骤 1 必需契约 + 隔离自检 | `python3 -B tests/refactor_contracts.py --json <report>/contracts-required.json` | **exit 0**；`OK: 15 required contract(s) passed at steps [1]`；JSON `required=15, failures=[]`；`HARNESS-ISOLATION` PASS | `contracts-required.txt`, `contracts-required.json` |
| 现有 10 个单元套件 | `python3 -B tests/refactor_baseline.py --timeout 300 --json <report>/baseline.json --log-dir <report>/logs` | **exit 0**；10/10 套件 `passed`，无 failure/error/timeout | `baseline.txt`, `baseline.json`, `logs/` |
| 只读旧实现观察（全量 86 条契约） | `python3 -B tests/refactor_contracts.py --observe --json <report>/contracts-observe.json` | **exit 0**；`SUMMARY conforms=24, mismatch=34, not-probed=5, partial=23`；`error=0`；与 macOS 分步骤统计完全一致 | `contracts-observe.txt`, `contracts-observe.json` |

Ubuntu 单元套件实际计数（`Ran 746`，非 skip 通过 **733**，skip **13**，failure/error **0**，总耗时约 112.5s）：

| 套件 | unittest 结果 | Ran | 通过（非 skip） | skip | 耗时 |
| --- | --- | ---: | ---: | ---: | ---: |
| configuration | OK | 42 | 40 | 2 | 0.392s |
| dependencies | OK | 52 | 52 | 0 | 0.501s |
| distribution | OK | 75 | 74 | 1 | 74.346s |
| maintenance | OK | 189 | 187 | 2 | 12.811s |
| manager | OK | 174 | 173 | 1 | 15.823s |
| python-runtime | OK | 12 | 12 | 0 | 1.198s |
| project-unit | OK | 102 | 102 | 0 | 3.723s |
| platform-contract | OK | 13 | 11 | 2 | 1.987s |
| settings | OK | 35 | 35 | 0 | 0.995s |
| validation | OK | 52 | 47 | 5 | 0.758s |
| **合计** | **10/10 套件通过** | **746** | **733** | **13** | **约 112.5s** |

Ubuntu 的 13 个 skip 均经 verbose 复跑核对原因（日志保存在 `<report>/verbose-logs/`），不是产品失败：

- **隔离环境未提供正式运行时资产（9 个，与 macOS 同类边界）**：`configuration` 2 个（缺少已配置的 Neovim/runtime assets）、`validation` 5 个（缺少已配置的 Neovim）、`maintenance` 2 个（隔离环境未安装 pinned LuaLS 包）。
- **环境缺少工具（1 个）**：`distribution.test_zsh_sessions_leave_the_application_artifact_unchanged` 跳过，原因是本机未安装 `zsh`（测试自身 `skipUnless(shutil.which("zsh"))`）；不是代码失败，也未安装系统包。
- **平台能力差异（1 个）**：`manager.test_sgr_mouse_fallback_delivers_both_wheel_directions` 跳过，原因是当前 curses 已原生提供 wheel-down 支持（`curses supplies native wheel-down support`），无需走 SGR fallback。
- **平台差异（2 个）**：`platform-contract` 中 2 个 Darwin 专用测试在 Linux 按 `skipUnless(host.DARWIN)` 跳过。
- 产品失败：**0**。Ubuntu 基线没有发现实际产品失败或与基线清单不一致；34 条观察 mismatch 与 macOS 一样全部是 `plan.md` 已登记的旧架构预期差异（其中步骤 1 必需 15 条全部 conforms），不是回归。未运行的更重测试（真实终端 PDF/Git/语言服务/Preview、宿主集成脚本、完整双平台验收）仍留待对应实现步骤和最终步骤 15，不在本次宣称通过。

## 隔离与正式环境未修改核对

- macOS：基线运行前对正式用户路径做内容/元数据指纹：`~/.config/renormterm`、`~/.local/state/renormterm`、`~/.local/share/renormterm`、`~/.local/share/renormterm-app`、`~/.local/bin/renorm`（symlink）、`~/.bashrc`、`~/.zshrc`、`~/.profile`、`~/.local/state/nvim`、`~/.local/share/renormterm-app/versions`。运行全部现有套件、显示快照、契约和锁探针后重新计算：**10 个路径 checked，0 changed**。
- Ubuntu：验收前后对同一组正式路径（本机 `~/.zshrc` 不存在，记录为 MISSING）生成元数据快照 `formal-before.txt`/`formal-after.txt`（各 25881 行，含路径、类型、权限、大小、mtime、symlink 目标），`diff` 为空：**0 changed**；验证期间未执行 `scripts/deploy-local.sh`、`install.sh`、`renorm manage upgrade/deploy/install/clean/uninstall` 或任何正式部署/迁移命令，也未安装/更新系统包。测试仅使用隔离临时 HOME/XDG/TMPDIR 和临时目录，所有子进程组由运行器创建并回收。

## 保留的临时验收材料

两个平台的诊断材料分别保留在各自机器任务私有临时目录（不属于正式用户状态或仓库，可在审核完成后安全删除）：

- macOS：`rt-step1-baseline/` 包含 `formal-before.json`/`formal-unchanged.txt`、最终 `final-baseline.json` 和 `final-logs/`、`contracts-required.json`、`contracts-observe.json`/`.txt`。
- Ubuntu：`/var/tmp/rt-step1-ubuntu.2q2uAx/` 包含 `formal-before.txt`/`formal-after.txt`/`formal-diff.txt`、`contracts-required.txt`/`.json`、`baseline.txt`/`.json`、`logs/`、`verbose-logs/`、`contracts-observe.txt`/`.json`。

所有测试自有临时 HOME/XDG/worktree/进程已清理；没有后台测试进程残留。这些目录仅用于审核诊断，不进入 Git，不是运行时或发布所需资源。

## 剩余工作与后续

1. **步骤 1 已完成**：macOS 与 Ubuntu 重构前基线验收全部通过，实际结果已回填上文；本次回填 checkpoint 已提交并推送到 `origin/refactor/dependency-model`，实际 commit hash 以 `git log -1` 为准。
2. **等待人工审核**：审核人核对本记录与测试文件后指示下一步；不要自动进入步骤 2（Unicode 自包含），不进行部署、合并或正式环境修改。
3. 后续各步骤启用自己负责的契约集合（更新 `ENABLED_STEPS` 并补真实断言，不自动 ignore/跳过），不得在步骤 1 提前实现。

## Ubuntu 重构前基线验收步骤与预期（已执行，留作原始记录）

以下操作已在 Ubuntu 验收环境实际执行，结果见上文“Ubuntu 重构前基线验收结果”；保留原始步骤供复核。测试运行器自身会隔离 `HOME`、`XDG_*`、`TMPDIR` 和子进程，但请使用专用验收用户/临时目录，不要在其上部署正式 Renorm 或把正式用户私有状态作为测试输入。

1. **准备 Ubuntu 验收 checkout**：从已推送的 `origin/refactor/dependency-model` 直接拉取本次 checkpoint 提交（其父提交为重构前基线 `f8debc7fa17c3e610209f632671e7972962a4404`）。无需再从 macOS 复制未跟踪测试文件；三份根目录文档和四个测试文件都应由 Git checkout 得到。可使用新 clone 或已有 checkout 的 fast-forward：

```bash
# 新 checkout（目录可自定）；或进入已有 checkout 后拉取同一分支
git clone --branch refactor/dependency-model --single-branch \
  https://github.com/xuxing-ppp/RenormTerm.git /path/to/RenormTerm
cd /path/to/RenormTerm
# 已有 checkout 使用：git fetch origin refactor/dependency-model && git switch refactor/dependency-model && git pull --ff-only
```

2. **核对工具链与 checkpoint 内容**：

```bash
cd /path/to/RenormTerm
git log -1 --oneline   # 本次 checkpoint；不代表步骤 1 完成
test "$(git rev-parse HEAD^)" = f8debc7fa17c3e610209f632671e7972962a4404
git status --short     # 预期无输出（干净工作区）
test -z "$(git status --porcelain)"
git ls-files plan.md stages.md progress.md \
  tests/refactor_isolation.py tests/refactor_baseline.py \
  tests/refactor_contracts.py tests/refactor-display-baseline.json | wc -l   # 预期 7
# 选择已存在的 Python 3.11+（系统 python3 或已有 3.12/3.13；不要临时升级/替换系统 Python）
PY=python3
"$PY" --version
"$PY" -B - <<'PY'
import ctypes, ctypes.util, curses, fcntl, ssl, sys, tarfile
assert sys.version_info >= (3, 11), sys.version
assert hasattr(tarfile, "data_filter")
print(sys.executable, sys.version.split()[0], "utf8proc=", ctypes.util.find_library("utf8proc"))
PY
# 旧显示实现需要系统 libutf8proc3（重构前基线依赖；若 find_library 为 None，先由验收管理员提供该包）
command -v git
sha256sum tests/refactor_isolation.py tests/refactor_baseline.py \
  tests/refactor_contracts.py tests/refactor-display-baseline.json
```

预期：`HEAD^` 为 `f8debc7fa17c3e610209f632671e7972962a4404`，当前提交是本次文档与测试 checkpoint；工作区干净；`git ls-files` 计数为 7，三份根目录文档和四个测试文件均受追踪；Python ≥3.11 且 `data_filter` 可用；`utf8proc` 非空（Ubuntu 上通常 `libutf8proc.so.3`）；4 个测试文件 SHA-256 与上表一致。若 Python 过旧、缺少 `libutf8proc3` 或工具缺失，这是环境失败，记录实际输出，不要用失败结果声称基线通过。

3. **执行必需契约、完整现有单元套件、只读旧实现观察**（报告放隔离的 `/var/tmp` 临时目录；可保留供审核）：

```bash
set -u
cd /path/to/RenormTerm
PY=python3   # 已确认 ≥3.11 的现有解释器；也可显式写已有 /usr/bin/python3.12
report_dir=$(mktemp -d /var/tmp/rt-step1-ubuntu.XXXXXX)
echo "Ubuntu report: $report_dir"
uname -srmo
"$PY" --version

# 1) 步骤 1 必过契约 + 隔离设施自检：必须 exit 0
"$PY" -B tests/refactor_contracts.py | tee "$report_dir/contracts-required.txt"
echo "contracts_exit=${PIPESTATUS[0]}"

# 2) 现有 10 个单元套件：逐个独立临时环境，必须 exit 0；全量跑约 2–3 分钟
"$PY" -B tests/refactor_baseline.py --timeout 300 \
  --json "$report_dir/baseline.json" --log-dir "$report_dir/logs"
echo "baseline_exit=$?"

# 3) 只读旧实现观察：exit 0 且 error=0；mismatch 是预期差异
"$PY" -B tests/refactor_contracts.py --observe \
  --json "$report_dir/contracts-observe.json" \
  > "$report_dir/contracts-observe.txt"
echo "observe_exit=$?"
tail -1 "$report_dir/contracts-observe.txt"
```

预期结果（同一 `f8debc7` + 本次测试文件的基线；耗时会随机器不同）：

- 必需契约：exit 0；最后一行 `OK: 15 required contract(s) passed at steps [1]`；`contracts-required.json` 为 `"required": 15, "failures": []`；`HARNESS-ISOLATION` PASS。
- 基线：exit 0；10 个套件全部 `passed`，无 `failed`/`timeout`。预期计数：configuration ran 42/skipped 2（通过40），dependencies 52/0，distribution 75/0，maintenance 189/skipped 2（通过187），manager 174/0，python-runtime 12/0，project-unit 102/0，platform-contract 13/0，settings 35/0，validation 52/skipped5（通过47）。合计 Ran 746、非 skip 通过 737、skip 9、产品 failure/error 0。若 Ubuntu 平台使某个 skip 原因变化，应记录实际明细；任何非零退出或 failure 必须先归因（环境 vs 产品/平台基线问题），不能掩盖。
- 只读观察：exit 0；`SUMMARY conforms=24, mismatch=34, not-probed=5, partial=23`，`error=0`。34 个 mismatch 是上表和 `contracts-observe.json` 中登记的旧架构差异（其中 7 条含可执行探针，其余是源码/现有测试证据的决策表），不是需要本次修复的失败。如果出现 `error`，通常是探针环境/Debug 问题（退出 2），保留诊断并排查，不要计入预期差异。
- 验收命令本身不执行 commit、push、部署、安装、升级、系统包安装或对正式用户数据的写入；测试运行器只使用隔离临时目录。如果验收机本来有正式 Renorm 安装，可在运行前后另行比对 `~/.config/renormterm`、`~/.local/state/renormterm`、`~/.local/share/renormterm*` 的文件内容/元数据，预期不变。

4. **验收结果回填（已完成）**：Ubuntu 版本/架构、Python 路径/版本、4 文件 SHA 核对、三项实际退出码/计数/日志路径已回填到上文“Ubuntu 重构前基线验收结果（2026-12-25，实际执行）”；13 个 skip 已逐项区分隔离环境、缺少工具和平台差异，产品失败为 0。步骤 1 已标记完成，等待人工审核；不要自动开始步骤 2。
