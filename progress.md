# RenormTerm 重构进度

最后更新：2026-12-26（未知 Mason 残留导致 Manager Packages 报错的根因修复 `c9ef18b` 及最新最终制品 macOS/Ubuntu 双平台隔离真实烟雾验收完成；步骤 15 历史记录保留，本进度回填提交以 `git log -1` 为准；未部署、未合并至 `dev`/`main`）

## 当前状态

- 工作分支：`refactor/dependency-model`；步骤 1 回填提交为 `f740618`（父提交为基线/测试设施 checkpoint `69ac655`）。步骤 2 初始实施提交为 `341f0bf`，审查收尾修正提交为 `c92531c`，审查记录提交为 `06716a4`，Ubuntu 验收提交为 `6e870ed`。步骤 3 初次 macOS 实现提交为 `65ccd0c`，进度回填提交为 `a236ea5`；启动性能修正与修订文档提交为 `b97ce78`（`b97ce78c70f968e6523143b5b8a85d467902379e`），单探针模式统一整理提交为 `831f74d`（`831f74db5880b046196dc6c011371a496f3f3e23`），最终性能结果记录提交为 `d5d6d22`。步骤 4 初次 macOS 实现与测试提交为 `b8aa3f5`（`b8aa3f5e5ce62a6d0f8a624abe4c0ae33f2fd994`），初次进度回填为 `5b01205`；审查后简化修正提交为 `fe97647`（`fe9764729bf4980b6ba79c7a80e152a233a2c7de`），进度回填为 `6553887`；步骤 4 审查收尾修复提交为 `6e113df`（`6e113df1e9531a2e48b5925ded7aa8665c017d65`），进度回填为 `f985e8e`；boot UUID 校验收尾提交为 `440a6fc`（`440a6fc49078eb659abb71cb394d04b3871d65f1`），进度记录为 `86456f7`；步骤 4 实机问题最小修复与 Ubuntu 专项验收提交为 `3079cae`，进度回填为 `16141e9`；最终收尾实现提交为 `4adbfd4`（`4adbfd48a5e2d781a4b68562bb98508bb79b375f`），进度回填为 `72dba99`。步骤 5 实现提交为 `d0bb1c0`（`d0bb1c086970b4958ef9b33c7bf6caf8647c40a6`），本次进度回填提交自身 hash 以 `git log -1` 为准。
- **步骤 1：固定基线和最终契约 — 完成（2026-12-25，已通过人工审核）。** macOS 与 Ubuntu 重构前基线验收均已完成，实际结果见下文历史记录。
- **步骤 2：Unicode 自包含 — 完成（2026-12-25）。** macOS 实施、审查收尾、相关测试及最后轻量审查完成；Ubuntu 专项验收已执行并通过：必需契约 19/19、Unicode 套件 15/15、完整 11 套件通过、本地构建制品 verify 成功且不访问系统 utf8proc，内置 wcwidth 0.9.6（Unicode 18.0.0）源码、数据、README 与许可证完整分发；详细结果见“步骤 2：Unicode 自包含”章节。
- **步骤 3：Python 薄入口与解释器选择 — 完成（2026-12-25，等待人工审核）。** `bin/renorm` 旧语法薄入口先选择并验证兼容解释器，再加载 `bin/renorm_app.py` 完整应用；运行时采用重构前的轻量能力探测，源码语法兼容性由开发测试和发行构建校验；Auto 普通启动按优先级惰性探测候选，Manager/状态保留完整枚举；Auto、Explicit、`RENORM_PYTHON`、维护替代边界、工作区子进程解释器和部署清单移除均完成；macOS 必需契约 27/27、11 套件 11/11、只读观察 `error=0`；Ubuntu 必需契约 27/27、python-runtime 23/23、完整 11 套件 11/11（Ran 774，非 skip 761，skip 13）、只读观察 `error=0`，并完成本地制品隔离构建/校验、安装后入口/符号链接、真实解释器路径、Auto/Explicit/`RENORM_PYTHON`、维护替代及清单字段验证，详见下文步骤 3 章节及保留报告。
- **步骤 4：独立活动证据 — 最终收尾完成（2026-12-25，等待人工审核）。** `renorm_activity.activity` 直接从拥有的会话 socket、客户端记录与真实进程启动身份、Private 持久终端 socket / `tmux-owner.json` / 生产者进程、Linux `/proc` 作用域、项目索引与后端证据分类为 `active` / `inactive` / `unknown`，维护阻止不依赖 Core/Manager、不执行受管工具；`renorm ls` 正常路径恢复复用 Zellij/tmux 只读查询，持久终端数量按真实存活会话过滤过期索引记录（不写索引），仅在工具不可用时回退到直接证据作保守判断。Preview 作为工作区 Zellij pane 已被工作区/持久终端证据覆盖，不再做独立 PID/mtime 判断；索引 `operations` 与过期记录不阻止；只有确实无法验证的自有资源（损坏/不可读身份、权限错误、异常文件类型等）才 Unknown 并报告具体原因；合法但 PID 启动身份不同判旧记录 Inactive，损坏的启动身份格式判 Unknown；boot ID 校验规范 UUID 格式，无效格式判 Unknown，仅合法但不同的 UUID 判旧启动记录 Inactive。删除旧 Manager 活动代理、`Manager.client_snapshot`、`_settle_terminals`、Manager mixin `activity_scopes`、`renorm_platform.preview_ended`、`renorm_process.start_epoch`；`Manager.locked` 复用共享索引校验，维护调用方使用新 `blocks`/状态。macOS 实机验收发现两项问题并已最小修复：tmux backend 存活时不再把索引中的过期终端记录当作存活终端；Zellij 只扫描 `contract_version_*` 会话 socket 并通过真实 server 进程 `--server`/`ZELLIJ_SESSION_NAME` 映射会话名，忽略 Neovim RPC 与 `api`/`web_server_bus` 等内部 socket。最终收尾恢复 `renorm ls` 正常只读工具查询并保留工具不可用时的直接证据回退；macOS 必需契约 31/31、`activity` 19、`project-unit` 104、完整 12 套件 12/12（Ran 795，非 skip 786，skip 9）、只读观察 `conforms=41, mismatch=33, not-probed=5, partial=20` 且 `error=0`，真实隔离制品三阶段验收与 Ubuntu 31/31、`activity` 19（skip 1）、`project-unit` 104、`maintenance` 189 及真实 tmux/scope 复验通过；未进入步骤 5，未部署至正式环境，未合并分支。
- **步骤 5：启动与维护共同锁 — 完成（2026-12-25，等待人工审核）。** 复用既有维护独占锁：`renorm_maintenance.exclusive` 是 `locked()` 与启动共用的唯一独占 state 目录锁，`renorm_managed.workspace_start` 由共享锁改为同一独占锁（保留中断激活/包事务检查且不触发维护恢复）；`Manager.ensure_ui`（含 macOS 覆盖路径）通过 `_prepare_ui` 在锁内完成依赖验证、UI 启动、等待可独立观察的活动证据与索引登记；`Manager.open` 在锁内执行预检与项目发现后才进入 UI 启动；`Manager.new_terminal` 统一经 `_new_terminal` 在锁内启动/登记持久终端；长时间交互客户端不持锁。不保存“启动中”标记、不以超时推定安全、不新增另一套锁服务、不改步骤 4 活动检测、不提前实现步骤 8 执行计划。macOS 必需契约 37/37、新增 `startup-lock` 7/7、完整 13 套件 13/13（Ran 802，非 skip 793，skip 9）、只读观察 `conforms=46, mismatch=30, not-probed=3, partial=19` 且 `error=0`；Ubuntu 必需契约 37/37、`startup-lock` 7/7（真实跨进程 flock 竞争、SIGKILL 终止进程、创建后登记前故障注入 `exit 91/92`、残留 socket 不构成活动、真实 `/proc` 扫描）、`activity` 19、`project-unit` 104、`maintenance` 189、`manager` 175 及观察 `error=0` 均通过，正式路径 10 项前后快照 diff 为空；详见“步骤 5：启动与维护共同锁”章节。未进入步骤 6，未部署，未合并分支。
- **步骤 6：Private 记录、健康和所有权 — 完成（2026-12-25，等待人工审核）。** 新增唯一权威 `bin/renorm_private.py`（`private-installations.json`，schema 4）保存安装意愿、后端/位置、受管文件内容摘要/权限/符号链接、版本、发布 pin 和 Mason 收据证明；健康按记录、真实文件与当前规格分类为未安装/健康/缺失/损坏/不完整/pin 或收据异常/所有权不明/待确认/无记录残留，完全不读取 Provider/Feature/执行引用。`DEPENDENCY_SCHEMA_VERSION` 升至 4；`runtime/dependencies.json` 只保留执行用 `schema`+`selected`，删除 `mason-selected.txt` 与旧 `verified/releases` 字段，bootstrap 从记录派生 Mason 安装意愿；旧 runtime schema 3、旧 Private 记录 schema/损坏/符号链接/未知字段以及 `state/dependencies.json` 旧 Private 字段只读拒绝且不覆盖。保留安装、Manager 配置 Apply、显式 Private 修复/卸载使用记录并在 managed activation 中原子写入；Provider 配成 Shared 时显式 Private 维护仍可用，待确认和残留不会被自动修复或认领。`manage upgrade`/`_apply-upgrade`、不同版本 `manage deploy` 以及 `manage clean`/Manager Clean 入口因尚未迁移到记录格式已撤下；恢复步骤为步骤 11（Upgrade/Catalog/格式）和步骤 12（Clean）。macOS 必需契约 44/44（步骤 1–6）、聚焦 11 套件 11/11（336 Ran，非 skip 334，skip 2）、只读观察 `conforms=53, mismatch=25, not-probed=2, partial=18` 且 `error=0`，本地制品 build/verify 通过；Ubuntu 必需契约 44/44、`private-records` 20、`private-maintenance` 6、`dependencies` 52、`configuration` 42（skip 1）、`project-unit` 104、观察 `error=0`，详见“步骤 6：Private 记录、健康和所有权”章节。未部署、未进入步骤 7，未修改步骤 4/5。
- **步骤 7：配置 v3 和显式 Provider — 完成（2026-12-25，等待人工审核）。** `CONFIG_VERSION=3`：配置顶层仅 `version/features/languages/dependencies/python`，Feature/组件/每个适用 Catalog 依赖的 `dependencies.providers` 必须完整显式，值仅 `private/shared` 且 Private 须有发布或 Mason 后端；缺失/未知字段、缺失 Provider、不支持后端、损坏 JSON、符号链接、旧 v2 均只读拒绝不覆盖。删除持久 `preset/overrides/custom/inherited`、`Catalog.normalized` 默认补齐与静态运行时 Provider 回退；`initialize_providers` 仅首次安装/升级新增项填缺失（明确值保留；其余 Auto：兼容 Shared 优先→支持 Private→显式 Shared 不可用，不安装软件）。Feature、Provider、Python 修改仅保存完整配置；Manager Apply 取维护锁、要求无活动并按快照/摘要重审，不触发安装/修复/记录或绑定改写；CLI `--dep`/Feature 配置变更走同一配置 only 路径；`manage python` 保留独立写入。同步完成用户补充的架构简化：`plan.md`/`stages.md`/实现/契约统一为“独占专属安装目录边界即 Private 所有权”，记录 schema 升至 5、保存健康摘要而非逐文件所有权证明；Install/Repair 可覆盖专属目录（含无记录残留/内容不匹配），单包 Uninstall 删除完整专属目录含额外文件及记录/入口，整体卸载删除全部 Private 目录含无记录 Mason 包且不依赖记录/健康/Mason 所有权，移除 `_unowned_uninstall_mason`、阻断字段/提示/预检及文件级所有权保护；保留路径边界、符号链接/越界检查与活动保护。macOS 必需契约 57/57（步骤 1–7）、聚焦 9 套件 9/9（233 Ran，无 skip）、观察 `conforms=61, mismatch=17, not-probed=2, partial=18` 且 `error=0`，本地制品 build/verify 通过；Ubuntu 必需契约 57/57、聚焦 4 套件 4/4（144 Ran）、真实共享发现/Auto 不安装、v3 CLI 状态只读、旧 v2 CLI 拒绝且文件不变通过。未部署、未进入步骤 8，未重新开启步骤 6 验收。
- **步骤 8：全局执行计划与运行消费者切换 — 完成（2026-12-25，等待人工审核）。** 新增 `bin/renorm_plan.py`：`STATE/execution-plan.json`（`DEPENDENCY_SCHEMA_VERSION=6`）是活动期唯一全局执行计划，在维护锁内由首个受保护运行时从当前配置、Private 记录和 Shared 观察生成，记录安装身份、验证后的绝对目标、命令/别名入口、工具可用性、Feature/组件可用性及配置开关；后续工作区/持久终端加入同一计划不重新解析。存在活动但计划缺失/损坏/不兼容或活动未知时拒绝新启动且不覆盖；确认空闲后遗留计划可覆盖重建。`tool_command`、编辑器/Lua `features.lua`、语言服务、终端、Preview、后台入口和命令 PATH 统一消费计划，不重读配置或重新探测 Provider；外部目标消失只使固定 wrapper 失败（127），不切换/不改计划。删除 `runtime/dependencies.json` 旧执行选择读写、安装器生成 `runtime/commands` Binding/activation、`mason-selected.txt` 与配置级 validation status 写入；旧 runtime selection 只读拒绝；安装器仅修改安装事实。新增 `tests/execution-plan.py`（6 用例）覆盖计划生成/格式拒绝/活动加入/坏计划拒绝/外部目标失效/Lua 只消费计划/统一配置保存；新增步骤 8 四条契约并启用步骤 8。同步统一 CLI 与 Manager 纯配置保存入口：`renorm_manager.save_configuration` 复用 `apply_config_plan` 维护锁/快照/摘要/无活动门禁，只保存完整配置不进入安装或应用激活，重复相同值为 no-op；删除旧安装器 `config_only` 分支；CLI 已有安装的 `--feature/--language/--component/--dep` 走同一核心，`set_python` 同值 no-op。macOS 必需契约 61/61（步骤 1–8）、聚焦 10 套件 10/10（239 Ran，无 skip）、观察 `conforms=65, mismatch=17, not-probed=2, partial=18` 且 `error=0`，本地制品 build/verify 通过；Ubuntu 必需契约 61/61、隔离聚焦 5 套件 5/5（150 Ran）、真实 Zellij 工作区+持久终端+Preview 验收通过且计划不变、旧状态不存在、清理后活动 inactive。未部署、未进入步骤 9。
- **步骤 9：共享制备设施和首次安装 — 完成（2026-12-26，等待人工审核）。** 新增唯一首次安装核心 `bin/renorm_install.py`：从完整 v3 配置、Catalog、Private 记录和 Shared 观察生成结构化计划；Preset 只决定本次范围并强制覆盖全部适用 Core，Feature/组件默认全开，范围外依赖只初始化 Provider 不安装；缺失/不兼容 Shared 整单拒绝，Auto 选 Private 不安装 Shared；直接/间接/仅制备依赖与健康复用均由同一计划数据派生，CLI 显著展示完整计划（含额外项 source/type/reason/chain），确认覆盖整单。首次安装只走新路径：事务私有暂存 `DATA/.renorm-install-<txid>` + `STATE/install-transaction.json`，安装内容通过当前规格验证后才捕获记录，运行时候选、完整配置、Private 记录、shell hooks、部署链接/清单在维护锁内经同一持久事务提交；可证明失败/中断在锁内回滚清理，歧义证据保留并阻止启动/修改。修复了真实 Ubuntu 首次制备使用宿主不兼容 nvim 的问题，改用已暂存 Private Neovim 执行同步。新增 `tests/first-install.py` 12 用例与 4 条步骤 9 契约，启用步骤 9 共 70 条必需契约；CLI/Manager 共享结构化计划渲染留步骤 14（`EXTRA-SAME-SHARED-PLAN-DATA` 归属随 UI 交互调整为步骤 14）。macOS 契约 70/70、聚焦 11 套件 11/11（252 Ran，无 skip）、观察 `conforms=74, mismatch=13, not-probed=2, partial=17` 且 `error=0`、本地制品 build/verify 通过；Ubuntu 契约 70/70、隔离聚焦 11 套件 11/11（252 Ran，skip 3 同类环境/平台项）、从本地构建制品真实首次安装成功（隔离真实 Private nvim 0.13.0/zellij 0.46.1 健康记录、15 插件、11 parsers、v3 全量配置与部署清单/链接）及真实制品事务失败完整回滚，详见“步骤 9：共享制备设施和首次安装”章节。未部署、未合并、未进入步骤 10；正式 RenormTerm 路径未变，唯一正式差异为 native Neovim 临时版本探测改写的 `~/.local/state/nvim/shada/main.shada`（非 RenormTerm 数据，已如实记录）。
- **步骤 9 后续安全修正 — 完成（2026-12-26，等待人工审核）。** `bin/renorm_install.py` 的 `_atomic_write()` 原先调用 `_private_dir(parent)`，写入用户 shell 配置文件时会把外部父目录（如 HOME）权限自动收紧为 0700。现改为 `_write_parent()`：仅在父目录缺失时以私有模式创建，已有父目录只校验非符号链接、目录类型和当前用户所有权，不修改任何已有父目录权限；RenormTerm 自有 STATE/DATA/事务暂存仍通过 `_private_dir` 保持 0700 与安全校验。新增 `tests/first-install.py::test_shell_hook_write_preserves_external_parent_mode`：外部 HOME 0755、`.bashrc` 0640 经真实首次安装 hook 写入后权限/内容保持不变父目录，RenormTerm STATE 保持 0700；`first-install` 13 用例与步骤 9 九条契约通过。该修正单独提交，未重跑步骤 9 完整验收；实现提交 `6308d26`（`fix(install): preserve external write parent modes`，已推送并完成 Ubuntu 同步）。
- **步骤 10：Install、Repair、Uninstall 迁移 — 完成（2026-12-26，等待人工审核）。** 复用 `bin/renorm_install.py` 的完整计划/额外安装披露和 `install-transaction.json` 持久事务，新增 `plan_package_operation`/`plan_package_uninstall`/`apply_package_plan`：Install 仅用于无记录目标并允许覆盖其专属目录残留；Repair 仅用于有记录且确认异常的安装，保留记录安装意愿并在失败时保留原 runtime/记录/证据；待确认永不自动修改；Uninstall 仅删除指定 Private 包的完整专属目录（含额外文件/残留）、记录和入口，Mason 同时删除 bin 链接/staging，不级联、不改 Provider/Feature/Python，不触碰外部 Shared 或目录外文件；不安全符号链接/越过专属路径拒绝操作。三操作只更新 runtime 与 `private-installations.json`，完整配置/部署清单/hooks/links 不变；CLI 完整展示计划/额外安装与按删除后实际可用性派生的 Core 警告，Manager 与 CLI 共用发布计划并在锁内重验 fingerprint（旧计划 `PlanChanged`）。新增 `manage repair NAME...`、`manage uninstall --package NAME`，`manage install --package` 仅在已有安装上执行 Install；删除旧 `dependency_plan`/`setup_runtime`/旧 package journal-token/旧 repair/uninstall/Redeploy/Activate 代码和未迁移的旧 Clean 包处理主体，docs/architecture、installation、user-guide 同步。新增/更新 `tests/private-maintenance.py` 11 用例、步骤 10 契约 12 条（含新增 `PACKAGE-REVIEW-REVALIDATED-BEFORE-COMMIT`），必需契约 82/82；macOS 聚焦 11 套件 11/11（256 Ran，无 skip）、观察 `conforms=85, mismatch=8, not-probed=1, partial=13` 且 `error=0`、本地制品 build/verify；Ubuntu 契约 82/82、聚焦 11 套件 11/11（含新增总卸载无记录 Mason 用例，255 Ran+最终 `private-maintenance` 11 复跑）、真实新制品首次安装后验证 Repair 失败保留旧破损目录/记录且成功后完整替换、Install 覆盖残留目录、Uninstall 删除完整目录且 nvim/运行时插件保留、两并发审阅提交一成功一 `PlanChanged`、最终两 Private 安装健康、正式路径快照 diff 为空。未部署、未合并、未进入步骤 11。
- **步骤 10 遗留 Mason 制备修正 — 完成（2026-12-26，独立提交 `b516e57`，进度 `4615d33`）。** `renorm_install` 将包操作改为先解包并校验本次计划中的全部 release 包，再制备 Mason 包；首次安装也先完成 release 校验后才进入 Mason/编辑器同步。Mason 制备不再直接信任暂存目录里仅可执行的 Private Neovim，而是通过既有 `renorm_private.health` 与 `Dependencies.resolve(..., probe=True)` 选择经验证可用的绝对 Neovim 路径：包括本次刚制备校验的 Private Neovim；已记录 Private Neovim 必须健康且兼容，未安装残留或破损记录会被跳过并改用可用的 Shared Neovim。复用现有规划/检查/事务机制，未新增状态或抽象层。新增针对性回归：`tests/private-maintenance.py` 3 项（release 先于 Mason 且传入已校验暂存绝对路径、无记录残留 Private 不遮蔽 Shared、损坏记录 Private 即使可执行也不遮蔽 Shared）、`tests/first-install.py` 1 项（不兼容暂存 Private Neovim 在 Mason 制备前失败）；聚焦 `private-maintenance` 13/13 与 `first-install` 14/14 通过，macOS `refactor_contracts.py` 82/82 通过；未重复步骤 10 完整验收或 Ubuntu 验收。
- **步骤 11：Upgrade、Catalog 变化和格式边界 — 完成（2026-12-26，等待人工审核）。** 新增 `renorm_managed.plan_upgrade`/`upgrade_artifact`/`upgrade_locked` 与 `renorm_install._prepare_upgrade_transaction`/`apply_upgrade_plan`：Upgrade 成为独立事务，直接从完整 v3 配置、目标 Catalog/pins、全部 Private 记录与现有 runtime 生成计划；所有记录均维护（含 Provider 为 Shared、Feature Off、未被当前计划引用），健康且兼容/同 pin 只读复用，缺失/损坏/pin 变化/不兼容直接按目标规格制备并原子替换；Healthy 未变 pin 不重装，应用文件变化且无需 runtime 准备时不替换 runtime。新增 Core Private 必须制备并列入 Additional Installations，configured Shared Core 缺失/不兼容在任何写入前阻止；新增 Optional 只初始化 Provider 不安装；Catalog 删除项列出并同事务删除整个 Private 专属目录（含额外/残留内容）、记录和旧 Provider，外部 Shared/目录外文件不变，不安全路径拒绝；Feature/语言组件/Python/保留 Provider 保持不变。格式预检扩展到 Private 记录 `SCHEMA_VERSION`（active app `check_artifact_compatibility` 与 `install.sh` 声明核对），在活动检查/计划/任何持久写入前拒绝。事务支持 runtime 无变化（new=None，保持原 runtime 目录身份）及 runtime 暂存替换，manifest 仍最后写入并作为日志提交点；失败或中断恢复应用、配置、runtime、Private 记录、链接与清单，保留可验证暂存目标。删除旧 `application-activation.json` 激活/恢复逻辑、旧 Upgrade 专用 `runtime_compatible`/`core_runtime_error`/`staged_receipts`/`mason_before_upgrade`/`obsolete_dependency_state`/`private_release_owned`/`cleanup_dependency_records` 等被替代机制；恢复 CLI `renorm manage upgrade` 解析与 `_apply-upgrade` 委派，未恢复 Clean。新增 `tests/upgrade.py` 14 用例与步骤 11 契约（必需契约 93/93），更新 `docs/architecture.md`、`docs/installation.md`、`docs/user-guide.md`、`docs/development.md`。macOS 与 Ubuntu 定向验收全部通过（详见下文“步骤 11”章节），未部署、未合并、未进入步骤 12。
- **步骤 11 遗留 Mason refresh 修正 — 完成（2026-12-26，独立提交 `6cb42f7`）。** `renorm_install._prepare_upgrade_transaction` 对升级计划中需要重新制备的 Mason 包，在调用 Mason 制备前逐个复用既有 `_remove_stage_package()` 清除事务暂存 runtime 中的旧包目录、Mason bin 链接和 staging；仅处理计划的 `installations`，不触碰健康且无需 refresh 的包，不直接修改正式 runtime，不新增状态或机制。新增 `tests/upgrade.py::test_upgrade_reinstalls_corrupt_recorded_mason_with_same_pin`：同 pin 损坏的已记录 Mason 包在暂存制备前被移除，模拟 Mason 在 receipt 仍匹配 pin 时会跳过安装，验证其真正重新安装、损坏残留消失、同 pin 健康且无需 refresh 的 Mason 记录保持不变；`tests/upgrade.py` 15/15 通过（修正前该用例按预期失败）。按用户要求未重复步骤 11 完整验收或 Ubuntu 验收。
- **步骤 12：Clean — 完成（2026-12-26，等待人工审核）。** 实现提交 `b3b45ed`。恢复 CLI `renorm manage clean --dry-run/--select` 与 Manager Clean Up 共用计划；复用维护锁和 `locked()` 安装事务恢复，Clean 非 dry-run 在锁内执行，活动或未知证据在写入前拒绝，`apply_clean` 在锁内重验选择和残留路径。删除旧 `_package_clean_items`、`_drop_mason_selection`、`_drop_runtime_records`、按 Provider/Feature/用法清理 Private 包和 `--remove-mason` 旧入口。新规则仅包括缓存/结束 preview 缓存/旧锁外插件、`.candidate-*` 不完整暂存、轮转日志、已验证旧应用制品，以及 `runtime/tools/<name>`、`runtime/mason/packages/<name>` 中无 Private 记录且非隐藏的直接残留目录（显式选择，整目录边界含 Mason bin 链接与非符号链接 staging）。任何有记录安装（健康/缺失/损坏/pending/不安全路径）均不列入也不删除，Clean 不读取配置、Provider、Feature 或计划，不改记录和配置；外部 Shared、专属目录外用户文件、符号链接目标和未识别隔离目录保留。中断 Clean 通过既有 Clean journal 恢复/完成隔离删除，权限失败保留 journal/quarantine 待重试；新增 `tests/clean.py` 8 用例、`upgrade` 15 用例（含 Mason 同 pin 损坏包回归），启用步骤 12 契约并新增恢复与审阅重验契约，必需契约 98/98。macOS 与 Ubuntu 定向验收通过（详见“步骤 12”章节），未部署、未合并、未进入步骤 13。
- **步骤 12 遗留 Clean 修正 — 完成（2026-12-26，独立提交 `853d474`）。** `_quarantine()` 不再直接 `Path.rename()`，改为复用 `_open_clean_directory()` 以 `O_NOFOLLOW` 打开父目录并通过 `dir_fd` 检查目标/隔离名后 `os.rename`，符号链接父目录被拒绝且外部文件不移动；`clean()` 使用 `locked(..., recover=False)` 在维护锁内先执行活动/未知检查，确认空闲后才恢复安装事务与 Clean journal；Manager `apply_request` 的 Clean 同样延后恢复；`apply_clean`/`clean` 共用 `_require_clean_idle()` 与 `_apply_clean_idle()` 消除重复活动检查。新增 `tests/clean.py` 两条回归（活动时 journal/安装恢复不执行且文件不变、符号链接父目录隔离不移动外部文件），`tests/refactor_contracts.py` 的 Clean 契约探针纳入新用例；`tests/clean.py` 10/10 通过，必需契约 98/98 通过。按用户要求未重复步骤 12 完整验收或 Ubuntu 验收，也未单独验证旧提交上的红灯（代码审查确认旧实现会恢复 journal/移动外部文件）。
- **步骤 13：独立入口、查看和配置 — 完成（2026-12-26，等待人工审核）。** 实现提交 `bcab7a6`（测试平台无关修正 `612156a`）。Manager 唯一入口为独立终端 `renorm manage`，删除 `--direct`、Space `m`/featured 快捷键、`_manager`/`_manager-open`、Manager pane/聚焦/关闭/恢复/当前工作区查询、pane 记录/会话/实例锁、工作区主题/验证状态依赖及旧 5000+ 行 UI 重算逻辑；Settings 保留自身独立 pane 实现。新 `renorm_manager.py` 提供服务：`overview()` 只用实际验证的 resolver 事实派生 Overview 切换提醒（仅当前 Provider 不可用且另一个实际兼容时提醒，双方可用/均不可用/另一未验证均不提醒），`config_plan()`/`apply_config_plan()` 保存完整配置快照/摘要并派生 Provider 目标警告（Core 红色 error、Optional 黄色 warning、均不可用仍说明目标、确认后可只保存配置），`status_report`/`availability`/`inventory` 给 UI 展示真实兼容性与功能可用性，所有 Manager 只读探测使用 ephemeral 探测不写验证缓存；`renorm_manager_ui.py` 重写为仅呈现/交互：Overview、Features（特性/语言/组件独立开关）、Packages（搜索整簇编辑、Provider 暂存、详情/Python 选择）、Maintenance 部署与事务证据，保留 `a` 审核应用与 `r` 刷新，无任何工作区/实例依赖。`renorm_maintenance.status/inventory` 增加可选 `probe=True` 供 Manager 使用实际验证（默认行为不变）。`tests/manager.py` 重写为 13 个服务/并发/真实 PTY 用例（双 Manager 同开暂存与共同锁并发提交仅一成功另一 `ConfigChanged` re-review、四类 Overview 提醒矩阵、三类 Provider 审核警告及确认保存、无 Core 且显式 Python 失效时经维护替代真实 curses 打开退出、快捷键/pane 面删除、Unicode 搜索簇删除）；删除旧 `tests/manager-zellij.py`；`tests/refactor_contracts.py` 启用步骤 13 并给 7 条 WARN + `LOCK-MANAGER-SAME-PROTOCOL` + `ACT-MANAGER-NOT-ACTIVE` 增加可执行探针，必需契约 107/107。macOS 定向 10 套件 10/10（manager 13、configuration-v3 12、execution-plan 7、private-maintenance 13、clean 10、activity 19、project-unit 103、settings 35、python-runtime 23、unicode-display 15，共 250 无 skip）及本地文档/快捷键一致检查；Ubuntu 定向 `tests/manager.py` 13/13、契约 107/107、project-unit 103、settings 35、unicode-display 15、configuration-v3 12 通过，正式路径快照 25763 项 diff 为空。修正 `tests/python-runtime.py` 既有用例在 active 时重复设置相同 `auto` 与 no-op 契约矛盾，改为 active 下切换到显式解释器验证阻止；未新增安装操作（留步骤 14），未部署、未合并、未进入步骤 15。
- **步骤 14：Manager 安装操作交互 — 完成（2026-12-26，等待人工审核）。** 实现提交 `c03ac20`（升级新增 Core 披露测试 `d09d438`）。Manager 新增完整审核/执行/结果流：Packages 详情按共享 `renorm_private.health` 事实由 `renorm_manager.package_operation_actions()` 列出 Install Private/Repair/Uninstall Private，绝不把 UI 健康判断作为规划来源；Clean Up 展示 `plan_clean` 计划、默认只选可弃置资源、无记录残留需显式选择；Application Upgrade 接受本地 `.tar.gz` + `.sha256`、release version 或空目标（最新稳定官方 release），由 `renorm_managed.extract_upgrade_archive()` 严格校验归档成员/权限/摘要（拒绝 `..`/反斜杠/重复/非规范路径）并校验 sidecar，官方下载用标准库 `urllib`（不要求 curl），临时验证源仅保留审核会话并在取消/失败/刷新/退出时清理；`prepare_upgrade()` 生成与 CLI 相同的 `plan_upgrade` 计划、`plan_fingerprint` 和 `format_plan`/`operation_review_lines` 展示。`build_operation_plan`/`plan_digest`/`apply_operation` 支持 upgrade，`apply_request` 在共同维护锁内重算并在 `upgrade_locked(..., expected=...)` 比较审核摘要，超过确认时拒绝；`upgrade_locked` 原有 CLI 行为和事务不变。UI 审核页显示完整共享计划（含 Additional Installations 的每项名称/版本/来源/类型/原因/链，未被折叠或隐藏），确认经 `_manager-run` 子进程执行；结果/失败页面从真实配置/记录重载，失败不保留乐观结果。`tests/manager.py` 增至 18 用例（共享计划与 CLI 文本一致、额外安装可见、审核后新增额外项旧确认失效、共享健康动作、真实 Clean 审核移除与缓存刷新、失败回到真实记录）；`tests/upgrade.py` 增至 17 用例（Manager 归档校验/升级审核漂移拒绝/共享事务提交、升级新增 Private Core 在主要审核内容列为额外安装）；`tests/refactor_contracts.py` 启用步骤 14 并给 `EXTRA-SAME-SHARED-PLAN-DATA`、`EXTRA-RECONFIRM-AFTER-CHANGE` 增加探针，必需契约 109/109。macOS 12 套件 12/12（Ran 286，无 skip/failure/error/timeout）及契约 109/109；Ubuntu 12 套件 12/12（activity skip 1 既有平台项、upgrade 复跑 17/17）、契约 109/109，另以真实 tmux 隔离终端/curses 完成无 Core 启动→Packages 搜索打开 Pyright 详情（Install Private 可见）→Clean Up→Application Upgrade 四步交互，并以两个独立子进程真实竞争共同锁提交（恰一个 `OK`，另一个 `ConfigChanged` 重新审核）；正式路径快照 25763 行 diff 为空。未部署、未合并、未进入步骤 15。
- **最终验收前 Manager 三项修复 — 完成（2026-12-26，等待人工审核）。** 实现提交 `f2575d7`。1) `upgrade_locked()` 与 Manager `upgrade_source_metadata()` 均调用既有 `check_artifact_compatibility(source)`，CLI `upgrade_artifact()` 原预检保留；Manager 审核准备、计划构建、提交及共享执行路径都在目标代码执行/持久修改前拒绝不兼容格式，不复制检查逻辑、不改变格式政策。2) `ManagerUI` 加载/重载配置时保存原始 `base_snapshot`，审核调用 `config_plan(..., base_snapshot=...)` 从该 snapshot 解析基准与摘要（不重读磁盘 `load`）；若磁盘 snapshot 已变则 `config_plan` 抛既有 `ConfigChanged`，审核被拒绝并保持草稿/冲突提示；提交仍由 `apply_config_plan` 在维护锁内比较 `base` 摘要拒绝旧草稿；`CONFIG_CHANGED` 不再静默重载覆盖草稿。3) Manager 升级成功后 `_apply_review` 只清理临时源、设置退出标记，不 `_invalidate()`/不 `_reload_config()`/不热切换；事件循环直接退出，`run()` 在 curses 结束后打印“Application upgraded successfully. Reopen RenormTerm Manager to continue.”并返回 0；升级失败仍走既有失败页面、重新加载真实记录与错误处理。新增回归：`tests/manager.py` 两项（真实双 Manager A 保存后 B 点击审核被拒且旧草稿 `ConfigChanged`、加载 snapshot 不重读磁盘；升级成功退出/临时清理/无热切换，升级失败保留错误页）及更名覆盖并发/退出共 21 用例；`tests/upgrade.py` 新增 Manager 升级格式预检（准备/计划/提交/共享 `upgrade_locked` 均在任何持久写入前拒绝）共 18 用例；macOS 8 套件 8/8（Ran 203）与契约 109/109；Ubuntu 4 套件 4/4（manager 21、upgrade 18、configuration-v3 12、execution-plan 7，共 58 Ran）与契约 109/109、正式路径快照 25763 行 diff 为空。未部署、未合并、未进入步骤 15。
- **步骤 15：最终清理、恢复和双平台真实制品验收 — 完成（2026-12-26，等待人工审核）。** 修复 Manager `_reload_config()`/`_reload_action()`：刷新前比较磁盘 snapshot 与 `base_snapshot`，未变化保留草稿，变化丢弃旧草稿并采用同一份新配置，清理失效审核/冲突/缓存，失败保留原状态与错误证据；新增 4 条 Manager 回归（共 24 用例）。恢复/核对保留产品入口（独立 Manager、Settings、PDF/Preview、包 Install/Repair/Uninstall、Deploy/Upgrade、Clean、Doctor、发布构建与安装脚本）并统一使用唯一配置/Private 记录/执行计划/共享事务/维护锁；删除旧验证状态和旧选择/绑定/激活残留实现、Manifest `activation` 字段、bootstrap `RENORM_MASON_UPDATE_ONLY`、`--prune-unused-private`、deploy-local `--dependency-mode` 及旧帮助；删除已废弃旧架构测试文件 `tests/dependencies.py`/`maintenance.py`/`validation.py`，裁剪 `configuration.py`/`distribution.py` 旧夹具，更新双平台套件/CI/文档。真实验收发现并修复 `renorm_plan.generate` 在 macOS 纳入平台不适用依赖导致 doctor 失败及 doctor 将缺失可选 Private Mason 误报为失败两项根因。macOS 17 套件 17/17（Ran 369，skip 1），Ubuntu 17 套件 17/17（Ran 369，skip 5），双平台契约 109/109；最终本地制品双平台独立构建/verify 均得到相同 `artifact_id=6592f62d10fe03e8383639e3a8f9c7136cc494370b7a990191c9935e0665b9aa`、归档 SHA-256 `516dead9c4c3c298f29a369a445c8567d27ddbd5dbc39a62ddd01b666bda9dc9`（源码提交 `7881ac8`；后续 `62740fd` 仅测试，进度提交仅文档）。真实制品验收覆盖隔离首次安装/Doctor/升级切换/回退、Catalog 删除与恢复、schema 99 目标零写入拒绝、双平台卸载、活动工作区与关闭 UI 后持久终端阻止修改、Manager 独立只读与无 Core 执行 Clean、Python 边界/恢复、真实工作区计划与持久终端；未重复的完整 PDF/Preview/LSP 交互、无编译器制备和故障注入回滚实机复跑在“步骤 15”章节列为验收边界，不计为通过。详见“步骤 15：最终清理、完整恢复与双平台真实制品验收”章节。
- **步骤 16：未知 Mason 残留回归修复与最终制品双平台真实烟雾 — 完成（2026-12-26，等待人工审核）。** 修复提交 `c9ef18b`（`c9ef18b6d95b7f7df4025def4f49634281ea184e`）：`bin/renorm_maintenance.py::_inventory()` 不再把 `runtime/mason/packages` 中 Catalog 之外的残留（如 `ghost-tool`）注入 Provider resolution，仅保留 Catalog 支持依赖 `supported_catalog`；Clean 独立按专属目录边界发现残留且不依赖 inventory/Provider；正常 Private 记录/目录/清理行为不变。定向回归：macOS 与 Ubuntu `clean.py` 11/11、`manager.py` 25/25、`private-maintenance.py` 13/13。未重跑完整 17 套件矩阵。最终制品双平台独立构建/verify 得到相同 `artifact_id=a51b3c3a92e697db936daeb1bc53bd3df76f02e56af559e56820cf72f001bd76`、归档 SHA-256 `0fb874142f113a41f4813029f023d823f9fe84465f759a7983dbcce9730dc621`；隔离安装 `doctor` exit 0。双平台真实烟雾覆盖核心编辑 PDF/Typst/LSP/Unicode、Typst live sync、Manager Packages/搜索/详情 Provider 与 Clean Up 展示执行（未知残留显式选择清理、正常 Private 保留）、隔离旧制品 `6592f62d10fe` 经 Manager Application Upgrade 审核升级至最终制品且配置/记录/runtime/计划一致，以及活动工作区和持久终端阻止维护；详情、边界和证据见“步骤 16”章节。未部署、未合并，正式环境未被验收命令修改。
- 根目录 `plan.md`、`stages.md`、`progress.md` 与步骤 1 的四个测试文件继续受 Git 追踪；步骤 4 新增/修改的代码、测试、`scripts/release-files.txt`、`docs/development.md` 与三份文档一起提交。没有暂时停用的产品功能；步骤 1 历史基线文件保持原样，`BASE-DISPLAY-GOLDEN` 按步骤 2 已确认的旧实现缺陷修正叠加层验证。
- 其余较早的基线、测试设施和正式环境核对记录保留在下方作为历史记录。

## 2026-12-26 综合审查与定向回归

- 审查基线为 `f8debc7..5f4b5f2`，共 70 个提交。GitHub Actions #301 的 Darwin 作业仅在 Shared gh 的路径别名断言失败。测试现从唯一的 gh 审核行读取绝对目标并用 `samefile` 核对，两平台都通过带空格的目录别名执行真实 dry-run。
- 工作区、持久终端和浏览器在相同的启动临界区内生成或加入计划。编辑器只消费已准备的计划。浏览器复用客户端进程证据。排除计划 wrapper 回流到 Shared 搜索，检查适用 Core、历史格式和活动计划一致性，保留 Linux scope 的直接证据路径。Python 入口按所选路径启动以保留 venv。
- 配置编辑和快照取自相同字节，CLI 携带修改前快照。Manager、计划和卸载影响分析共用 Mason 前提判断。交互首次安装确认后重验计划。安装与 Clean 恢复先检查活动，拒绝无阶段的旧 Clean 日志。Doctor 使用验证目标并以非零状态报告未结安装事务。
- Ubuntu 26.04.1、Python 3.14.4 定向回归 13 套，296 个用例中 294 通过，2 个 Darwin 专属用例跳过。覆盖 activity、project-unit、startup-lock、execution-plan、configuration-v3、python-runtime、private-records、first-install、private-maintenance、upgrade、clean、manager 和 platform-contract。socket 测试在允许绑定 Unix socket 的环境中运行。宿主 Zellij 在受限沙箱内超时，隔离 PATH 后通过，并增加探测超时回归。
- 未重跑完整验收，未部署或合并。此前双平台制品结果属于审查前版本。本次浏览器测试使用真实进程和锁、替代 Neovim 命令，未注入浏览器创建至登记之间的崩溃。新提交的 Darwin 行为仍需 CI 核对。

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

## 步骤 2：Unicode 自包含（macOS 实施、审查收尾与双平台验证记录，已完成）

### 实现范围（当前）

- **唯一随应用分发的 Unicode 实现**：`bin/vendor/wcwidth` 为 **wcwidth 0.9.6** 纯 Python wheel（Unicode **18.0.0**，MIT，含 Markus Kuhn 声明）。源文件未改动，保留 `bin/vendor/wcwidth/LICENSE`、`bin/vendor/UNICODE-LICENSE.txt` 和 `bin/vendor/README.md`（固定来源 URL、版本、Unicode 数据版本与 wheel SHA-256）。它同时提供 grapheme segmentation（`iter_graphemes` 等）和整簇宽度接口（`wcswidth`、`width` 等）。全部 **57** 个 vendor 文件（含三份说明/许可证，不含忽略的 `.DS_Store`）均列入 `scripts/release-files.txt`，当前清单共 **149** 项。
- **移除 uniseg 及版本混用**：删除 `uniseg 0.10.1`（Unicode 16.0.0）的全部源码、许可证、README 声明和发行清单条目，生产代码只从 wcwidth 18.0.0 获取分段与宽度，不再存在 16/18 两套 grapheme 数据。上一条步骤 2 checkpoint `341f0bf` 的混用问题已由本次收尾修正消除，已确认的旧实现缺陷及修正记录见下。
- **显示实现**：`bin/renorm_display.py` 的 `graphemes()` 直接调用 `wcwidth.iter_graphemes()`；`cluster_width()` 直接调用 `wcwidth.width(cluster, control_codes="ignore")`；`display_width()` 按同一分段求各簇宽度和。删除 VS16/keycap/regional indicator/`max(charwidth)` 的手写规则和单字符 `wcwidth` 调用；删除 `ctypes`/`system utf8proc` 加载。保留现有展示接口（`graphemes`、`cluster_width`、`display_width`、`clip`、`tail_clip`、`wrap`、`table`、`compact` 等）以及宽度 ≤0 的裁剪/换行保护。采用 wcwidth 默认中性策略（`ambiguous_width=1`、`term_program=False`、控制字符按 0 宽忽略），不针对特定终端增加补丁或自动切换终端修正表。
- **可编辑 Unicode 输入**：`renorm_prompt.printable_input` 不再依赖 uniseg，允许可打印字符及 emoji 簇内 ZWJ/ZWNJ/tag 字符（U+E0020–U+E007F），拒绝控制字符；`Search` 按 wcwidth grapheme 删除、移动光标、定位命中，`read_paste` 保留簇连接字符；`renorm_manager_ui` 包搜索退格删除完整 grapheme cluster。
- **系统依赖移除**：`renorm_platform.utf8proc()` 已删除；`renorm_deps.Dependencies` 不再声明 `utf8proc` 库或 Homebrew 映射；`deps/apt.txt` 删除 `libutf8proc3`；`platform.yml`、`release.yml` 删除安装测试显示库步骤；`docs/development.md`、`docs/installation.md`、`THIRD_PARTY_NOTICES.md` 更新为 vendored wcwidth 说明和许可证声明。未修改系统已有的 Homebrew/apt 软件。

### 已确认的旧实现缺陷修正（步骤 2 收尾）

步骤 1 的历史输出文件 `tests/refactor-display-baseline.json` **保持字节不变**（SHA-256 `35a7b549bde1805e8f1b49bf255089cee602719fce48e0ff8779d2613b34cba4`），作为历史记录保留；新增 `tests/refactor-display-corrections.json` 记录已确认的旧实现缺陷修正，步骤 2 契约和测试在历史文件之上应用该修正叠加层。确认的修正如下：

| 冻结样本/场景 | 旧冻结值（旧实现缺陷） | 修正值（wcwidth 中性策略） | 原因 |
|---|---:|---:|---|
| `devanagari` `क्ष` | 宽度 1 | **2** | 旧 `max(charwidth)` 忽略 virama conjunct 簇；wcwidth 的整簇宽度为 2，tmux 3.8a 实测同为 2 |
| `thai` `กำ` | 宽度 1 | **2** | 旧 `max(charwidth)` 忽略 Thai SARA AM/SpacingMark 簇；wcwidth 与 tmux 实测均为 2 |
| `keycap_no_vs` `1⃣`（无 VS16） | 宽度 2 | **1** | 旧手写规则对任意 `\u20e3` 强制 2 过宽；wcwidth 与 tmux 实测为 1；合法 `1️⃣`（带 VS16）仍为 2 |
| `devanagari@1` 裁剪/尾裁剪/换行 | `क्ष`（宽 1） | `…`（宽 1） | 修正为宽 2 后，目标宽度 1 无法容纳整簇，输出省略号；所有宽度下的 Devanagari clip/tail/wrap 宽度记录同步为 2 |

其余冻结样本、clip/tail/wrap 输出和全部 6 组表格输出保持一致；`keycap`（带 VS16）、`variation15`/`variation16`、emoji/ZWJ、旗帜、组合字符、中文、Hangul、控制字符等常见基线继续通过。旧手写规则的错误边界同时消除：独立 `\ufe0f`/`\u20e3` 及非法 `a️`/`a⃣` 宽度为 0/1，`⌚︎` 等 VS15 宽符号按 wcwidth 文本次宽为 1；不再手工枚举 Unicode 规则。wcwidth 的默认中性结果与特定终端对非法/罕见序列的实际渲染可能存在差异（例如 tmux 对非法 `a️` 仍可能给 2 列），按计划不追求终端特定的完美排版，也不将此类差异固化进应用。

### 步骤 2 契约与测试调整

- `tests/refactor_contracts.py`：`ENABLED_STEPS = {1, 2}`；`BASE-DISPLAY-GOLDEN` 读取历史基线并叠加 `refactor-display-corrections.json`，验证历史输出与已记录修正；步骤 2 四条契约全部启用并可执行。`UNI-GRAPHEME-WIDTH` 更新为 17 个扩展样本（含修正后的 Devanagari/Thai/keycap no-VS 与 VS15 wide），`UNI-CLIP-WRAP-CONTAINMENT`、`UNI-INPUT-CLUSTER-EDITING`、`UNI-SELF-CONTAINED-VENDOR` 同步检查仅存在 wcwidth、无 uniseg、无 utf8proc。
- `tests/unicode-display.py`：**15** 个测试；新增 wcwidth 规则回归（独立 VS16/keycap、非法组合、VS15 wide）和历史基线+修正叠加验证；全套覆盖常见 Unicode、grapheme 输入删除、宽度边界裁剪/换行、表格约束、隔离无 ctypes/网络导入、许可证/发行清单和真实 PTY+curses 渲染输入。
- `tests/manager.py` 的包搜索 Unicode 删除测试与 `tests/refactor_baseline.py` 的 11 套件列表保持有效；没有暂时停用的产品功能。

### macOS 实际验证命令与结果（2026-12-25，收尾修正后）

Python 环境沿用隔离的 uv CPython **3.12.16**（`/Users/xuxing/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin/python3.12`），所有命令加 `-B`，不访问正式用户状态。

```bash
PY=/Users/xuxing/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin/python3.12
"$PY" -B tests/refactor_contracts.py
"$PY" -B tests/unicode-display.py
"$PY" -B tests/refactor_baseline.py --timeout 300 \
  --json <temp>/rt-step2-final-baseline.json --log-dir <temp>/rt-step2-final-logs
"$PY" -B tests/refactor_contracts.py --observe \
  --json <temp>/rt-step2-final-observe.json > <temp>/rt-step2-final-observe.txt
```

- **必需契约**：`OK: 19 required contract(s) passed at steps [1, 2]`，exit **0**。`BASE-DISPLAY-GOLDEN` 报告 25 个样本、10 组裁剪/换行、6 个表格匹配历史基线并应用 3 个样本与 1 组裁剪修正；4 条步骤 2 契约全部通过。
- **新 Unicode 套件**：`Ran 15 tests ... OK`，exit **0**（无 skip；含真实 PTY+curses 渲染和 `👩🏽‍💻`+退格+中文+Enter 输入用例）。
- **完整 11 套件回归复跑**：`11/11 passed`，exit **0**，产品失败/错误 **0**，总耗时约 **165s**；`Ran 762`，非 skip 通过 **753**，skip **9**（与步骤 1 相同的运行时资产/环境边界，未计为通过）：
  - configuration OK，Ran 42（通过 40，skip 2）
  - dependencies OK，Ran 52（通过 52）
  - distribution OK，Ran 75（通过 75）
  - maintenance OK，Ran 189（通过 187，skip 2）
  - manager OK，Ran 175（通过 175）
  - python-runtime OK，Ran 12（通过 12）
  - project-unit OK，Ran 102（通过 102）
  - platform-contract OK，Ran 13（通过 13）
  - settings OK，Ran 35（通过 35）
  - unicode-display OK，Ran 15（通过 15）
  - validation OK，Ran 52（通过 47，skip 5）
- **只读观察**：exit **0**，`SUMMARY conforms=28, mismatch=34, not-probed=5, partial=23`，`error=0`；步骤 2 四条均 `conforms`，登记总数 90。
- **真实终端检查（tmux 3.8a，隔离 socket）**：在真实 80×24 pane 中检查 8 个代表性样本（`中文 é`、`👩🏽‍💻`、`1️⃣`、`1⃣`、`🇨🇳`、细分旗帜 tag 序列、`क्ष`、`กำ`），终端 `#{cursor_x}` 全部与 `display_width` 一致（**8/8**），`capture-pane` 保留完整 grapheme；修正后的 `क्ष`/`กำ`=2、`1⃣`=1 与 tmux 一致。记录保留在 `rt-step2-final-terminal-check.txt`。
- **本地打包制品验证（macOS，临时目录，不部署）**：构建并 `verify` 本地制品 `rt-step2-final-artifact.CerD6J/renormterm-local-cfad85e989c6864977844a5b44f0f067b4deb5fe835cf40779ed63d73273eb91.tar.gz`（artifact id `cfad85e989c6864977844a5b44f0f067b4deb5fe835cf40779ed63d73273eb91`）；解包后确认归档含全部 57 个 vendor 文件和三份说明/许可证，且无 `uniseg` 成员；在解包目录隔离导入 `renorm_display`，仅加载归档内 `bin/vendor/wcwidth` 0.9.6（无 ctypes/网络、无 uniseg），`中文 é 👩🏽‍💻 1️⃣ 🇨🇳`=15，`क्ष`=2、`กำ`=2、`1⃣`=1，`clip('क्ष',1)='…'`，grapheme 分段正确。该制品为本地开发验证制品，不是发行版本或部署包。
- **现有显示接口检查**：`graphemes`、`cluster_width`、`display_width`、`clip`、`tail_clip`、`wrap`、`table`、`compact` 均通过回归；24/36/48/80 宽表格无行超宽、无拆簇。

### 最后一次轻量审查（2026-12-25，只读审查，结论已接受）

- **生产调用方**：仅 4 个模块直接消费 `renorm_display`：`bin/renorm_manage.py`（项目列表表格/TSV 与路径展示）、`bin/renorm_prompt.py`（项目选择、确认框、搜索编辑/光标、提示与命中区）、`bin/renorm_manager_ui.py`（Manager 导航、内容/表格布局、对话框、包搜索整簇编辑）、`bin/renorm_settings_ui.py`（Settings 布局、裁剪与命中区）。
- **体积与启动**：vendor 共 57 文件 **1,747,136 B**（约 1.67 MiB）原始体积；本地制品对照无 vendor 构建的压缩增量 **301,286 B**（约 294 KiB；1,376,977 B 对 1,075,691 B，占当前归档约 21.9%）。`renorm_display` 冷导入中位 **54.7 ms**，其中 vendored wcwidth 导入约 **34–37 ms**；真实 `bin/renorm --help` 中位 **153.4 ms**，相较步骤 2 前 `f740618` 的 120.3 ms 增加约 **33 ms**。
- **Terminal-specific grapheme override 数据**：`table_grapheme_overrides/` 22 个 `_known_*.py` 共 **1,102,555 B**（整个 override 目录 1,104,681 B）随完整上游 wheel 分发，但当前 `term_program=False` 中性策略下**不加载、不使用**：导入后仅加载 `table_grapheme_overrides/__init__.py` 与 `_registry.py` 共 2,126 B，无任何 `_known_*` 模块进入 `sys.modules`，全部显示操作后 `get.cache_info()` 仍为 `hits=0, misses=0, currsize=0`；导入 wcwidth 模块合计 30 个、637,765 B，首次及后续显示调用无新增模块加载。
- **结论**：当前完整 `wcwidth 0.9.6` 方案没有明显的体积、性能或维护负担，未发现更轻量且同样成熟、单库单数据版本的自包含替代；**保留完整上游实现，不裁剪第三方库、不更换依赖**。未使用 override 数据是唯一的体积余量，但不进入启动路径，按上游完整性保留。
- **后续非强制优化候选**：非显示命令（如 `--help` 等不渲染文本的命令）当前也承担约 33 ms 的 Unicode 导入开销；留待**步骤 3 酌情评估**是否值得延迟导入/按需加载，**不作为步骤 3 或本步骤的强制任务**，本次不修改生产代码。

### 隔离、环境与临时材料

- 未运行正式部署/安装/升级，未修改用户配置、项目数据、系统包或 Homebrew；测试运行器继续隔离 `HOME`/`XDG`/`TMPDIR`。没有新增系统包或 Python 运行时依赖；vendored wcwidth 源文件、数据、README 与许可证随 Git 跟踪，构建/运行不下载数据。
- 诊断材料保留在 macOS 临时目录（可删除）：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step2-src.7UBhQu/`（上游校验源）、`rt-step2-artifact.ZRWp0k/`（上一阶段本地制品）、`rt-step2-final-artifact.CerD6J/`（本次本地制品）、`rt-step2-final-baseline.json`、`rt-step2-final-logs/`、`rt-step2-final-observe.json`/`.txt`、`rt-step2-final-terminal-check.txt`、`step2-*` 旧诊断记录。未修改正式 `~/.local/state/renormterm` 等运行路径。
- 限制/风险：当前采用 wcwidth 默认中性策略，不保证所有终端对歧义/罕见组合或旧版终端实现的渲染完全一致，也不针对某个终端打补丁；macOS tmux 3.8a 真实终端检查 8/8 通过，Ubuntu tmux 3.6a 对带肤色修饰符的 emoji（`👩🏽‍💻` / `👩🏽`）报告宽度 4 而 wcwidth 与旧基线均为 2，详见下方 Ubuntu 结果中的平台差异说明。Ubuntu 临时验收材料保留在 `/var/tmp/rt-step2-ubuntu.dmNQIV/`（可审核后删除）。

### Ubuntu 专项验收结果（2026-12-25，实际执行）

- 环境：Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64；`/usr/bin/python3` 3.14.4（`tarfile.data_filter=True`）；tmux 3.6a-2ubuntu0.3（`tmux -V` 输出 `tmux 3.6`），git 2.53.0；checkout `06716a4e5b5ba695f77e41a25e61b02601641b16`，验收前工作区干净。报告目录 `/var/tmp/rt-step2-ubuntu.dmNQIV/`（隔离保留，审核后可删除）。
- **首次完整隔离套件运行发现并修正测试设施问题**：`tests/unicode-display.py` 的 `_utf8_locale()` 只匹配 `C.UTF-8`/`en_US.UTF-8`/`UTF-8`，而 Ubuntu `locale -a` 输出 `C.utf8`/`en_US.utf8`；基线隔离环境设置 `LC_ALL=C`，导致真实 PTY+curses 测试用 C locale 运行并失败（`_curses.error: no input`）。该测试在 UTF-8 环境直接运行通过；确认是测试-harness 平台兼容缺陷而非产品实现问题。修正仅一行：候选 locale 加入 `C.utf8`、`en_US.utf8`，不弱化任何断言、不改产品代码。修正前失败记录保留在 `baseline.txt`/`logs/`，修正后复跑通过。
- **必需契约**：`python3 -B tests/refactor_contracts.py --json ...` → exit **0**；`OK: 19 required contract(s) passed at steps [1, 2]`，JSON `required=19, failures=[]`；`HARNESS-ISOLATION` PASS；步骤 2 四条（`UNI-GRAPHEME-WIDTH`、`UNI-CLIP-WRAP-CONTAINMENT`、`UNI-INPUT-CLUSTER-EDITING`、`UNI-SELF-CONTAINED-VENDOR`）全部 PASS。
- **Unicode 套件**：`python3 -B tests/unicode-display.py -v` → exit **0**，`Ran 15 tests ... OK`（无 skip；包含真实 PTY+curses 渲染、Unicode 输入/退格/提交，以及无 ctypes/网络/系统库导入检查）。
- **完整 11 套件回归**：`python3 -B tests/refactor_baseline.py --timeout 300 --json <report>/baseline-after-fix.json --log-dir <report>/logs-after-fix` → exit **0**，11/11 套件 `passed`，无 failure/error/timeout；`Ran 762`，非 skip 通过 **749**，skip **13**，总耗时约 141s（distribution 100.182s、maintenance 13.149s、manager 16.182s 等）。
  - 套件计数：configuration 42（skip 2）、dependencies 52、distribution 75（skip 1）、maintenance 189（skip 2）、manager 175（skip 1）、python-runtime 12、project-unit 102、platform-contract 13（skip 2）、settings 35、unicode-display 15（skip 0）、validation 52（skip 5）。
  - 13 个 skip 与步骤 1 Ubuntu 基线同类且已逐项核对：9 个隔离环境无正式 Neovim/LuaLS 运行时资产（configuration 2、validation 5、maintenance 2）、1 个本机无 zsh（distribution）、1 个 curses 原生 wheel-down（manager）、2 个 Darwin 专用（platform-contract）；产品失败 **0**。
- **只读观察**：`python3 -B tests/refactor_contracts.py --observe --json ...` → exit **0**；`SUMMARY conforms=28, mismatch=34, not-probed=5, partial=23`，`error=0`；90 条登记契约（另含 HARNESS）与 macOS 分步骤一致，步骤 2 四条均 `conforms`；34 条 mismatch 仍是已登记旧架构预期差异。
- **本地发行制品（隔离临时目录，不部署）**：在 `env -i` 隔离 HOME/XDG/TMPDIR 下运行 `python3 -B scripts/package_release.py build --local --output-dir <report>/dist`（exit 0），并运行 `python3 -B scripts/package_release.py verify <archive>`（exit 0，artifact_id `bf897cd453339eb7fbfa04c3704636ca5f0fdddd0348dd796cd45b9fe2138445`，归档 SHA-256 `541055369f475db529c274d08dbf7725f48f50fdc8f99a08ed47d893fbbe703a`）。归档 150 个成员（149 项发布文件 + `artifact.json`）；vendor **57** 个文件：`bin/vendor/README.md`、`bin/vendor/UNICODE-LICENSE.txt` 和 `bin/vendor/wcwidth/` 下 55 个文件（含 `LICENSE`、`table_grapheme.py`、`table_wide.py` 等全部源码与数据表）；无 `uniseg`、无 `utf8proc` 成员。解包后 57 个 vendor 文件与仓库逐文件内容一致。
- **制品隔离导入**：解包目录在 `env -i`、`python3 -B -S` 下运行，屏蔽 `ctypes` 导入、`socket` 访问和任何 `utf8proc` 审计路径后 exit 0；`wcwidth.__version__ == "0.9.6"` 且从归档内 `bin/vendor/wcwidth` 加载；`क्ष`/`กำ` 宽 2、`1⃣` 宽 1、`1️⃣` 宽 2、`中文 é 👩🏽‍💻 1️⃣ 🇨🇳` 宽 15、`clip('क्ष', 1) == '…'`，grapheme 分段正确；`strace -f -e trace=openat,open,access` 记录中 **0** 次 `utf8proc` 访问，确认不依赖系统 libutf8proc。
- **真实终端显示检查（tmux 3.6a，隔离 socket/home，80×24 pane）**：8 个样本中 7/8 `#{cursor_x}` 与 `display_width` 一致且 `capture-pane` 保留完整 grapheme：`中文 é`(6)、`1️⃣`(2)、`1⃣`(1)、`🇨🇳`(2)、细分旗帜(2)、`क्ष`(2)、`กำ`(2) 全部一致。唯一差异为带肤色修饰符的 `👩🏽‍💻`：tmux 3.6a 报告 `cursor_x=4`，而产品 wcwidth 与步骤 1 旧基线均为 2；定向复核显示同一 tmux 对 `👩🏽`(4)、`👩`(2)、`👩‍💻`(2)、家庭 ZWJ(2)、`❤️`(2)、`❤︎`(1) 的行为，说明这是 tmux 3.6a 旧版终端对 emoji 肤色修饰符的宽度实现差异（macOS tmux 3.8a 同一 8 样本 8/8 通过；纯 Python wcwidth 与 Unicode 标准一致，旧基线同样为 2，不构成产品回归/退化；按计划不针对特定终端打补丁）。真实 PTY+curses 输入/退格/提交测试通过。记录见 `<report>/terminal-check.txt`、`terminal-micro.txt`。
- **隔离核对**：验收前后正式路径元数据快照 `formal-before.txt`/`formal-after.txt`（25881 行、10 个路径）`diff` 为空，**0 changed**；未修改正式安装、用户配置、项目数据、系统包或 Homebrew；未执行部署/安装/升级/迁移；无残留 tmux server 或测试进程。未修改产品代码；仅修正上述测试助手的一行 UTF-8 locale 候选。

## 步骤 3：Python 薄入口与解释器选择（macOS 实施、性能优化与双平台专项验收完成）

### 实现范围

- **单一薄入口**：`bin/renorm` 为 shell/Python polyglot 可执行文件（旧 Python 可解析语法；shell 前缀只发现并启动 Python，不判断版本、模块或安装策略）。Python 部分只导入标准库与 `renorm_python`，在完整应用导入前完成解释器选择；选择结果与当前解释器不同则 `execve` 到已选解释器运行 `bin/renorm_app.py`，相同则此时才导入完整应用并调用其 `cli()`。完全找不到可执行 Python 时 shell 前缀给出缺失与人工恢复提示。
- **完整应用拆分**：原 `bin/renorm` 完整应用移至 `bin/renorm_app.py`（加入 `scripts/release-files.txt`，发行清单 150 项），保留共同维护锁、安装协调与既有行为；入口校验 Manifest 安全性、调用 `main()` 并统一捕获 `renorm:` 错误。完整应用不再做 Python 选择或重新执行。
- **唯一的轻量运行时兼容性定义**：按性能审查修订后的 `plan.md` §9.1/§9.2/§16.6 和 `stages.md` 步骤 3，`bin/renorm_python.py` 保留 `MINIMUM=(3,11)` 与 `PROBE_MODULES=(curses, _curses, ctypes, fcntl, gzip, hashlib, tarfile, zipfile)`。候选在独立子进程中实际启动并导入这些关键模块，检查 `tarfile.data_filter` 和 `hashlib.sha256`；低于最低版本在导入前快速拒绝。运行时不再枚举/导入应用全部 55 个标准库模块，也不再编译 28 个应用源码文件；普通应用模块由实际应用导入验证，所有缺失仍提供具体候选、能力错误与恢复指引。
- **开发/发行期源码语法兼容**：`validate_python_source()` 与 `validate_application_sources()` 使用同一 `MINIMUM`，以 `ast.parse(..., feature_version=MINIMUM)` 校验发行 Python 源码；`scripts/package_release.py build` 对每个 `.py` 发行成员执行该校验，提前拒绝高于最低支持语法的源码（如 Python 3.12 的 `type` 语句）。该验证不在每次启动时执行。
- **普通启动惰性选择与 Manager 完整枚举分离**：`_auto_selection()` 先完整探测当前解释器（常见快速路径），不满足时将剩余候选经仅返回版本/稳定性身份的 `probe_metadata()` 轻量排序，再按与 `_stable_candidate()` 共用的 `_auto_priority()` 顺序仅对可能胜出的候选执行完整能力探针，命中第一兼容稳定候选即停止。顺序保持当前稳定优先 → 3.12 优先 → 最高版本。普通启动不会完整探测最终不使用的候选；`discover()`/`python_status()` 仍对所有候选执行完整枚举，供 Manager/状态查询使用。没有持久化缓存、额外配置或第二套选择规则。
- **Auto / Explicit / `RENORM_PYTHON`**：Auto 每次按上述规则选择兼容稳定候选，不写配置；Explicit 固定路径为唯一声明目标，验证兼容即使用，失效时保留配置字节并给出具体错误。`RENORM_PYTHON` 按同一能力规则验证，仅本次调用有效且不持久化；无效时在加载应用前失败。
- **维护替代边界**：Explicit 失效且存在其他兼容稳定解释器时，仅 Manager、只读查询与维护命令（如 `--help`/`--version`、`manage ...`、`deps`/`python`/`doctor`/`settings`、安装/维护内部入口）可使用维护替代解释器，并明确警告“maintenance interpreter only”；普通工作区启动在加载应用前拒绝。替代状态用进程内环境标记沿维护子进程传递，不写回配置；修复 Explicit 或重新选择 Python 后恢复正常启动。Python 配置修改通过 `set_python` 只写配置并验证候选，要求无活动运行时；Manager 仅修改 Python 的配置提交走同一 `set_python`，不调用完整安装流程，不改变 Provider/Feature/依赖。
- **部署清单不再保存第二份选择**：删除 `deployment.json` 的 `python` 写入、读取与回填；`install`/`set_python`/状态检查不再读写该字段，既有清单遗留 `python` 字段被忽略并在受管切换写新清单时移除。`renorm_managed` 写入新部署记录时清理遗留字段；`renorm_manager.py` 移除 `python_record` 传递。
- **工作区与终端子进程**：`editor_env()` 与 `terminal_env()` 均把本次选定的 `sys.executable` 导出为 `RENORM_PYTHON`，`nvim_env()`/Zellij/tmux 子进程继承同一解释器；Manager 子进程入口仍用当前选定 `sys.executable`。`python_status()` 去掉部署记录解释器字段，显示配置/环境/维护回退事实，`doctor` 与 Manager UI 显示对应警告。
- **文档修订**：`plan.md` §9.1/§9.2/§16.6 与 `stages.md` 步骤 3 按性能审查同步修订（运行时轻量关键能力探测、源码语法由开发/发行阶段保证、普通启动惰性候选选择与 Manager 完整枚举区分）；`docs/installation.md`、`docs/architecture.md`、`docs/development.md` 同步入口、兼容性、维护替代与清单边界。未修改系统包、Homebrew、正式安装、用户配置或项目数据。

### 启动性能审查与优化复测（2026-12-25，实际执行）

初始只读审查对比步骤 2 checkpoint `6e870ed` 与步骤 3 初次实现，发现：兼容解释器首位时每次启动从约 159 ms 增至约 267 ms（+107–108 ms，约 +67%），原因是启动导入 55 个标准库并编译 28 个应用源码一次；旧系统 Python 首位 Auto 每次执行 3 次完整能力探测（分别编译 84 文件次）后再选 3.12，其中 2 个最终未使用。本次按修订后的计划收敛如下：

- 运行时探针恢复步骤 2 的轻量关键能力方案，仅实际导入 8 个关键模块（含 `_curses`）；不再 `find_spec` 枚举其余标准库、不再编译任何应用源码。源码语法验证移到 `tests/python-runtime.py`、契约和 `scripts/package_release.py build`，不进入启动路径。
- Auto 普通启动引入 `_auto_selection()`：当前兼容稳定解释器仍为 1 次完整能力探针的快速路径；需要发现其他候选时先用同一 `_PROBE` 的无能力导入身份模式（`capabilities=False`）仅读取版本/前缀/稳定性并排序，然后按共享 `_auto_priority()` 仅完整探测能按既有优先级胜出的候选。Manager `discover()` 保持全候选完整枚举并有专门测试。探针脚本、版本/身份解析和选择排序均为单一权威，无额外探测脚本或缓存。
- 测量方法：同一隔离临时环境解包 `6e870ed` 与修复后工作树；2 次预热 + 12 次交替测量取中位数，覆盖 `--help`、`ls --help`、`--version`、`manage --help`；兼容解释器首位（PATH 首位 uv 3.12.16）与旧系统 Python 首位（PATH `/usr/bin:/bin`，3.9.6；可发现 uv 3.12.16、3.15.0 与 Conda 3.13.12）。报告：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step3-perf-after.eu8UzR/`（`timing-results.json`、`probe-counts.json`）；对照原始审查报告 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step3-perf-readonly/`。

| 场景（四个命令范围；中位数） | 步骤 2 `6e870ed` | 修复前步骤 3 | 修复后 | 相对 `6e870ed` |
| --- | ---: | ---: | ---: | ---: |
| Auto，兼容解释器首位 | 156.2–157.5 ms | 265.9–267.7 ms | **162.8–163.5 ms** | +5.7–6.6 ms（+3.6–4.2%） |
| Auto，旧系统 Python 首位 | 821.5–824.4 ms | 686.2–688.3 ms | **344.4–345.6 ms** | -477.0–-479.0 ms（-58.0–-58.1%） |
| Explicit，兼容解释器首位 | 157.9–158.4 ms | 266.6–267.2 ms | **164.3–164.7 ms** | +6.3–6.6 ms（+4.0–4.2%） |
| Explicit，旧系统 Python 首位 | 435.6–436.5 ms | 325.4–326.5 ms | **223.3–223.5 ms** | -212.1–-213.1 ms（-48.7–-48.8%） |

- **修复后实际探测次数（四命令一致，隔离审计钩子）**：
  - Auto，兼容解释器首位：1 次能力探针调用、**1 次完整能力探测**（当前 3.12.16）、0 次元数据探针；无未使用候选被探测。
  - Auto，旧系统 Python 首位：2 次能力探针调用 = 旧 3.9.6 的早期版本拒绝（不导入关键模块）+ 选中 3.12.16 的 **1 次完整能力探测**；另有 4 次轻量元数据探针（`/usr/bin/python3` 旧、uv 3.12.16 选中项身份、uv 3.15.0、Conda 3.13.12），**未使用候选的完整能力探测为 0**。修复前曾为 3 次完整探测/84 文件次编译；步骤 2 旧实现此场景为 10 次轻量探针（因重执行前后重复选择，无源码编译）。
  - Explicit 有效（两种 PATH 首位）：1 次能力探针调用、**1 次完整能力探测**（配置的 3.12.16）、0 次元数据探针；不探测当前/其他候选。
  - 旧 `6e870ed` 所有探针只有轻量标准库能力检查，不编译源码；修复前步骤 3 的运行时 55 模块导入/28 源码编译与重复候选探测已全部消除。没有持久化缓存或新增配置。
- **非显示命令 `wcwidth` 导入评估**：仍然存在（完整应用导入链仍急切加载显示模块），不属于本次启动验证开销修正范围；修复后兼容解释器首位启动仅比步骤 2 多约 6 ms，未引入延迟导入机制。

### macOS 隔离测试与验收（2026-12-25，性能修正后最终执行）

所有命令使用隔离的 uv CPython **3.12.16**（`/Users/xuxing/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin/python3.12`）并带 `-B`；测试运行器为每个套件使用临时 `HOME`/XDG/`TMPDIR` 和独立进程组，未使用正式用户状态。最终报告目录：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step3-final.UZVk5V/`（隔离保留，可审核后删除）。

```bash
PY=/Users/xuxing/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin/python3.12
"$PY" -B tests/refactor_contracts.py --json <report>/contracts-required.json
"$PY" -B tests/refactor_baseline.py --timeout 300 \
  --json <report>/baseline.json --log-dir <report>/logs
"$PY" -B tests/refactor_contracts.py --observe --json <report>/contracts-observe.json
```

- **必需契约（步骤 1+2+3）**：`OK: 27 required contract(s) passed at steps [1, 2, 3]`，exit **0**；步骤 3 八条契约 `PY-THIN-ENTRY-OLD-INTERPRETER`、`PY-SINGLE-CAPABILITY-PROBE`、`PY-LAZY-AUTO-SELECTION`、`PY-AUTO-NO-PERSISTENT-SELECTION`、`PY-RENORM-PYTHON-OVERRIDE`、`PY-EXPLICIT-MAINTENANCE-FALLBACK-ONLY`、`PY-MANIFEST-NO-PYTHON-SELECTION`、`PY-WORKSPACE-TERMINAL-SELECTED-INTERPRETER` 全部 PASS。`PY-SINGLE-CAPABILITY-PROBE` 验证轻量探针不编译源码、破坏源码不影响运行时探针，而开发/发行校验拒绝非法与 3.12+ 语法；`PY-LAZY-AUTO-SELECTION` 验证只完整探测选中的 3.12 候选且 `discover()` 仍枚举全部候选。
- **完整 11 套件回归**：exit **0**，**11/11 passed**，`Ran 774`，非 skip 通过 **765**，skip **9**（与步骤 1/2 相同的隔离运行环境资产边界，不计通过），总耗时约 **187.1s**：
  - configuration OK，Ran 42（通过 40，skip 2），0.732s
  - dependencies OK，Ran 52，25.734s
  - distribution OK，Ran 76（新增 release build 拒绝高于最低 Python 语法的应用源码测试），93.705s
  - maintenance OK，Ran 189（通过 187，skip 2），22.957s
  - manager OK，Ran 175，20.564s
  - python-runtime OK，Ran 23（包括轻量探针、源码发行校验、惰性 Auto 选择与完整 Manager 枚举区分），3.201s
  - project-unit OK，Ran 102，5.693s
  - platform-contract OK，Ran 13，3.987s
  - settings OK，Ran 35，0.832s
  - unicode-display OK，Ran 15，0.236s
  - validation OK，Ran 52（通过 47，skip 5），9.486s
- **只读全量观察**：exit **0**，`SUMMARY conforms=36, mismatch=34, not-probed=5, partial=23`，`error=0`；登记总数 **98**（步骤 3 八条全部 conforms；其余 34 mismatch 仍是已登记旧架构预期差异）。
- **真实 macOS 解释器路径与隔离行为检查**：前面性能场景及步骤 3 测试覆盖系统 `/usr/bin/python3` 3.9.6 薄入口运行、PATH 首旧次兼容继续选择、有效/无效 `RENORM_PYTHON`、Auto 不写配置、Explicit 失效时配置字节保留/维护替代允许维护命令并拒绝普通工作区启动/重新选择后恢复、部署清单遗留 `python` 字段被忽略且不被写入；全部通过。
- **候选能力与诊断**：假旧版本、缺 `tarfile` 过滤器、缺 `_curses` 的候选被拒绝并给出具体错误；全部候选不可用时消息列出探测候选、缺失能力与人工恢复指引。开发/发行校验通过 `validate_application_sources()` 覆盖当前 80 个发行 Python 源文件（含 vendored Unicode），并拒绝坏语法与 Python 3.12 `type` 语句；`package_release.py build` 对发行包内所有 `.py` 成员执行该校验，distribution 新增测试确认拒绝发生在生成制品前。
- **本地打包制品构建与隔离验收（macOS，临时目录，不部署）**：在 `env -i` 隔离 HOME/XDG/TMPDIR 下执行 `package_release.py build --local --output-dir <report>/isolated-build/dist` 与 `package_release.py verify <archive>`，均 exit 0；归档 `renormterm-local-0a78d45498901d1d87071339a04ccb76219cd94331e6bb7e486e980b4999b5f4.tar.gz`，artifact_id `0a78d45498901d1d87071339a04ccb76219cd94331e6bb7e486e980b4999b5f4`，SHA-256 `edca0144e5d394bfad9073bd41a6897f33dd65f118ff7effc93e5c4d0685e31b`，151 个成员（150 项发行文件 + `artifact.json`）。解包到隔离目录后复验：安装后入口符号链接 `$HOME/.local/bin/renorm` 直接 `--help` exit 0 且不写配置/清单；真实旧系统 `/usr/bin/python3` 3.9.6 运行解包制品入口选择 uv 3.12.16 后 `--help` exit 0；无效 `RENORM_PYTHON` 在加载应用前 exit 1（`RENORM_PYTHON` 在 stderr，无帮助输出）。Explicit/维护替代、清单字段与子解释器边界在完整回归和契约中覆盖。
- **正式环境未修改**：验收前后对 `~/.config/renormterm`、`~/.local/state/renormterm`、`~/.local/share/renormterm*`、`~/.local/bin/renorm`、`~/.bashrc`、`~/.zshrc`、`~/.profile`、`~/.local/state/nvim` 等 10 个路径及子树生成元数据/内容快照（`<report>/formal-before.txt.gz` / `formal-after.txt.gz`，各 348,983 行），`diff` 为空：**0 changed**；未部署、未安装/修改系统软件、未执行正式升级或迁移。

### Ubuntu 专项验收结果（2026-12-25，实际执行）

- **环境**：Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64；`/usr/bin/python3` 为 Python **3.14.4**（`tarfile.data_filter=True`），git 2.53.0，bash 5.3.9，tmux 3.6，Shared nvim 0.11.6（本机另有符合版本要求的 Private Neovim）；本机无 zsh。验收检出 `d5d6d22043a6aa081ab1c26075d88530e8e431e4`，开始/结束时工作区干净。报告目录：`/var/tmp/rt-step3-ubuntu.Bv3qXl/`（隔离保留，可审核后删除）。
- **执行命令**（均使用 `/usr/bin/python3 -B` 和隔离测试环境）：

```bash
PY=/usr/bin/python3
"$PY" -B tests/refactor_contracts.py --json <report>/contracts-required.json
"$PY" -B tests/python-runtime.py -v
"$PY" -B tests/refactor_baseline.py --timeout 300 --json <report>/baseline.json --log-dir <report>/logs
"$PY" -B tests/refactor_contracts.py --observe --json <report>/contracts-observe.json
```

- **必需契约（步骤 1–3）**：exit **0**，`OK: 27 required contract(s) passed at steps [1, 2, 3]`；步骤 3 八条契约（薄入口旧语法、单一轻量能力探针、Auto 惰性选择与 Manager 完整枚举、Auto 不持久化、`RENORM_PYTHON`、Explicit 维护替代、清单无 Python 选择、工作区/终端子解释器）全部 PASS。
- **聚焦 Python 运行时套件**：exit **0**，`Ran 23 tests ... OK`；覆盖轻量探针不编译源码、发行源码语法校验拒绝坏语法及 Python 3.12 `type` 语句、Auto 只完整探测选中候选、Manager 枚举全部候选、Auto/Explicit/`RENORM_PYTHON` 边界、维护替代、清单遗留字段忽略及子进程解释器。
- **完整 11 套件回归**：exit **0**，**11/11 passed**，`Ran 774`，非 skip 通过 **761**，skip **13**，总耗时约 **175.2s**；无 failure/error/timeout。其中 `distribution` 运行 76（新增的发行构建拒绝高于最低 Python 语法源码测试在 Python 3.14 环境通过），其余计数：configuration 42（skip 2）、dependencies 52、maintenance 189（skip 2）、manager 175（skip 1）、python-runtime 23、project-unit 102、platform-contract 13（skip 2）、settings 35、unicode-display 15、validation 52（skip 5）。13 个 skip 与步骤 2 Ubuntu 相同且均属环境/平台边界：9 个隔离环境无正式 Neovim/LuaLS 运行时资产、1 个无 zsh、1 个 curses 原生 wheel-down、2 个 Darwin 专用；产品失败 **0**。
- **只读全量观察**：exit **0**，`SUMMARY conforms=36, mismatch=34, not-probed=5, partial=23`，`error=0`；登记总数 **98**，步骤 3 八条全部 conforms；34 条 mismatch 仍是已登记旧架构预期差异。
- **隔离本地制品构建与校验**：在 `env -i` 隔离 HOME/XDG/TMPDIR（PATH 仅 `/usr/bin:/bin`）下运行 `package_release.py build --local --output-dir <report>/dist` 和 `package_release.py verify <archive>`，均 exit **0**；本地制品 `renormterm-local-cdc58cbe3a754f040b0c74cda30c80207195849aedccf71c521d535595d77790.tar.gz`，artifact_id `cdc58cbe3a754f040b0c74cda30c80207195849aedccf71c521d535595d77790`，SHA-256 `d58352b4ea189c781d4fae36c40f432ae99b3c68602e726a3f91966e24fb3f06`，151 个成员（150 项发行文件 + `artifact.json`）。
- **隔离安装、安装后入口与解释器行为**：在全新隔离 HOME/XDG/TMPDIR 下用 `install.sh --archive <archive> --yes --local --pilot` 安装本地制品（exit **0**）。Shared nvim 0.11.6 不满足文档要求的 Neovim 0.13.0+ 版本基线，首次直接安装会因既有 Neovim 配置 `whichwrap:append` 兼容性在 Core 编辑器检查处失败；为仅验证步骤 3 的安装制品入口，安装时 PATH 临时放置无操作 `nvim` 占位程序，安装后所有入口/解释器检查均恢复干净 `/usr/bin:/bin:/usr/sbin:/sbin` PATH 且不调用 nvim。本机已有符合版本要求的 Private Neovim，步骤 15 可使用该 Private Neovim 完成真实 Core 和工作区验收，无需升级 Shared Neovim；本次步骤 3 未执行真实 Neovim 交互验收，此记录保留。结果：
  - 安装后入口 `$HOME/.local/bin/renorm` 为符号链接，指向受管制品 `.../renormterm-app/versions/cdc58c.../bin/renorm`；配置目录 symlink 正确；新 `deployment.json` 仅记录 `activation/application_owner/artifact_id/index_version/links/revision/root`，**无 `python` 字段**。
  - Auto 通过真实安装后入口选择 `/usr/bin/python3`（3.14.4，source/system），`--help` 和 `manage python --json` 均不写配置；配置保持 mode auto。
  - 有效 `RENORM_PYTHON=/home/xuxing/miniforge3/bin/python3` 选择第二份真实兼容解释器 3.14.7（source/environment），不写配置；无效 `RENORM_PYTHON=/nonexistent/override-python` 在加载应用前 exit 1，stderr 含 `RENORM_PYTHON` 与 Python 3.11+ 能力要求，无 Traceback/Usage，不写配置。
  - Explicit 通过符号链接 `linkdir/python3 -> /usr/bin/python3` 设置并保存链接路径；有效时 `manage python --json` effective source/config 且无 warning。删除链接后配置字节保持，维护查询仍 exit 0 并输出 “maintenance interpreter only” 及失效路径，effective 回退 `/usr/bin/python3` 且 `fallback=true`；普通工作区启动 exit 1 并在加载应用前拒绝，项目目录、配置和部署清单均不变。重新设置有效解释器或 `--set auto` 后恢复正常，`auto` 配置为 `{"mode":"auto","path":null}`；设置/重置 Python 仅改 Python 配置，Feature、语言组件、Provider 与部署清单不变。
  - 在部署清单临时加入遗留 `python: "/nonexistent/legacy-python"` 字段后，安装入口 `--help` 与状态查询仍成功且不使用该路径，配置仍为 auto，随后恢复清单原字节。
  - 使用部署制品内 `bin/renorm_app.py` 验证 `editor_env()` 与 `terminal_env()` 在父环境存在陈旧 `RENORM_PYTHON` 时均导出本次选定 `/usr/bin/python3`。
  - 对部署制品执行探测：`probe_python()` compatible、`data_filter=true`、8 个关键模块集合无编译源码；轻量 metadata 模式 `imports=false/compatible=false/potential_stable=true`；`validate_application_sources()` 校验 80 个发行 Python 源文件通过（与 macOS 计数一致）。
- **隔离核对**：验收前后正式用户路径元数据快照 `formal-before.txt`/`formal-after.txt`（各 25,763 行、10 个路径）`diff` 为空，**0 changed**；未修改正式安装、用户配置、项目数据、系统包或 Homebrew；未部署、未执行正式升级/迁移；无残留测试进程或 tmux/zellij/nvim 进程；未修改产品代码。

### 限制与待办

- Shared nvim 0.11.6 不满足当前文档支持的 Neovim 0.13.0+ 基线，不能作为步骤 15 最终真实验收的 Core 运行时；但本机已有符合版本要求的 Private Neovim，步骤 15 可使用该 Private Neovim 完成真实 Core 和工作区验收，无需升级 Shared Neovim。本次步骤 3 未执行真实 Neovim 交互验收，仅在隔离安装验证中用临时无操作 `nvim` 占位程序绕过无关 Core 编辑器检查，未修改实现，也不宣称完整 Neovim/Core/工作区交互已验收。
- 本机未运行依赖真实工作区/Neovim/PDF 的 `project-darwin.py` 等重测试（留待完整双平台验收步骤 15），本次只执行步骤 3 相关单元/契约、真实安装入口、发行构建与隔离性能验收。
- 步骤 3 的 `RENORM_PYTHON` 维护替代标记仅存在于当前进程及其子进程；没有新增持久状态、服务、缓存或兼容层。Windows 不支持；未进入步骤 4。

## 步骤 4：独立活动证据（审查后简化修正、macOS 复验、Ubuntu 专项验收、实机问题最小修复与最终收尾）

### 审查后简化修正范围（基于 `b8aa3f5` / `fe97647`；其中 `renorm ls` 仅直接证据路径已由最终收尾替换，见下文）

- **核心语义与 `renorm ls` 一致**：只要存在未关闭/存活的 RenormTerm 工作区（拥有的 Zellij 会话 socket、工作区 `/proc` scope、启动身份匹配的存活客户端或存活会话）或存活的持久终端（拥有的 tmux socket、Darwin owner 记录与匹配 boot/启动身份的生产者进程、Linux terminal/backend scope），即判 `active` 并阻止维护；全部关闭且无存活终端判 `inactive` 并允许维护。索引中的 `operation` 字段、过期终端记录、旧 PID 记录、Preview 资源目录本身不再阻止维护（Manager 操作不属于受保护运行时；工作区真正未关闭时仍有直接活动证据）。
- **显式三态**：`renorm_activity.activity()` 结果新增 `status`（`active` / `inactive` / `unknown`），并保留 `sessions`、`terminals`、`workspaces`、`unknown`、`evidence` 供消息/UI；`status_of()` / `blocks()` 统一判定（Active 或 Unknown 阻止，只有 Inactive 放行）。若同时存在已确认活动与不可验证的自有证据，状态为 Active，同时 `unknown=true` 并在 `evidence` 保留原因。
- **`renorm ls` 与维护共享底层判断**：`renorm_activity.py` 为唯一直接证据读取器。`Manager.workspaces()` 改为调用它，不再执行 `zellij`/`tmux` 命令、`discover()`、`live()`、`panes()`、`client_count()`，也不再通过 `locked(write=True)` 写入/初始化索引；它仅把共享结果的 `workspace_states` / 记录映射为 `Attached` / `Detached` / `Closed` / `Unknown` 行、`active`（非 Inactive，含 Unknown）和 Tasks 文案（存活终端数 / `persistent terminal state unverified` / `persistent terminals unavailable`）。`Manager.locked()` 复用 `renorm_activity.validate_index()`，删除重复索引校验与无调用者的 `_settle_terminals`；`renorm_maintenance` 的 `_active = renorm_activity.blocks`，活动读取只保留一份实现。
- **Preview 覆盖结论与删除**：源码核对 `config/nvim/lua/renorm/preview.lua` / `workspace.lua` 确认所有 Preview（PDF/Typst/Markdown/图片等）都通过 `workspace.open` 在所属工作区 Zellij 会话内创建 pane，不存在独立于工作区会话的 Preview 后端；工作区关闭后没有独立受管 Preview 运行时。因此删除 `renorm_activity` 中 Preview 全局/工作区目录扫描、`preview_state`、PID/mtime 比较及 `start_epoch`；Preview 目录（含存活子进程 PID 目录、旧 mtime、symlink）本身不再产生 Active/Unknown。Clean 的 `_stale_previews` 仅保留保守的进程存在性检查（进程退出才列为可清理缓存，PID 复用/无法验证则保留），不属于活动判断。
- **Unknown 边界收紧**：只有 RenormTerm 自有资源确实无法验证时才判 Unknown 并带具体路径/原因：不安全或不可读的 runtime socket root、不可读/损坏/不安全的自有项目索引、损坏/缺失/symlink/权限拒绝的 client 记录、损坏/不可读的 `tmux-owner.json` 或 pending 所有权、不可验证的 tmux socket、不可读的 Zellij socket/目录、Linux `/proc` scope 读取失败。损坏身份或权限错误不会被当作已退出：已用 `chmod 0` 文件/目录真实权限测试覆盖（非 root 环境）；`FileNotFound` 的并发消失视为正常退出，不判 Unknown。启动身份不匹配（复用 PID）、已退出 PID/Z/X 状态、旧 boot 的 owner 记录、连接被拒的 stale socket 均为 Inactive 证据而非 Unknown；无关 tmux/进程、缺失或损坏的 `zellij`/`tmux`/`systemctl`、Manager 记录/进程不构成活动或 Unknown。
- **低层逻辑合并**：进程身份/启动身份与平台接口仍集中在 `renorm_process.py`（Darwin `/bin/ps`/`sysctl`，Linux `/proc`）与 `renorm_linux.activity_scopes(tag)`；`renorm_activity.backend_owner` 同时供活动判断与 `DarwinManager.backend_owner`；socket 探测、索引校验、终端标签映射只保留一份。未引入新的持久状态、服务、配置项、复杂进程追踪或额外抽象层；步骤 5 的启动与维护共同锁仍未实现。
- **测试与文档修正**：`tests/activity.py` 重写为 **15** 个用例，覆盖真实 Unix socket/子进程、正常关闭/退出、复用 PID、损坏/缺失/权限拒绝证据、显式 Active/Inactive/Unknown、`renorm ls` 与维护共享的直接列表（`Manager.workspaces` 在 `tool_command` 抛错下仍工作）、关闭 UI 存活终端、Preview 资源不作为独立活动而 Clean 仍按进程退出清理、Linux `/proc` scope 合成集成、无修改只读。`tests/project-unit.py` 更新 workspace 列表测试为直接证据（不再 mock zellij/tmux/panes），`tests/maintenance.py`/`tests/distribution.py`/`tests/python-runtime.py` 清理旧 `previews`/`operations` 补丁形状并显式使用新状态；`tests/refactor_contracts.py` 重写步骤 4 四条探针（含在阻断 Core/Manager 模块且受管命令损坏的子进程中独立检查、`renorm ls` 无 Core 共享检查、权限/损坏身份 Unknown、Preview 覆盖与 scope 分类、活动时只读查询/列表不写状态）；`docs/architecture.md` 同步 `renorm ls` 直接证据与 Preview 覆盖说明。

### 审查收尾修复（损坏启动身份与自有记录读取）

- **启动身份校验**：`renorm_process.valid_start(value)` 统一验证记录中的 PID 启动身份格式（Darwin `lstart` 的 `%a %b %d %H:%M:%S %Y`，Linux `/proc/<pid>/stat` 十进制 starttime ticks）。`renorm_activity` 在读 client/owner 记录时先验证格式，`_live_process` 也拒绝异常格式；格式合法但不等于当前进程 `identity.start` 才判为 PID 复用/旧记录（Inactive），格式损坏（如 `start="reused"`、非格式字符串）判为 Unknown 并报告记录路径，不再当作进程已退出。
- **自有记录读取**：新增 `_read_record()`（`lstat` 区分缺失/权限错误/异常类型，`O_NOFOLLOW|O_NONBLOCK` 打开并 `fstat` 确认为普通文件后读取），用于 `client.json` 与 `tmux-owner.json`；`_read_clients` 与 `backend_owner` 对不存在记录跳过/按缺失处理（stale token 记录不阻塞），对权限/IO 读取失败判 Unknown（不误判缺失而放行），对 symlink、目录、FIFO、socket/设备等异常类型拒绝并判 Unknown（不阻塞读取）。`renorm_managed.read_project_index` 同样改为 `lstat`+安全打开+普通文件校验，索引缺失返回空/Inactive、权限错误 Unknown、symlink/目录/FIFO 等拒绝，`Manager.locked` 与活动读取共用；`_read_index` 移除会吞掉权限错误的 `lexists` 前置判断。无 Preview 追踪、新持久状态或抽象层变化。
- **Boot UUID 格式校验（2026-12-25 补充）**：`renorm_process.valid_boot_id(value)` 校验规范 UUID 格式（8-4-4-4-12 十六进制，大小写均可）；`boot_id()` 对平台返回值也做格式校验，格式无效抛出错误。`renorm_activity.backend_owner` 先校验 `tmux-owner.json` 中 `boot` 的 UUID 格式并校验当前 `boot_id()` 返回值：任一无效格式判 Unknown 并报告 owner 记录路径；只有两边都是合法 UUID 且大小写无关比较不相等时，才判旧启动记录（Inactive，不阻止）。`tests/activity.py` Darwin owner 用例新增无效格式 `"different"`/`not-a-boot-uuid` → Unknown、合法不同 UUID → Inactive、合法同值不同大小写 → Active；`tests/project-unit.py` 更新 owner 用例为合法 UUID 并新增无效格式 Unknown 断言；`tests/refactor_contracts.py` 未知证据探针新增无效 boot UUID → Unknown 与合法不同 boot UUID → Inactive。
- **测试更新**：`tests/activity.py` 增至 **16** 个用例：合法不同启动格式判 Inactive，`start="reused"/"not-a-start"` 判 Unknown（client 与 Darwin owner 均覆盖）；缺失 `client.json` 不阻止、损坏/权限拒绝/`start` 非法/directory/FIFO/symlink 类型判 Unknown（非 root 真实 chmod 0）；索引缺失 Inactive，symlink/directory/FIFO/权限拒绝分别判 Unknown 并有具体路径/类型原因；保留 Preview 覆盖、共享 `renorm ls`、scope 等既有用例。`tests/project-unit.py` owner 用例改用合法不同 start 验证复用，另增损坏 start 断言 Unknown；`tests/refactor_contracts.py` 的 `ACT-UNKNOWN-EVIDENCE-BLOCKS-WITH-REASON` 探针覆盖合法 PID mismatch、损坏 start、缺失记录、权限拒绝、目录/symlink 异常类型与索引损坏。

### macOS 最终验证命令与结果（2026-12-25，审查收尾修复后）

隔离 Python 仍为 uv CPython **3.12.16**（`/Users/xuxing/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin/python3.12`），所有命令带 `-B`。最新报告目录（隔离保留，可审核后删除）：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step4-bootuuid.AEJsBl/`（此前报告目录保留作历史记录）。

```bash
PY=/Users/xuxing/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin/python3.12
"$PY" -B tests/refactor_contracts.py --json "$REPORT/contracts-required.json"
"$PY" -B tests/activity.py -v
"$PY" -B tests/refactor_baseline.py --timeout 300 \
  --json "$REPORT/baseline.json" --log-dir "$REPORT/logs"
"$PY" -B tests/refactor_contracts.py --observe --json "$REPORT/contracts-observe.json"
```

- **必需契约（步骤 1–4）**：`OK: 31 required contract(s) passed at steps [1, 2, 3, 4]`，exit **0**；JSON `required=31, failures=[]`；步骤 4 四条全部 PASS（`ACT-READ-AND-MANAGER-ALLOWED`、`ACT-INDEPENDENT-OF-CORE-AND-MANAGER`、`ACT-UNKNOWN-EVIDENCE-BLOCKS-WITH-REASON`、`ACT-CLOSED-UI-LIVE-TERMINAL`），其中未知证据探针报告合法 PID/boot UUID mismatch 与 Preview/operation/缺失记录不阻止，损坏 start/boot UUID、权限拒绝与异常类型自有证据判 Unknown。
- **聚焦活动套件**：`Ran 16 tests ... OK`，exit **0**（0 skip）。
- **完整 12 套件回归**：exit **0**，**12/12 passed**，无 failure/error/timeout；`Ran 790`，非 skip 通过 **781**，skip **9**（既有隔离环境资产边界，不计为通过），总耗时约 **182.9s**：
  - activity OK，Ran 16，0.215s
  - configuration OK，Ran 42（通过 40，skip 2），0.700s
  - dependencies OK，Ran 52，24.895s
  - distribution OK，Ran 76，94.049s
  - maintenance OK，Ran 189（通过 187，skip 2），22.165s
  - manager OK，Ran 175，20.400s
  - python-runtime OK，Ran 23，3.164s
  - project-unit OK，Ran 102，5.546s
  - platform-contract OK，Ran 13，4.007s
  - settings OK，Ran 35，0.848s
  - unicode-display OK，Ran 15，0.232s
  - validation OK，Ran 52（通过 47，skip 5），6.664s
- **只读全量观察**：exit **0**，`SUMMARY conforms=40, mismatch=33, not-probed=5, partial=20`，`error=0`；登记总数 **98**（另含 HARNESS，记录 99 条），步骤 4 四条全部 `conforms`；其余 33 mismatch / 20 partial / 5 not-probed 仍为未实施步骤的预期旧架构差异。
- **真实 macOS 平台/Core 缺失与制品**：`tests/activity.py`、契约探针实际使用真实 Unix socket、子进程启动身份、Darwin `/usr/sbin/sysctl` boot UUID 与 `/bin/ps`、真实 `chmod 0` 不可读文件/目录（非 root）及 FIFO/directory/symlink 异常类型；无 Core 子进程阻断模块导入与 `renorm ls` 共享只读检查保持通过；隔离本地制品 `scripts/package_release.py build --local` + `verify` 均 exit **0**（`renormterm-local-59185357560d5de9143c42ae2233cfb91ec0f2542223405b32935039fa3b5351.tar.gz`，artifact_id `59185357560d5de9143c42ae2233cfb91ec0f2542223405b32935039fa3b5351`，SHA-256 `9be009e498a4596921ef8820f0aa9e1a35880bd7b196bbda0ff30f8c5097d2ec`，152 成员 / 151 发行文件，含 `bin/renorm_activity.py`）。
- **正式环境未修改**：10 个正式路径及子树元数据/内容/symlink 快照（各 6,672 行）验收前后 `diff` 为空：**0 changed**；未部署、未升级/安装、未修改正式配置或系统软件。测试自有临时目录/子进程已清理；最新报告目录可审核后删除。

### 实机验收最小修复与 Ubuntu 专项验收（2026-12-25，实际执行）

- **真实 macOS 验收发现两项问题的最小修复**：
  - **tmux backend 存活时不再把过期终端记录计为存活终端**：`renorm_activity._terminal_evidence()` 删除“backend 活着就把索引中所有终端记录逐个列为存活终端”的分支；仅 Linux `/proc` 中真实 `renorm-<tag>-terminal-<id>.scope` 成员对应的记录会以名称/工作区报告，否则 backend 仅报告 `private backend`，不把索引里的过期记录提升为存活终端，也不改写索引。参考旧 `Manager._settle_terminals`/`live` 以真实 tmux 会话清理过期记录的行为，适配为直接证据读取且只读；Unknown 判定与 Darwin owner/backend 活性语义不变。
  - **Zellij socket 识别与会话名映射**：`_zellij_activity()` 只扫描 `socket_root/contract_version_*` 目录下的候选 socket，不再扫描 socket root 自身（忽略 `nvim-<suffix>.sock` 等 Neovim RPC socket），继续跳过 `tmux`、`api`、`web_server_bus`、点文件和非 socket；对真实存活 socket 通过 server 进程 `--server <socket>` 加进程环境 `ZELLIJ_SESSION_NAME` 映射真实会话名（Linux 读取 `/proc/<pid>/cmdline`+`/proc/<pid>/environ`，Darwin 通过 `/bin/ps` 与 `ps eww` 读取同一进程证据），绝不执行 `zellij` 等受管命令。12 位十六进制会话 socket 如无匹配 server 进程或映射冲突/不可读判 Unknown 并报告具体路径；无进程映射的非会话内部 socket 忽略。旧式非哈希命名若存在匹配 server 进程仍按映射名称报告，保持重构前 `zellij list-sessions` 的真实会话语义；这是当时直接路径修复，`renorm ls` 随后在最终收尾恢复 Zellij/tmux 正常只读查询并保留维护直接证据修复，见下节。
- **测试更新**：`tests/activity.py` 增至 **19** 个用例（Linux 跳过 1 个 Darwin owner 用例）：新增 hash socket 文件名到 server 进程会话名映射、`nvim-*.sock`/`api`/`web_server_bus`/内部 socket 忽略、未映射 12 位 socket 判 Unknown 不冒充工作区、Darwin `ps` 输出解析单测；终端用例验证 tmux backend 存活但无 terminal scope 时仅报告 `private backend` 且不列出过期记录，有真实 terminal scope 时仍报告记录名与工作区活动。`tests/project-unit.py`/`tests/maintenance.py`/`tests/distribution.py`/`tests/refactor_contracts.py` 的合成 live socket 夹具改为创建带 `ZELLIJ_SESSION_NAME` 的假 Zellij server 进程或使用真实 scope 分类，避免 socket 文件名伪造会话名；契约探针保持无 Core 阻断、无状态写入和关闭 UI 存活终端语义。
- **聚焦检查与完整回归**：`tests/refactor_contracts.py --json ...` exit **0**，`OK: 31 required contract(s) passed at steps [1, 2, 3, 4]`；`tests/activity.py -v` exit **0**，`Ran 19 tests ... OK (skipped=1)`（Darwin owner 用例在 Linux 跳过）；完整 12 套件回归 exit **0**，**12/12 passed**，`Ran 793`，非 skip 通过 **779**，skip **14**（既有隔离资产/工具/平台边界 13 个 + activity Darwin owner 1 个，不计通过），总耗时约 **177.7s**；只读观察 exit **0**，`SUMMARY conforms=40, mismatch=33, not-probed=5, partial=20`，`error=0`，步骤 4 四条全部 conforms。
- **Ubuntu 隔离本地制品**：checkout `86456f7` + 本次最小修复；在隔离 HOME/XDG/TMPDIR 下 `scripts/package_release.py build --local` 与 `verify` 均 exit **0**；制品 `renormterm-local-069b06d21b64ea4236e305067325e399fee69c24cc46eab34c334e6c6d0f76b1.tar.gz`，artifact_id `069b06d21b64ea4236e305067325e399fee69c24cc46eab34c334e6c6d0f76b1`，SHA-256 `d90d502bb1b364070258c1e6fa5c50c0126bca575fde22e9c07f8467b935dba0`，152 个成员（151 项发行文件 + `artifact.json`）。使用 `install.sh --archive ... --yes --local --pilot` 隔离安装成功；`install.sh --local` 的 Core 编辑器检查仅使用临时无操作 `nvim` 占位程序（Shared nvim 0.11.6 低于支持的 0.13.0+ 基线），随后将既有 Private Neovim 0.13.0 所在 Private runtime 只读复制到隔离部署的独立 XDG data runtime 供真实工作区使用，正式环境源未修改，隔离副本在验收后清理。
- **Ubuntu 真实验收结果**（Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4，Zellij 0.46.1，tmux 3.6，Private Neovim 0.13.0；报告 `/var/tmp/rt-s4-ubuntu.IXb2jQ/`）：
  - **真实 Zellij 工作区与 socket/会话映射**：真实 session 文件为 `run/renormterm/contract_version_1/9a26f36fee5a`（12 位 hash，非会话名），同时 socket root 存在真实 Neovim RPC socket `nvim-c58513c1fa5e.sock`；真实 Zellij server PID `238968`、`/proc` start `18144721`、environ `ZELLIJ_SESSION_NAME=renormterm-c58513c1fa5e`、cgroup 为 `renorm-d7d7e14326-workspace-renormterm-c58513c1fa5e.scope`。活动判断 `sessions` 仅 `[renormterm-c58513c1fa5e]`，未报告 hash 文件名、`nvim-*.sock` 或内部 socket；`renorm ls --format tsv` 只显示该项目的 `Detached` 行，索引字节未变化。
  - **真实持久终端、tmux socket 与 cgroup scope**：真实持久终端 `fbf412400e304503978f57d17b7a614e`（`Terminal 1`）的 `/proc/<pid>/cgroup` 落在 `renorm-d7d7e14326-terminal-<id>.scope`（PID 239189），tmux backend 落在 `renorm-d7d7e14326-backend.scope`（PID 239188），真实 `run/renormterm/tmux` Unix socket 可连接；活动判断同时报告工作区与 `Terminal 1`，`renorm ls` 输出 `Detached` + `1 persistent terminal`；`renorm manage python --set auto` exit **1** 并共享报告 `workspaces: <project>; terminals: Terminal 1`，配置/索引不变；PATH 首位为会写标记并失败的假 `zellij`/`tmux`/`systemctl` 时 `renorm ls` 仍 exit **0** 且未执行任何受管命令。
  - **真实 `/proc` 客户端进程身份**：真实子进程 PID `239245`、start `18145034`，写入 `clients/<token>/client.json` 后 `renorm ls` 为 `Attached`；改为合法不匹配 start 为 `Detached`；真实终止进程后为 `Detached`；对记录 `chmod 0` 后为 `Unknown`，活动读取与维护阻塞均报告记录路径。
  - **实机问题回归（过期终端记录）**：停止真实 terminal scope 但保持 tmux backend 存活（额外未登记 tmux 会话），活动 `terminals` 仅 `["private backend"]`，不包含过期 `Terminal 1`；`renorm ls` 为 `Detached` + `persistent terminals unavailable`，维护阻塞仅报告 `terminals: private backend`，索引未改写。
  - **关闭 UI 后持久终端、恢复 Inactive 与真实 scope**：停止过期终端记录并新建真实持久终端后，通过真实 `renorm close <project>` 关闭工作区，Zellij 会话/workspace scope 消失而 terminal scope 保持；活动 `sessions=[]`、`terminals=["Terminal 1"]`，`renorm ls` 为 `Closed` + `1 persistent terminal`，维护阻塞仅报告终端；停止 terminal/backend 后活动 `inactive`、`renorm ls` 无活动行，`renorm manage python --set auto` exit **0**。另用真实 `systemd-run --user --scope` 创建无 socket 的 `renorm-d7d7e14326-workspace-renormterm-scopeprobe.scope`，活动通过真实 `/proc` cgroup 报告 `renormterm-scopeprobe` 并阻止维护，停止 scope 后恢复 inactive；最终无残留 scope/进程。
- **隔离核对**：验收前后 10 个正式路径元数据快照各 25,763 行，`diff` 为空：**0 changed**；未部署、未升级/安装、未修改正式配置或系统软件；测试自有隔离目录/进程已清理，重副本已删除，仅保留日志/报告/制品用于审核（可删除）。

### 最终收尾：正常状态查询复用工具，维护安全保持直接证据（2026-12-25，提交 `4adbfd4`）

- **触发问题与边界**：`16141e9` 中 `renorm ls` 完全改用直接证据后，Darwin 上没有 Linux per-terminal scope 时只能报告 `private backend`，无法给出存活终端数量，关闭 UI 且仅剩存活终端时甚至得到不可用/不活跃行；这牺牲了重构前 `renorm ls` 的用户可见行为。最终收尾明确区分：维护修改阻止继续由 `renorm_activity.activity()` 的直接证据独立判定，不执行 Zellij/tmux/systemctl；`renorm ls` 作为正常状态查询优先使用现有工具只读查询，仅在工具不可用时使用直接证据作保守回退。
- **最小实现**：
  - `renorm_activity.read_index()` 提供共享校验后的只读索引读取；`Manager.workspaces()` 通过它读取索引，不调用 `discover()`、不创建/初始化索引、不执行 `locked(write=True)` 或清理写入。
  - 正常路径恢复 `Manager.zellij_sessions()` / `panes()` / `client_count()`：返回 `Attached` / `Detached` / `Closed` / `Unknown`；`tmux_available()` + `live()` 的只读 `tmux list-panes -a` 结果用于过滤过期终端记录，Tasks 按真实存活记录计数。`Manager._exited_terminal_ids()` 提取原先在 `workspaces` 与 `terminals` 重复的“不在真实 tmux 会话且 terminal scope 为空”判定，`terminals()` 与列表共用；列表本身只读过滤，不删除索引记录。
  - 工具不可用（缺失、命令失败、返回不可验证）时按需调用共享 `renorm_activity.activity()`：工作区状态采用其直接证据；终端 Tasks 报告 `persistent terminals unavailable` 或 `persistent terminal state unverified`；观察到 backend/terminal/unknown 活动时保守保留行，索引中仅有过期记录且直接证据确认无活动时不显示活动行。未新增配置、状态、后台服务或抽象层。
  - 维护直接证据的两个实机修复保持不变：`_terminal_evidence` 在无逐终端映射时只报告 `private backend`，不再把索引过期终端当存活；`_zellij_activity` 只识别 `contract_version_*` 下的真实会话 socket，并通过 server 进程环境映射会话名。`docs/architecture.md` 同步正常工具查询、只读过滤与维护直接证据边界。
- **测试更新**：`tests/project-unit.py` 恢复工具路径基线测试并新增普通列表不调用直接扫描、过期终端只读过滤不改索引、tmux 状态不可验证/后端不可用保守保留记录等用例（共 104）；`tests/activity.py` 聚焦工具不可用回退与未知终端状态（19）；`tests/refactor_contracts.py` 更新 `ACT-READ-AND-MANAGER-ALLOWED`、`ACT-INDEPENDENT-OF-CORE-AND-MANAGER`、`ACT-CLOSED-UI-LIVE-TERMINAL` 探针与契约说明，区分维护直接证据和可临时生成工具缓存的正常只读查询，仍校验配置、安装数据、项目文件和受管记录不变（31/31 通过）。
- **macOS 最终定向与完整回归（2026-12-25，隔离环境）**：
  - `tests/activity.py`：`Ran 19 tests ... OK`；`tests/project-unit.py`：`Ran 104 tests ... OK`；`tests/refactor_contracts.py`：`OK: 31 required contract(s) passed at steps [1, 2, 3, 4]`，exit 0。
  - 完整 `tests/refactor_baseline.py --timeout 300`：exit **0**，**12/12 passed**，无 failure/error/timeout；`Ran 795`，非 skip 通过 **786**，skip **9**（配置 2、maintenance 2、validation 5，均为既有隔离资产边界），约 185s。分套件：activity 19、configuration 42（skip 2）、dependencies 52、distribution 76、maintenance 189（skip 2）、manager 175、python-runtime 23、project-unit 104、platform-contract 13、settings 35、unicode-display 15、validation 52（skip 5）。
  - `tests/refactor_contracts.py --observe`：exit **0**，`SUMMARY conforms=41, mismatch=33, not-probed=5, partial=20`，`error=0`；登记 99 条（含 HARNESS），步骤 4 四条全部 conforms。
  - 报告目录：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step4-final/`（`baseline.json`、`logs/`、`observe.json/.txt`）。
- **macOS 真实隔离制品验收（最终收尾提交）**：
  - 从干净的提交 `4adbfd48a5e2d781a4b68562bb98508bb79b375f` 隔离执行 `scripts/package_release.py build --local` 与 `verify`，均 exit **0**；制品 `renormterm-local-0203fb9f8a17f17ee959cbd1b27cb9c18b85bb2a6b4d7802dd0fdb486b88efd7.tar.gz`，artifact_id `0203fb9f8a17f17ee959cbd1b27cb9c18b85bb2a6b4d7802dd0fdb486b88efd7`，SHA-256 `c5507df2c6790ee6705033fd11f675528717a917d86f644d0e1d85bfeb1175a0`，152 个成员，`artifact.json` 标记 `dirty=false`、`revision=4adbfd4…`。
  - 使用真实 Zellij **0.46.2**、tmux **3.8a**、Neovim **0.13.0**、真实 Frontend PTY、隔离 HOME/XDG 与只读复制 runtime；未部署、未使用正式运行状态。真实流程：打开工作区并创建/命名持久终端 A、B → 关闭工作区 → 通过 A 的真实 zsh `exit` 退出 A → 通过 B 的真实 zsh `exit` 退出 B。报告：`<rt-step4-final>/acceptance-committed/acceptance.json`。
  - 阶段结果：
    1. 工作区打开、A+B 存活：真实 live 2，索引 2；`renorm ls` = `Attached / 2 persistent terminals`；维护 `manage python --set auto` exit 1，报告 `workspaces: <project>; terminals: private backend`；直接 activity `active`、`unknown=false`。
    2. 工作区关闭、A+B 存活：live 2，索引仍 A/B；`renorm ls`（默认与 `-a`）= `Closed / 2 persistent terminals`；维护 exit 1，报告 `terminals: private backend`；backend owner 进程存活、tmux server 存活；activity `active`。
    3. A 退出、B 存活：真实 live 仅 B，索引仍是 A+B（只读未清理）；`renorm ls`（默认与 `-a`）= `Closed / 1 persistent terminal`，过期 A 不再误计；维护仍 exit 1，仅报告 `terminals: private backend`，不再列出已退出的 A；activity `active`、`unknown=false`。
    4. B 退出、无终端：真实 live `{}`，索引仍残留 A/B；`renorm ls` 默认仅表头、`-a` = `Closed` 且 Tasks 为空；维护 `manage python --set auto` exit **0** 放行；activity `inactive`、`terminals=[]`、`unknown=false`；tmux owner 进程已退出（`alive=false`），残留 socket 文件连接探测为 `inactive`、owner 记录残留但不再阻止。验收结束隔离 base 已删除，无残留测试进程。
- **Ubuntu 定向复验（2026-12-25，提交 `4adbfd4`，真实 Linux 环境）**：
  - 环境：Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4，Zellij 0.46.1，tmux 3.6；仓库 fast-forward 到 `4adbfd4`，工作树干净，报告 `/var/tmp/rt-s4-ubuntu-final/`。
  - 定向套件：`tests/refactor_contracts.py` → exit 0，`OK: 31 required contract(s) passed at steps [1, 2, 3, 4]`；`tests/activity.py` → `Ran 19 tests ... OK (skipped=1)`（仅 Darwin owner 用例跳过）；`tests/project-unit.py` → `Ran 104 tests ... OK`；`tests/maintenance.py` → `Ran 189 tests ... OK`。
  - 真实 Linux 终端/scope 复验：在隔离 HOME/XDG 中只读复制真实 runtime commands/依赖记录，用真实 `Manager.new_terminal()` 创建 A/B，并由真实 tmux 与 `/proc` cgroup scope 驱动；脚本与完整证据 `<report>/ubuntu_real.py`、`ubuntu-real.json`。阶段 1（工作区记录标记为 closed、A+B 存活）：`renorm ls` = `Closed / 2 persistent terminals`，维护 exit 1 报告 `terminals: A, B`，activity `active`、`terminals=["A","B"]`。阶段 2（A 真实 kill-session 且 terminal scope 消失、B 存活）：索引仍 A/B 字节不变，`renorm ls` = `Closed / 1 persistent terminal`，维护 exit 1 仅报告 `terminals: B`，activity `active`、`terminals=["B"]`。阶段 3（B 也退出，terminal/backend scope 均消失）：`renorm ls` 默认仅表头、`-a` = `Closed` Tasks 空，维护 exit 0，activity `inactive`、`terminals=[]`、`unknown=false`，索引仍保持 A/B 字节不变。首次脚本仅因多终端标签顺序断言固定为 `A,B` 而实际按 ID 排序输出 `B,A` 失败；修正测试断言后完整通过，非产品缺陷。验收结束临时 base 与测试进程均已清理（`base_exists=False`、`remaining=[]`，无残留 scope）。
- **边界与未变更项**：维护阻止条件继续严格独立于 Core/Manager/受管工具；正常 `renorm ls` 仍是只读视图，不修改配置、项目索引或安装事实（工具探测可能生成现有机制的运行时/验证缓存，已由契约区分）；未执行步骤 5 的启动/维护共同锁竞态实现或故障注入，未部署、未合并分支。未在本轮重跑完整 `project-darwin.py` / `project-host.py` GUI 重型套件（留步骤 15），但本轮已完成真实隔离 Frontend、Zellij、tmux 和 Ubuntu `/proc` scope 的针对性验收。

### 限制与待办

- 本次已完成步骤 4 最终收尾、macOS 完整回归与真实制品三阶段验收、Ubuntu 定向/真实 Linux scope 复验；完整 GUI 重型套件（`project-darwin.py`/`project-host.py`/Neovim-PDF 交互）留待步骤 15 双平台验收。本次未修改启动/维护协调，不宣称解决步骤 5 竞态。
- Shared nvim 0.11.6 不满足当前文档支持的 Neovim 0.13.0+ 基线，不能作为步骤 15 最终真实验收的 Core 运行时；但本机已有符合版本要求的 Private Neovim，步骤 15 可使用该 Private Neovim 完成真实 Core 和工作区验收，无需升级 Shared Neovim。本次步骤 3 未执行真实 Neovim 交互验收，仅在隔离安装验证中用临时无操作 `nvim` 占位程序绕过无关 Core 编辑器检查，未修改实现，也不宣称完整 Neovim/Core/工作区交互已验收。
- `renorm ls` 正常复用 Zellij/tmux 只读查询，工具不可用时回退到不依赖 Core/Manager 的直接证据；维护阻止始终直接读自有证据、不执行受管命令。未登记但存活的会话 socket/scope 仍会阻止维护并通过 `sessions` 报告，但不会凭空生成索引项目行；Manager UI 独立入口与完整打开语义仍属步骤 13。未开始步骤 5（启动与维护共同锁/故障注入未实现）；未部署、未合并分支。

## 步骤 5：启动与维护共同锁（macOS 实施与完整回归、Ubuntu 实机定向验收完成）

### 实现范围（提交 `d0bb1c0`）

- **唯一维护独占锁复用**：在 `renorm_maintenance` 提取 `exclusive(app)`（对 `app.STATE` 目录 `O_DIRECTORY|O_NOFOLLOW` + `flock(LOCK_EX)`），`locked()` 在其上保留既有的激活恢复、包事务恢复与部署检查；`renorm_managed.workspace_start(app)` 改用同一 `exclusive` 锁，而不是另建锁或共享锁。启动在 `workspace_start` 中仍拒绝未恢复的激活/包事务证据（且不自行执行维护恢复），锁在进程创建、等待活动证据和登记期间保持，退出/异常时由 `finally` 或内核自动释放。没有“启动中”标记文件、超时推定安全、第二套锁服务或新的持久状态。
- **工作区启动临界区**：`Manager.ensure_ui` 作为公共入口持有 `workspace_start`，调用无重入假设的内部 `_prepare_ui` 完成依赖验证、检查/创建 Zellij 会话、等待会话/编辑器 pane 可查询以及索引登记；失败后的交互式恢复在释放锁之后运行（保留既有失败恢复行为）。`DarwinManager._prepare_ui` 沿用 Darwin 的 `startup_lock`/bootstrap 启动路径并继承同一外层启动锁，不重复取得维护锁。`Manager.open` 在锁内完成依赖预检与项目发现/迁移到 origin 的判断，锁释放后才运行长时间客户端/编辑会话；启动等待维护事务完成后再读取新配置/安装状态。`Manager.frontend` 的其他打开路径仍经 `ensure_ui` 的统一入口。
- **持久终端统一创建入口**：`Manager.new_terminal` 以 `workspace_start` 包裹无锁内部 `_new_terminal`，在锁内从空闲启动私有 tmux backend/创建会话并登记 terminal record；已有的打开中终端/工作区加入也走同一入口，不再存在从完全空闲到受保护运行时的维护竞态。等待终端活动证据有界（既有 3 秒创建等待）不是锁安全超时；实际保护仍依赖独立活动证据。
- **活动与故障边界**：不修改 `renorm_activity` 的分类规则，不实现步骤 8 的计划文件/全局执行计划。子进程创建后、正常登记前启动器异常退出时，锁由内核释放，而 Zellij/tmux 已创建的真实 socket/server/owner/scope 证据仍能被后续维护直接发现并阻止；“杀进程/仅剩 stale socket 残留文件”由步骤 4 的活动规则分类为 Inactive，不因文件存在阻止维护。
- **测试与文档**：新增 `tests/refactor_lock.py`（隔离测试中的真实 Unix socket/长驻 server/flock/故障注入夹具，不触碰正式环境）与 `tests/startup-lock.py`（7 个聚焦用例，加入 `tests/refactor_baseline.py` 的 13 套件）；`tests/refactor_contracts.py` 启用步骤 5（`ENABLED_STEPS={1,2,3,4,5}`）并为 6 条步骤 5 契约提供可执行探针（原有 `LOCK-MAINTENANCE-EXCLUSIVE-BASELINE` 继续保留）；`docs/architecture.md`、`docs/development.md` 更新共同锁语义与测试入口。没有暂时停用的产品功能。

### macOS 验证命令与结果（2026-12-25，实际执行）

使用隔离 uv CPython 3.12.16、`-B`，所有子进程使用临时 HOME/XDG/TMPDIR 与 `isolation.owned_process` 回收；报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step5-mac/`（保留供审核，可删除），契约报告 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step5-contracts.json`。

```bash
PY=/Users/xuxing/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin/python3.12
"$PY" -B tests/refactor_contracts.py --json <report>/rt-step5-contracts.json
"$PY" -B tests/startup-lock.py -v
"$PY" -B tests/refactor_baseline.py --timeout 300   --json <report>/baseline.json --log-dir <report>/logs
"$PY" -B tests/refactor_contracts.py --observe --json <report>/observe.json
```

- **必需契约**：`OK: 37 required contract(s) passed at steps [1, 2, 3, 4, 5]`，exit **0**。步骤 5 六条新探针全部 PASS：`LOCK-STARTUP-OUTERMOST-SAME-LOCK`（维护持锁时启动未预检/建索引/启动运行时，释放后读取新状态）、`LOCK-STARTUP-RELEASE-AFTER-VISIBLE`（启动在真实子进程就绪期间持锁，等待维护随后看到 active）、`LOCK-MAINT-WAIT-THEN-RECHECK`（等待启动结束后重新检查活动并拒绝变更）、`LOCK-NO-REENTRANT-INTERNAL`（UI 启动、终端创建与 open 不调用 `locked`/不死锁）、`LOCK-CRASH-BEFORE-REGISTRATION`（工作区与终端分别在登记前 `os._exit(91/92)`，存活证据仍阻止维护；杀掉服务器后残留 stale socket 不阻止）、`LOCK-WAIT-READS-NEW-STATE`（等待维护完成后读取新状态）。
- **新增聚焦套件**：`tests/startup-lock.py -v` → `Ran 7 tests ... OK`，exit **0**；覆盖真实跨进程 flock 竞争、启动锁在独立证据可见前不释放、维护等待后重查拦截变更、持久终端共同入口、无重入内部调用、工作区/持久终端创建后登记前崩溃、退出后锁释放及残留 socket 不阻塞。
- **完整 13 套件回归**：exit **0**，**13/13 passed**，无 failure/error/timeout；`Ran 802`，非 skip 通过 **793**，skip **9**（配置 2、maintenance 2、validation 5，均为此前已记录的隔离运行环境资产边界），总耗时约 **191s**。分套件：activity 19、configuration 42（skip 2）、dependencies 52、distribution 76、maintenance 189（skip 2）、manager 175、python-runtime 23、project-unit 104、platform-contract 13、settings 35、startup-lock 7、unicode-display 15、validation 52（skip 5）。`tests/manager.py` 的既有工作区启动、恢复与索引测试全部通过。
- **只读全量观察**：exit **0**，`SUMMARY conforms=46, mismatch=30, not-probed=3, partial=19`，`error=0`；登记总数 99 条（含 HARNESS），步骤 5 六条加入 conforms，其余 mismatch/partial/not-probed 仍属后续未实施步骤的预期旧架构差异。
- **隔离/范围**：只使用测试自有的临时 socket/进程与隔离环境，测试清理了所有 fake Zellij/tmux server；未运行正式安装/部署/升级/迁移，未修改用户配置或系统软件；未重跑重型 GUI `project-darwin.py`/`project-host.py`（留步骤 15）。

### Ubuntu 专项验收结果（2026-12-25，实际执行）

- 环境：Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4，git 2.53.0；检出提交 `d0bb1c0`（工作树干净），报告目录 `/var/tmp/rt-s5-ubuntu.0tdmH2/`（隔离保留，可审核后删除）。
- 执行命令（隔离 HOME/XDG/TMPDIR 由测试设施创建；`-B`）：

```bash
cd ~/Projects/RenormTerm
/usr/bin/python3 -B tests/refactor_contracts.py --json "$REPORT/contracts-required.json"
/usr/bin/python3 -B tests/startup-lock.py -v
/usr/bin/python3 -B tests/activity.py -q
/usr/bin/python3 -B tests/project-unit.py -q
/usr/bin/python3 -B tests/maintenance.py -q
/usr/bin/python3 -B tests/manager.py -q
/usr/bin/python3 -B tests/refactor_contracts.py --observe --json "$REPORT/observe.json"
```

- **必需契约**：`OK: 37 required contract(s) passed at steps [1, 2, 3, 4, 5]`，exit **0**；步骤 5 六条探针全部 PASS。
- **聚焦共同锁套件**：`tests/startup-lock.py` exit **0**，`Ran 7 tests ... OK`；在真实 Linux 进程、真实 `/proc` 活动读取、真实 Unix socket 与跨进程 `flock` 上验证维护/启动双向等待、SIGKILL 进程终止、故障注入退出 91/92、残留 socket 不误判活动及无重入调用。
- **受影响回归**：`activity` exit **0**（Ran 19）、`project-unit` exit **0**（Ran 104）、`maintenance` exit **0**（Ran 189）、`manager` exit **0**（Ran 175）；`--observe` exit **0**，`conforms=46, mismatch=30, not-probed=3, partial=19`、`error=0`。
- **隔离核对**：验收前后对 10 个正式用户路径生成相同格式的元数据快照 `formal-before.txt`/`formal-after.txt`（各 3419 行），`diff` 为空（`formal-diff.txt` 0 行），**0 changed**；未执行部署/安装/升级/迁移，未修改正式配置或系统软件；验收结束无残留 fake server 进程（`ps` 过滤为空）。

### 限制与待办

- 本步骤只解决启动与维护共同锁协调；未实现步骤 8 的全局执行计划、未实现步骤 6 的 Private 记录/健康模型，也不改变步骤 4 的活动证据规则。没有新增持久化状态、后台服务或超时安全性假设。
- `tests/startup-lock.py` 与契约探针使用真实 OS flock、进程、Unix socket、SIGKILL 和故障注入，并以受控 fake Zellij/tmux server 代替完整应用 GUI/Core 工具交互；真实 Zellij/tmux/Neovim/Ubuntu scope 的端到端交互验收已在步骤 4 记录，完整 GUI/PDF/语言服务验收留待步骤 15 双平台验收。Ubuntu 本轮按阶段纪律只运行相关套件与契约，不重复全量 13 套件矩阵。
- Shared nvim 0.11.6 不满足 Neovim 0.13.0+ 基线的既有环境限制仍保留；未部署、未合并分支、未进入步骤 6。

## 步骤 6：Private 记录、健康和所有权（macOS 实施与聚焦验收、Ubuntu 定向验收完成）

### 实现范围（提交 `ecd6221`）

- **唯一权威记录**：新增 `bin/renorm_private.py`，记录文件 `STATE/private-installations.json`（`SCHEMA_VERSION=4`，即 `renorm_deps.DEPENDENCY_SCHEMA_VERSION=4`）。每条记录只保存 `dependency`、`backend`（Official Release/Mason）、`location`、`version`、`pin`、受管 `files`（相对路径、文件类型/权限、大小、SHA-256 或符号链接目标）以及 Mason `receipt`（路径、来源、版本和摘要）。Provider、Feature、执行计划引用、运行健康、共享路径和其他状态均不进入记录；无新依赖，新增文件列入 `scripts/release-files.txt`（152 项）。
- **健康派生**：`classify`/`health` 以记录、真实文件系统与当前 `deps/tools.json`/`deps/mason*.txt` 规格计算 `not-installed`、`healthy`、`broken`（`missing`/`incomplete`/`corrupt`/`pin-mismatch`/`receipt-invalid`/`ownership-unknown`）、`pending`、`residual`、`ownership-unknown`。权限/IO 不可读为待确认且重复检查不变成异常、不改写记录；无记录但有 `.renorm-managed.json` 的受管文件为所有权残留；无记录的外部/未知文件为所有权不明，不认领、不删除。健康只读记录与当前规格，不读取配置、Provider、Feature 或执行选择；Provider 为 Shared 时记录健康不变。
- **格式边界与旧来源删除**：`DEPENDENCY_SCHEMA_VERSION` 从 3 升至 4。`runtime/dependencies.json` 只允许 `{schema:4, selected:{...}}` 执行绑定；删除 `mason-selected.txt`、旧 runtime `verified`/`releases` 字段及其读写方，`config/nvim/lua/renorm/bootstrap.lua` 从新记录派生 Mason 意愿（安装调用显式传入本次范围）。`require_current_schema`、`read_runtime_selection`、记录读取与写入均对旧 schema 3、损坏 JSON、符号链接/不安全 owner/权限、未知字段和 `state/dependencies.json` 旧 `mason`/`private_files`/`mason_packages` 字段只读拒绝，绝不转换或覆盖。`state/dependencies.json` 仅继续承载共享/系统/事务等非 Private 所有权记录。
- **保留入口切换**：`renorm_app.install` 在暂存/准备完成后从实际安装内容生成/刷新记录（写入所有权标记后捕获内容摘要），在 managed activation 中通过新增 `activation_paths["private"]` 与 runtime/config 一并提交或回滚；非 managed 路径注册记录回滚。删除/显式清理仅在操作结果提交时删除记录，留下的文件只会成为残留。`renorm_deps` 的 Private 候选、私有工具列表、Mason 所有权和刷新判断均改读记录，不再读旧 runtime proof/`sync_mason_records`/`mason-selected.txt`；验证缓存/兼容性检查先投影记录健康，pending 先于文件探测处理。
- **独立 Private 维护**：`plan_package_repair` 重写为基于记录状态的操作计划：仅明确 Install 可用于无记录目标，仅 Broken 可 Repair，待确认不修复，残留/所有权不明明确拒绝并保留；`options.private_repair_targets` 让显式的 Private 修复/安装在不改变保存的 Provider 配置下执行。Manager/CLI 的配置 Apply、显式包修复/卸载计划、Package Uninstall 使用同一记录来源；删除指定安装时移除记录而不改变 Provider/Feature，也不级联依赖。`plan_clean`/`apply_clean`、应用 Upgrade 等旧实现因仍读取旧选择/旧所有权/旧健康，按阶段规则已从入口撤下。

### 暂时撤下的能力与受影响用例（不属于最终缺功能）

| 暂时不可用的能力 | 原因 | 受影响旧入口/测试 | 恢复步骤 |
| --- | --- | --- | --- |
| 应用 Upgrade：`renorm manage upgrade`、`_apply-upgrade`、`renorm_managed.upgrade_artifact`/不同版本 `renorm manage deploy` | 旧实现依赖 runtime `verified/releases`、`mason-selected.txt` 和旧 `state` Mason 记录决定刷新/删除；新记录格式下不能双写或猜测 | `tests/maintenance.py` 中 `test_application_upgrade_*`、`test_prepared_upgrade_*`；`tests/distribution.py` 中 `test_application_upgrade_*`、`test_application_upgrades_*`、`test_upgrade_*`、`test_installed_upgrade_*`、`test_delegated_upgrade_*`、`test_deploy_local_managed_upgrade_*`、`test_existing_managed_upgrade_*`、`test_change_version_*`、`test_legacy_runtime_state_*`、`test_runtime_change_and_activation_failure_*` 等升级/制品切换用例；这些用例保留，未计为通过 | 步骤 11（按记录维护全部安装、Catalog 新增删除、格式预检与完整事务） |
| Clean/清理：`renorm manage clean`（含 `--remove-mason`）、Manager Clean Up、`plan_clean`/`apply_clean` | 旧实现按 Provider/使用情况清理 Private 副本并写旧 runtime/state 字段，违反步骤 6 记录权威与“不按 Provider/Feature 推断安装意愿” | `tests/maintenance.py` 中 `test_clean_*`、`test_core_*clean*`、`test_mason_clean_*`、`test_running_workspace_blocks_private_cleanup`、`test_shared_policy_clean_*` 等 Clean 用例；`tests/distribution.py` 中 `test_reviewed_clean_*`、`test_unsafe_old_versions_*` 等 Clean 用例；这些用例保留，未计为通过 | 步骤 12（基于所有权与资源规则的 Clean，随后步骤 14 UI 交互） |

- 其它旧回归夹具中仍有直接写旧 `runtime/dependencies.json` 的 `verified/releases/policy` 字段、旧 pin/收据字段或旧 `state/dependencies.json` Mason 记录的用例（`maintenance`/`manager`/`validation`/`distribution` 的一部分）；这些测试所断言的是步骤 6 已删除的旧状态来源，未作为通过计入。聚焦的新记录套件、受影响的配置/依赖/项目套件以及步骤 1–6 必需契约全部通过。后续迁移对应入口时须更新为记录夹具并重新从真实入口验证。

### macOS 聚焦验证与制品（2026-12-25，实际执行）

- 所有必跑命令使用隔离 uv CPython 3.12.16 和 `-B`；报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step6-mac/`（隔离保留，可审核后删除）。
  - `tests/refactor_contracts.py --json ...` → exit **0**：`OK: 44 required contract(s) passed at steps [1, 2, 3, 4, 5, 6]`；步骤 6 七条（`HEALTH-*` 六条、`FMT-DEPENDENCY-FORMAT-DECLARATION`）全部 PASS。
  - `tests/refactor_baseline.py --timeout 300 --suite private-records --suite private-maintenance --suite dependencies --suite configuration --suite project-unit --suite activity --suite startup-lock --suite python-runtime --suite settings --suite platform-contract --suite unicode-display` → exit **0**，**11/11 passed**：private-records 20、private-maintenance 6、dependencies 52、configuration 42（skip 2）、project-unit 104、activity 19、startup-lock 7、python-runtime 23、settings 35、platform-contract 13、unicode-display 15（共 Ran 336，非 skip 334，skip 2，无失败/错误/超时）。
  - `tests/private-records.py -v` 覆盖未安装/健康/缺失/损坏/不完整/符号链接替换/pin/收据/权限待确认/残留/所有权不明/旧格式只读拒绝/原子私有写/Provider 独立；`tests/private-maintenance.py` 覆盖真实保留安装入口写记录、显式删除只留残留、Shared Provider 下私有修复/卸载计划与待确认不修复。
  - 只读观察 `--observe` → exit **0**：`SUMMARY conforms=53, mismatch=25, not-probed=2, partial=18`，`error=0`；mismatch/partial 为后续步骤决策表或旧架构差异，未计为通过。
  - 本地制品构建/校验：`python3 -B scripts/package_release.py build --local --output-dir <report>/dist` exit **0**，`verify <archive>` exit **0**，artifact_id `644db1ce6e266cc3d86be855b120dc5d91759d88f7e20381d99949ee8e7b1e01`（152 项发行文件随 Git 跟踪，含 `bin/renorm_private.py`）；未部署。

### Ubuntu 定向验收结果（2026-12-25，实际执行，报告 `/var/tmp/rt-step6-ubuntu.B1yQWX/`）

- 通过 `ssh xx-ubuntu` 在已有仓库 `~/Projects/RenormTerm` 快进到提交 `ecd6221e63539e81771ef90fe43a6582b0cf61ac`（`git status` 开始/结束干净），真实主机 Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` Python 3.14.4；使用测试自有临时 HOME/XDG/TMPDIR 和临时目录，未部署、未修改正式安装、用户配置或项目数据。
- 执行（`/usr/bin/python3 -B`，非登录 SSH 使用绝对解释器路径；输出保存在报告目录）：
  - 必需契约 → exit **0**，`OK: 44 required contract(s) passed at steps [1, 2, 3, 4, 5, 6]`，步骤 6 七条全部 PASS。
  - `tests/private-records.py -v` → exit **0**，`Ran 20 tests ... OK`：真实 Linux 文件系统权限 `chmod 0` 待确认、真实文件替换/符号链接/缺失/额外文件、记录 schema 只读拒绝、Provider/Feature 独立健康全部通过。
  - `tests/private-maintenance.py -v` → exit **0**，`Ran 6 tests ... OK`：真实保留安装入口写入记录、显式移除记录后残留、Shared Provider 下 Private 修复/卸载计划、待确认/残留拒绝不修复、Provider 切换后健康不变。
  - `tests/dependencies.py -q` → exit **0**，`Ran 52 tests ... OK`；`tests/configuration.py -q` → exit **0**，`Ran 42 tests ... OK (skipped=1)`（环境资产的既有 skip，不计通过）；`tests/project-unit.py -q` → exit **0**，`Ran 104 tests ... OK`。
  - 只读观察 → exit **0**，`SUMMARY conforms=53, mismatch=25, not-probed=2, partial=18`，`error=0`。
- 隔离核对：正式用户 10 个路径/子树元数据快照前后各 25,866 行；`diff` 仅 1 个验证探测缓存条目（`~/.local/state/renormterm/validation/probes/`，旧缓存条目被普通验证缓存替换/新增，无配置、安装、链接、项目或用户数据变化）；`formal-diff.txt` 保留供审核。未残留测试进程/临时 runtime，验收结束后未修改仓库或正式软件。

### 限制与下一步

- 步骤 6 未实现完整配置 v3（步骤 7）、全局执行计划/运行消费者（步骤 8）或新的 Install/Repair/Uninstall 统一操作体验（步骤 9/10）；已撤下的 Upgrade/Clean 尚未恢复，等待对应步骤。
- 旧回归中未迁移的用例与重型 GUI/全量平台矩阵未作为本步骤通过；完整双平台验收留到步骤 15。未部署、未合并分支、未进入步骤 7。

## 步骤 7：配置 v3 和显式 Provider（含专属目录所有权简化，macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `a4c1a47`）

- **严格配置 v3**：`bin/renorm_config.py` 的 `CONFIG_VERSION=3`。`Catalog.normalized` 不再补齐缺失项：顶层必须仅含 `version/features/languages/dependencies/python`；每个 Feature 和语言组件必须存在且为布尔；`dependencies` 仅含 `providers`，键必须恰好覆盖 `Catalog.tool_names()`，值仅 `private/shared` 且 `private` 必须由当前主机 release manifest 或 Mason Catalog 支持；Python 仅 `auto/path=null` 或 `explicit` 绝对路径。未知顶层/嵌套字段、未知依赖/语言/组件、缺少 Provider、非法值、不支持后端、损坏 JSON、符号链接、未知类型均只读报错；`save` 遇到损坏/旧版本文件拒绝覆盖；旧 v2 配置由启动/读取/`save` 只读拒绝且文件字节不变。
- **Preset 与隐式默认删除**：配置不再保存 `preset/overrides/custom/inherited/retain`；`preset_config` 只返回完整 v3 默认对象，`preset` 只是首次调用的范围参数（现有配置上传 preset 拒绝）。删除 `Dependencies.default_policy`、`normalized_config` override 合并、`dependency_auto_policy`/交互式旧模式规划和 CLI `--dependency-mode`。`Dependencies.configured_policy`/`scan` 只读显式 `dependencies.providers`，缺失即报错，无默认推导、无跨 Provider 回退。
- **唯一初始化器**：`initialize_providers(app, data, explicit=...)` 仅填缺失项并保留已有值；明确 `--dep` 优先，其余 Auto 通过真实 Shared 候选兼容性观察决定（兼容 Shared 优先，否则支持 Private 时 Private，否则显式 Shared 且保留不可用事实），只探测不安装/不写安装记录/执行状态。`from_options` 首次构建完整 v3；已有配置只应用独立 Feature/组件/Provider 编辑（不自动连带安装）；`load_or_default` 缺配置使用完整显式默认对象。
- **配置写入与安装解耦**：Manager 配置计划只展示完整 v3 配置保存，`apply_config_plan` 在维护锁内重验文件快照、要求无活动运行时、按摘要重审并只保存配置；不调用安装器、不改依赖记录/执行选择/命令。CLI/installer 对已有配置的纯 Feature/Provider/Python 修改走 `config_only` 保存路径，不安装/修复；`set_python` 仍只改 Python 并验证候选；Lua `features.lua` 使用 `activation.providers` 与 v3 配置比较。新增 `tests/configuration-v3.py`（12 用例）覆盖完整接受、严格拒绝只读、初始化器 Auto/显式/不支持 Private、preset 非持久、Feature/Provider/Python 独立、无活动锁门与 stale review、缺失 Provider 不推导；契约步骤 7 十三条（含可选 executable 探针）全部启用并通过。
- **用户补充：Private 专属安装目录所有权简化**：同步修订 `plan.md` §2.3/§3.1/§4.1/§7.2/§7.3/§7.5/§13/§16 与 `stages.md` 步骤 6/10/11/12：所有权只以包独占的专属安装目录为边界，不保存逐文件所有权/内容证明；`bin/renorm_private.py` schema/`DEPENDENCY_SCHEMA_VERSION` 升至 `5`，记录字段改为健康内容摘要 `content`，删除 `.renorm-managed.json` 标记、`OWNERSHIP_UNKNOWN` 分类及所有权证明语汇。健康摘要仅判断 `healthy/broken(missing,incomplete,corrupt,pin-mismatch,receipt-invalid,unsafe-path)/pending/residual`，不阻止覆盖/删除；无记录专属目录为残留而非已安装。`plan_package_repair`/app 修复入口允许 Install/Repair 覆盖无记录残留及不匹配目录，仅健康记录不 Repair、待确认不自动修复、不安全路径拒绝；单包 Uninstall 删除完整专属目录（含额外文件和残留）与记录/入口；路径/符号链接边界检查保留。删除 `renorm_maintenance._unowned_uninstall_mason`、整体卸载的 `manual_mason`/`private` 字段、阻断提示、预检/重复检查及相关健康依赖；`plan_uninstall`/`apply_uninstall` 不再加载依赖记录，整体卸载直接删除运行时和全部 Private/Mason 专属目录（含无记录 Mason 包），外部 Shared、用户项目/配置与目录外文件不动。`tests/private-records.py` 20 用例与 `tests/private-maintenance.py` 8 用例更新并新增目录覆盖、单包删除完整目录含额外内容、整体卸载无记录 Mason 不阻断用例；相关步骤 6/10/11 契约同步为目录边界语义。

### 暂时撤下/未迁移与旧回归说明

- 步骤 6 已撤下的应用 Upgrade、不同版本 deploy、Clean/Manager Clean 仍保持撤下，不提前恢复；恢复步骤仍为步骤 11/12。
- 现有 `tests/configuration.py`、`tests/dependencies.py`、`tests/maintenance.py`、`tests/manager.py`、`tests/validation.py`、`tests/distribution.py`、`tests/python-runtime.py` 等仍有直接构造旧 v2 配置（`overrides/preset/version 2`）、旧 schema/旧状态来源或步骤 6 已撤下入口的用例，未作为步骤 7 通过计入；本轮不扩大迁移旧用例范围，只更新新模型聚焦套件与契约。后续对应步骤恢复/替换入口时须一并更新并从真实入口验证。

### macOS 聚焦验证与制品（2026-12-25，实际执行）

- 隔离 uv CPython 3.12.16 + `-B`；报告 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step7-mac/`。
  - `tests/refactor_contracts.py --json ...` → exit **0**：`OK: 57 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7]`；步骤 7 十三条全部通过（完整 v3、缺失/未知/非法 Provider、不支持 Private、preset 不持久、默认 Feature 全开、完整初始化器、显式 false、Python 独立、旧 v2 拒绝、活动门禁、Provider 配置 only、Feature 配置 only）。
  - `tests/refactor_baseline.py --timeout 300` 聚焦 **9/9 passed**，共 **Ran 233**、无 skip/failure/error/timeout：configuration-v3 12、private-records 20、private-maintenance 8、activity 19、project-unit 104、startup-lock 7、settings 35、platform-contract 13、unicode-display 15。
  - `--observe` → exit **0**：`SUMMARY conforms=61, mismatch=17, not-probed=2, partial=18`，`error=0`。
  - `scripts/package_release.py build --local --output-dir <report>/dist` exit **0**，`verify <archive>` exit **0**，artifact_id `3e2778786967e0829b9385c9800a27afb0b37335b1ea056762c5cf494793cc55`；未部署。

### Ubuntu 定向验收结果（2026-12-25，实际执行，报告 `/var/tmp/rt-step7-ubuntu.X25QrK/`）

- 通过 `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到提交 `a4c1a472b6cf69c164f01a34b2f4d2279a7d9352`（开始/结束仓库干净），Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` Python 3.14.4；全部使用测试隔离临时 HOME/XDG/TMPDIR 或独立 `real-base` 临时目录，未部署、未修改正式安装/配置/项目数据，未读取或传输 SSH 私钥。
- **隔离基线聚焦 4/4 passed**（`tests/refactor_baseline.py` 独立环境）：configuration-v3 12、private-records 20（含真实 Linux 权限待确认、子目录/符号链接路径安全、目录覆盖/删除及 schema 4→5 只读拒绝）、private-maintenance 8（含目录覆盖、单包目录删除含额外内容、整体卸载无记录 Mason 不阻断）、project-unit 104；共 **Ran 144**，无失败/错误/超时。必需契约 **57/57 PASS**（exit 0）。
- **真实 Linux 共享发现/只读拒绝/CLI 检查（隔离 `real-base`，`/usr/bin/python3 -B`，`PATH=/usr/bin:/bin`）**：`real-step7.py` exit **0**：
  - 真实仓库 `Dependencies` 观察 `/usr/bin/git`：`initialize_providers` Auto 将 `git` 填为 `shared`、无 Shared 的 `typst` 填为 `private`，共 37 项显式 Provider；未创建 `private-installations.json`、runtime `dependencies.json` 或 `commands`，未安装软件。
  - 写入完整 v3 配置后执行 `bin/renorm manage deps --json`（`RENORM_PYTHON=/usr/bin/python3`、隔离 XDG）：exit **0**，输出 `configuration.version=3` 与 37 项 providers，配置文件字节未变化（仅隔离目录内自然产生验证探测缓存/日志）。
  - 将隔离配置改为旧 v2 后执行同一 CLI：exit **1**，stderr 含 incompatible 只读拒绝信息，配置字节保持不变。
- 未重跑完整 14 套件、重型 GUI/Neovim/PDF 或双平台完整验收（步骤 15）。

### 限制与下一步

- 步骤 7 未实现步骤 8 全局执行计划/运行消费者切换；Upgrade/Clean 仍撤下等待步骤 11/12；未部署、未合并分支、未进入步骤 8。


## 步骤 8：全局执行计划与运行消费者切换（macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `e34bb9b`）

- **唯一全局执行计划**：新增 `bin/renorm_plan.py`（列入 `scripts/release-files.txt`），`STATE/execution-plan.json` 使用 `DEPENDENCY_SCHEMA_VERSION=6`，严格校验字段/类型/绝对目标/命令入口路径/符号链接与权限。`generate` 从当前完整 v3 配置、Private 记录/健康和 Shared 观察一次性解析全部 Catalog 工具，记录 `tools`（Provider、来源/后端、绝对目标、安装身份、命令入口、别名、错误）、`commands`/`aliases`（目标与入口）、`features`/`components` 可用性、`configured_features`/`configured_components` 与 `reasons`；Mason 工具同时要求其声明运行时前置可用。`materialize` 在维护锁内原子发布计划与 `STATE/plan-commands` wrapper（固定绝对目标，目标缺失时 wrapper 退出 127）。
- **活动期加入与失效边界**：`ensure` 先读取独立活动证据：`inactive` 才生成/覆盖遗留运行产物；`active` 只加载并加入已有有效计划，不重新解析/生成；`active` 但计划缺失/损坏/不兼容或活动 `unknown` 时拒绝新启动且不覆盖计划；确认全部退出后下一次空闲启动重建。无工作区独立计划、代际、引用计数、待激活或退出监听。
- **运行时消费者切换**：`app.tool_command` 只读计划命令入口；`editor_env`/`terminal_env` 导出 `RENORM_PLAN` 并将计划命令目录置于 PATH；`config/nvim/lua/renorm/features.lua` 重写为只读计划（Feature/组件可用性、配置开关、LSP/格式化/Preview 可执行入口），不再读取 config.json 或 validation status；Preview/终端/后台入口通过 `tool_command` 使用固定计划目标。外部 Shared 目标被删除/替换时固定 wrapper 失败，不重新探测、不切换 Provider、不改写计划。
- **旧运行期状态删除**：删除 `Dependencies.saved`/runtime selection 读写、`write_selection`、`ensure_command`、安装器生成 `runtime/commands` wrapper/命令校验、`mason-selected.txt` 读写与配置级 validation status 写入；`require_current_schema` 对遗留 `runtime/dependencies.json` 只读拒绝；`renorm_validation.validate_startup` 委托计划 ensure，`binding_state` 只查询活动计划；`renorm_maintenance` 状态不再读取旧 validation status/activation binding，独立 Activate 操作撤下；`renorm_app` doctor 使用纯 `generate` 诊断不写计划/状态。安装器只修改安装事实，不生成 Binding/命令 activation/配置级验证状态。
- **统一 CLI/Manager 纯配置保存**：`renorm_manager.save_configuration` 复用 `apply_config_plan` 的维护锁、配置快照、摘要重审、无活动门禁与 Python 候选校验，只保存完整 v3 配置，不进入安装/应用激活流程；重复设置相同值在任何活动状态下为 no-op（不写文件）。CLI 已有安装的 `--feature/--language/--component/--dep` 走同一核心；`set_python` 同值 no-op；删除旧安装器 `config_only` 分支，不修补旧执行模型。
- **契约与测试**：`tests/refactor_contracts.py` 启用步骤 8，新增 `PLAN-SINGLE-GLOBAL-ACTIVE-JOIN`、`PLAN-REFUSE-BAD-ACTIVE`、`PLAN-CONSUMERS-FIXED-NO-REPROBE`、`CONFIG-PURE-SAVE-UNIFIED-NOOP` 四条可执行契约；新增 `tests/execution-plan.py`（6 用例）并加入 `tests/refactor_baseline.py` 与 `docs/development.md`；更新 `tests/private-maintenance.py` 断言安装不再产生旧 runtime selection/commands/plan/validation 状态，`tests/private-records.py`/`tests/refactor_contracts.py` 更新旧 runtime selection 只读拒绝与纯配置保存断言；`plan.md`/`stages.md`/`docs/architecture.md` 同步计划与纯配置保存语义。

### macOS 聚焦验证与制品（2026-12-25，实际执行）

- 隔离 uv CPython 3.12.16 + `-B`；报告 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step8-mac/`。
  - `tests/refactor_contracts.py --json ...` → exit **0**：`OK: 61 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8]`；步骤 8 四条全部 PASS。
  - `tests/refactor_baseline.py --timeout 300` 聚焦 **10/10 passed**，共 **Ran 239**、无 skip/failure/error/timeout：execution-plan 6、configuration-v3 12、private-records 20、private-maintenance 8、activity 19、project-unit 104、startup-lock 7、settings 35、platform-contract 13、unicode-display 15。
  - `--observe` → exit **0**：`SUMMARY conforms=65, mismatch=17, not-probed=2, partial=18`，`error=0`。
  - `scripts/package_release.py build --local --output-dir <report>/dist` exit **0**，`verify <archive>` exit **0**，artifact_id `89d6b92e9a76584aeaf10854a4a6dafd67f439381bcd8fc7850b777a71f60750`；未部署。

### Ubuntu 定向验收结果（2026-12-25，实际执行，报告 `/var/tmp/rt-step8-ubuntu.8hDj5q/`）

- 通过 `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到提交 `e34bb9b35c39d269c5a11c7279c9e2d658391a94`（开始/结束仓库干净），Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` Python 3.14.4；全部使用隔离临时 HOME/XDG/TMPDIR 或独立 `real-base` 临时目录，未部署、未修改正式安装/配置/项目数据，未读取或传输 SSH 私钥。
- **隔离基线聚焦 5/5 passed**：execution-plan 6、configuration-v3 12、private-records 20、private-maintenance 8、project-unit 104；共 **Ran 150**，无失败/错误/超时。必需契约 **61/61 PASS**（exit 0）。
- **真实 Linux 工作区/持久终端/Preview 验收（`real-step8.py`，隔离 `real-base`，真实 Zellij 0.46.1、tmux 3.6、只读复制既有 Private Neovim 0.13.0/TermPDF 到隔离 runtime 并建立隔离 Private 记录；未写正式路径）**：
  - 真实 `Manager.ensure_ui` 在维护锁内生成唯一 `execution-plan.json`（schema 6），`nvim`/`termpdf` 目标可用，`pdf_preview` 可用；真实 Zellij 会话 `renormterm-ef73661205e5` 启动，活动状态 `active`；隔离 runtime 无 `dependencies.json`、`commands`、`mason-selected.txt`，隔离 state 无配置级 validation status（仅允许可重算 probe 缓存目录）。
  - 真实 `Manager.new_terminal` 创建持久终端 `Terminal 1`（id `c8471ebd29cb43e1bd38cb1ae5cfaeba`），活动证据包含真实终端，计划文件字节保持不变。
  - 在真实工作区 Zellij 会话内创建真实 Preview pane（`renorm _view pdf fixture.pdf`），pane 出现且计划字节不变，旧 runtime selection/commands/validation status 仍不存在。
  - 清理真实 Zellij/tmux 后活动状态恢复 `inactive`，无残留测试进程/scope；结果保存在 `<report>/real-step8.json`/`real-step8.txt`。
- 未重跑完整 15 套件、重型 GUI/Neovim/PDF 或双平台完整验收（步骤 15）。

### 首次启动调用顺序修复（2026-12-26，提交 `bec1d2e`）

- **问题确认**：步骤 8 实现中 `Manager.open()` 使用 `dependency_preflight(..., prepare=False)` 先做纯配置预检，随后在无全局执行计划时调用 `project_for()`/`discover()` 查询 Zellij，`tool_command`/计划包装器因计划缺失无法执行；计划实际在更后面的 `ensure_ui()` 才生成。
- **最小顺序修复**：`Manager.open()` 在与维护独占锁相同的 `workspace_start` 临界区内先调用计划 ensure（`dependency_preflight(..., recover=False)`，默认 `prepare=True`），确认生成/加入全局执行计划后，才执行 `project_for()`/`discover()` 和后续依赖计划的 Core 查询；新项目首次 UI 在同一个锁内通过 `_prepare_ui(name, prepared=True)` 启动（不重复生成计划），随后 `frontend()` 的 `ensure_ui()` 在活动计划下加入同一计划。`Manager._prepare_ui` 与 `DarwinManager._prepare_ui` 新增 `prepared` 内部标志避免已确保计划后重复解析；未新增状态、默认计划或启动机制。`tests/execution-plan.py` 新增 `test_open_generates_plan_before_project_discovery_and_first_ui_start` 固化调用顺序；现有计划生成/拒绝/格式/统一配置测试继续通过。
- **针对性验证（macOS）**：`tests/execution-plan.py` 7/7 通过；`tests/refactor_contracts.py` 61/61（步骤 1–8）通过；`tests/startup-lock.py` 7/7 通过。
- **真实 CLI 隔离验收（Ubuntu，`xx-ubuntu` 仓库快进到 `bec1d2e`，报告 `/var/tmp/rt-step8-followup.QAf3Xs/`）**：在无 `execution-plan.json` 的隔离 HOME/XDG、只读复制既有 Private Neovim/TermPDF/TermPDF runtime 并建立隔离记录的环境中，直接启动真实 CLI `bin/renorm <new-project>`（真实 PTY、真实 Zellij 0.46.1、真实 Neovim 0.13.0）。轮询证据确认 `plan_existed_before_project_record=true`（执行计划在 `project_for()` 写入项目记录/Zellij 查询之前已存在），CLI 保持存活，真实工作区会话 `renormterm-1ad009a3ddfc` 启动且活动 `active`；计划 schema 6、nvim/termpdf 可用，隔离 runtime 无 `dependencies.json`/`commands`/`mason-selected.txt`，无配置级 validation status；清理后活动恢复 `inactive` 且无残留测试进程/scope（`<report>/cli-first-start.json`、`.txt`）。未重复步骤 8 的完整矩阵验收，未部署、未进入步骤 9。

### 限制与下一步

- 步骤 8 未实现步骤 9 共享制备设施/首次安装事务；Upgrade/Clean 仍撤下等待步骤 11/12；旧回归中仍直接构造旧 runtime selection/commands/validation 状态或已撤下入口的用例未计入通过，后续对应步骤更新。未部署、未合并分支、未进入步骤 9。


## 步骤 9：共享制备设施和首次安装（macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `d25b3e6`；真实 Ubuntu 制备修复 `36adabd`；测试补充 `57ad087`）

- **唯一首次安装规划**：新增 `bin/renorm_install.py`（列入 `scripts/release-files.txt`）。`plan_first_install` 只从显式 v3 设置、Catalog、Private 记录和 Shared 观察生成结构化计划，不写配置/记录/运行时/执行计划。`preset_tools` 只作为本次范围：Minimal/Recommended/Full 嵌套且始终并入全部适用 Core；Feature、语言组件在所有 Preset 下默认全开；全部适用依赖初始化显式 Provider，范围外只初始化不安装，缺失 Shared 范围内依赖整单阻止，Auto 选 Private 且不安装 Shared；已健康 Private 记录只读复用，异常有记录/待确认/不安全路径拒绝 Install 覆盖，无记录残留按目录边界允许安装替换。
- **完整计划与额外安装披露**：`build_plan` 从目标/完整需求派生 `selected` 与 `additional` 项；用户明确目标不属于额外安装，直接/间接运行时依赖（Mason runtime 闭包）与未选择的仅制备工具分别标记类型、来源/版本、原因与依赖链；健康 Private 或兼容 Shared 只列入复用验证，不计额外安装。`plan_presentation`/`format_plan` 是 CLI 消费的唯一展示数据，完整展示所选范围及显著 `Additional Installations` 标题/逐项信息；Preset 范围内软件属于所选范围而非额外项。`tests/first-install.py` 与契约用合成 Catalog 验证直接/间接/仅制备/健康复用及范围展示。Manager 安装操作 UI 仍属步骤 14，`EXTRA-SAME-SHARED-PLAN-DATA` 改归步骤 14（共享结构化数据本轮已提供）。
- **首次安装唯一执行路径与共享事务**：`renorm_app.install` 在无配置且无旧格式证据时直接进入 `renorm_install.install_first`，不再调用旧 `dependency_plan`/`setup_runtime` 首次安装分支；旧 Install/Repair/Uninstall 仅保留为已有安装的其他操作，等待步骤 10 统一迁移，首次安装不双路径/双写。事务在 `DATA/.renorm-install-<txid>/runtime` 暂存并校验 Private 发布/Mason 内容，通过规格后才 `renorm_private.capture` 记录；`STATE/install-transaction.json` 持久记录所有权/路径/摘要/备份/运行时身份，提交点后清理。提交目标包括 runtime（既有则保留 previous 身份）、完整配置、Private 记录、shell hooks、部署链接与最后写入的 manifest；失败恢复原状态，异常/歧义保留 journal/备份/暂存并阻止进一步修改。`renorm_maintenance.locked` 在维护锁内恢复可证明的 staging/prepared/installing/committed 事务；`workspace_start` 拒绝未决安装证据；doctor 报告保留证据。该设施供后续 Install/Repair/Uninstall/Upgrade 复用同一准备/替换/回滚/证据边界。
- **真实 Ubuntu 问题最小修复**：真实制品首次制备发现 `editor_check` 通过 PATH 调用宿主不兼容 Neovim 0.11.6（`vim.opt.whichwrap` append 失败），未使用刚暂存的 Private Neovim 0.13.0。`renorm_app.editor_check` 新增可选 `nvim` 目标并在同步递归复核中复用；`_prepare_runtime` 在存在已暂存 Private `nvim` 时显式传入该目标，Shared 情形仍用 PATH。`tests/first-install.py` 新增回归断言制备检查收到暂存目录内 Private Neovim 可执行文件。
- **契约与文档**：`tests/refactor_contracts.py` 启用步骤 9，新增 `FIRST-INSTALL-PRESET-PROVIDER-CORE`、`FIRST-INSTALL-SHARED-MISSING-REJECTS`、`FIRST-INSTALL-RECORD-COMMIT-ROLLBACK`、`FIRST-INSTALL-DURABLE-EVIDENCE`，并为 `EXTRA-DIRECT-TARGET-NOT-EXTRA`、`EXTRA-DIRECT-AND-INDIRECT-PREREQS`、`EXTRA-PREP-ONLY-TOOLS`、`EXTRA-HEALTHY-REUSE-NOT-ADDITIONAL`、`EXTRA-FIRST-INSTALL-PRESET-RANGE` 增加可执行探针（步骤 9 共 9 条）；`EXTRA-SAME-SHARED-PLAN-DATA` 归属步骤 14 与 `EXTRA-RECONFIRM-AFTER-CHANGE` 一致。`tests/refactor_baseline.py` 加入 `first-install`；`tests/platform-contract.py` 更新为共享计划的 dry-run 输出断言；`docs/architecture.md` 记录首次安装、计划披露和事务/恢复，`docs/development.md` 加入新套件。

### macOS 聚焦验证与制品（2026-12-26，实际执行）

- 隔离 uv CPython 3.12.16 + `-B`；报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step9-mac.5mwhpP/`。
  - `tests/refactor_contracts.py --json ...` → exit **0**，`OK: 70 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9]`；步骤 9 九条全部 PASS。
  - `tests/refactor_baseline.py --timeout 300 --json ... --log-dir ...` 聚焦 **11/11 passed**，共 **Ran 252**、无 skip/failure/error/timeout：first-install 12、execution-plan 7、configuration-v3 12、private-records 20、private-maintenance 8、activity 19、project-unit 104、startup-lock 7、settings 35、platform-contract 13、unicode-display 15。
  - `--observe` → exit **0**：`SUMMARY conforms=74, mismatch=13, not-probed=2, partial=17`，`error=0`。
  - `scripts/package_release.py build --local --output-dir <report>/dist-final` exit **0**，`verify <archive>` exit **0**，artifact_id `37bcfd72e443ada7e5a72271e717b91f8f2423f6409428631f02fef939f829fe`；未部署。
  - 真实 CLI 隔离 `--dry-run` 检查（独立临时 HOME/XDG/TMPDIR）：exit **0**，输出结构化 selected scope、额外安装/Blocked 区，所有依赖为 Shared 验证且无配置/runtime/记录/manifest/link 创建；只产生隔离 probe 缓存/Nvim 日志。macOS 当前网络不可达 GitHub 官方发行包/插件仓库，真实下载型首次安装留在 Ubuntu 实测，macOS 事务/回滚/证据由真实临时文件系统聚焦测试覆盖。

### Ubuntu 定向验收结果（2026-12-26，实际执行，报告 `/var/tmp/rt-step9-ubuntu.cusDF3/`）

- 通过 `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到 `57ad08799293be119eeae58e701d670b681a948e`（开始/结束仓库干净），Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4；全部实际 RenormTerm 操作使用隔离 HOME/XDG/TMPDIR 与 `real-*` 临时目录，未部署至正式路径。
- **契约与聚焦回归**：`tests/refactor_contracts.py` → exit **0**，**70/70 PASS**（步骤 1–9）；`--observe` → exit **0**，`SUMMARY conforms=74, mismatch=13, not-probed=2, partial=17`，`error=0`。`tests/refactor_baseline.py` 隔离聚焦 **11/11 passed**：first-install 12、execution-plan 7、configuration-v3 12、private-records 20、private-maintenance 8、activity 19（skip 1）、project-unit 104、startup-lock 7、settings 35、platform-contract 13（skip 2）、unicode-display 15；共 **Ran 252**，skip 3 为既知 Linux 环境/平台项，产品 failure/error 0。
- **本地构建制品**：在隔离 HOME/XDG/TMPDIR 下 `package_release.py build --local --output-dir <report>/dist2` exit **0**，`verify` exit **0**，artifact_id `99a3e1c510d29b2e89e8a37eda70a868fe53474b02c696538f4463bbf03d3ce8`，归档 `renormterm-local-99a3e1c510d29b2e89e8a37eda70a868fe53474b02c696538f4463bbf03d3ce8.tar.gz`（由 `36adabd` 产品代码构建；`57ad087` 仅新增测试）。制品含 `bin/renorm_install.py`，未部署至正式环境。
- **真实首次安装（隔离 `real-iso6`）**：通过仓库 `install.sh --archive <本地制品> --yes --preset minimal --archives <报告>/archives` 在全新隔离 HOME/XDG 安装，exit **0**，真实执行产物 RenormTerm 首次安装路径（managed staging → 新规划/事务 → runtime 制备 → 配置/记录/链接/清单提交）。宿主 GitHub 直连不稳定，因此用 `--archives` 提供官方发布归档（SHA-256 与 `deps/tools.json` 匹配：nvim `c5729f72...`、zellij `16332113...`）；Neovim lazy 插件与 treesitter 解析器由隔离测试专用本地 git daemon（从现有用户级只读 runtime 缓存副本构造）和本机回环 HTTPS 代理（将 github archive 路径转到可达 codeload）完成下载/编译，未修改正式安装或 runtime。实际结果（`<report>/real-install6-verify.json`）：
  - 配置 version 3、37 项显式 Provider，所有 Feature 与语言组件默认 On；`nvim=private`、`zellij=private`，其余 Shared 验证复用；全部 Selected scope 完整显示，Additional Installations 为空（均在 Selected scope）。
  - `private-installations.json` 记录 nvim（Official Release，版本 `NVIM v0.13.0`，pin 与当前规格匹配，健康 `healthy`）与 zellij（`zellij 0.46.1`，pin 匹配，健康）；仅记录成功提交，无旧 runtime selection (`runtime/dependencies.json`)、无 `runtime/commands`、无 `mason-selected.txt`、无配置级 validation status（仅可重算 probe 缓存）。
  - runtime 含真实 `lazy` 15 个插件目录、`site/parser` 11 个编译解析器（bash/c/cpp/diff/json/lua/markdown/markdown_inline/python/toml/typst）及真实 Private 工具；无残留 `install-transaction.json` 或 `.renorm-install-*` 暂存。
  - `deployment.json` `application_owner=renormterm`、artifact_id 与制品一致，隔离配置目录链接到 managed artifact，`~/.local/bin/renorm` 为指向 `versions/<id>/bin/renorm` 的符号链接；`.bashrc/.profile` 在隔离 HOME 安装 RenormTerm hook。隔离 installed entry `--version` 输出本地 artifact id（exit 0）。
  - 安装输出末尾 Nvim 同步检查打印执行计划尚未生成的提示（首次安装尚未启动工作区，符合计划仅活动期生成）；未创建 execution-plan 文件。
- **真实制品事务失败回滚（隔离 `real-fail`）**：复制同一已构建/已验证 artifact 到隔离 managed 版本路径，用安装制品内代码在独立隔离 HOME/XDG 执行真实首次安装准备，仅在记录文件 replace 处注入 `InstallError: injected record-write failure on Ubuntu artifact`（发生在 runtime 已移动与配置已写入之后）；安装被拒绝并完整回滚（`<report>/real-fail-summary.json`）：injected_failures=1，config/records/runtime/manifest/entry 均不存在，links=[]，journal 不存在，staging leftovers=[]；隔离 appstore 只保留验证过的制品版本目录，无活动部署状态。
- **隔离/正式环境核对**：正式 RenormTerm 路径（`~/.config/renormterm`、`~/.local/state/renormterm`、`~/.local/share/renormterm*`、`~/.local/bin/renorm`、shell 文件）元数据快照与开始一致；唯一差异为 `~/.local/state/nvim/shada/main.shada`（size 29639→29641、mtime 更新），来自验收中直接执行下载的 nvim `--version` 探测时漏隔离 HOME 的非产品测试命令，属于用户 native Neovim 状态而非 RenormTerm 正式安装/项目数据；未进一步删除或伪造恢复用户数据，已在 `formal-before.txt`/`formal-after.txt`/`formal-diff.txt` 如实保留。测试专用 git daemon/MITM proxy 均已终止，无残留测试进程/scope；保留报告目录可审核后删除。

### 临时撤下/限制与下一步

- 步骤 9 只完成共享首次安装核心与首次安装迁移；已有配置上的旧 Install/Repair/Uninstall 操作仍走旧 installer 路径（步骤 10 统一切换为共享设施并验证独立前置条件/警告/Review 重验），Upgrade/Clean 仍撤下等待步骤 11/12；未增量复跑旧 GUI/升级/Clean 矩阵，不将旧夹具构造旧状态计为通过。
- Manager 独立安装操作页面与 UI 逐项披露仍属步骤 14；共享结构化计划数据与 CLI 呈现已完成，`EXTRA-SAME-SHARED-PLAN-DATA` 归步骤 14 与重审契约一起启用。
- 未部署、未合并分支、未进入步骤 10。


## 步骤 10：Install、Repair、Uninstall 迁移（macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `8334b30`；步骤 9 父目录权限修正 `6308d26` 已先行记录）

- **共享包操作规划/事务**：在 `bin/renorm_install.py` 复用步骤 9 `build_plan`、`plan_review_lines`/`format_plan` 和 `install-transaction.json`；新增 `plan_package_operation`（Install/Repair）、`plan_package_uninstall`、`plan_fingerprint`、`apply_package_plan`。`build_plan` 增加显式 Package 目标模式：Install/Repair 强制按 Private 维护目标，完全不受配置 Provider 为 Shared/Private 影响；其他依赖仍按显式配置、Shared 验证、健康 Private 复用及额外安装披露。计划包含健康状态/后端/目标/记录摘要、配置/记录摘要、活动 blocker；Manager/CLI 与 `apply_package_plan` 在提交前重算并比较同一 fingerprint，任何配置、记录、目录、活动或计划变化均以 `PlanChanged` 拒绝旧确认。
- **Install 前置与覆盖语义**：仅无 Private 记录的目标可 Install（含目录存在但无记录的 directory-owned residual）；允许覆盖/替换该包整个专属目录，新增记录仅在解包内容通过 checksum/compatibility/边界验证后才捕获提交。已有 HEALTHY/BROKEN/PENDING 记录均阻止 Install，不改写健康记录或已记录异常目标，不附带修复其他包；不改变配置、Provider、Feature、Python 或其他安装。
- **Repair 前置与回滚语义**：仅状态为 BROKEN 的记录可 Repair；无记录提示使用 Install，HEALTHY 无 Repair，PENDING 要求稍后重查绝不自动修复，unsafe-path 拒绝。修复保留记录安装意愿并用当前规格的新内容/摘要替换记录；只有暂存副本完成校验后才替换 runtime。解包/校验失败清理暂存并保留原 runtime、原破损目录/额外文件、记录字节和配置；apply 阶段失败由同一持久事务恢复旧 runtime 与记录。Mason 修复先删除暂存中的旧包目录、相关 bin symlink 与 staging，再用暂存 Private Neovim（如有）执行 `editor_check(mason_names=[...])`，校验可执行文件与收据后提交。
- **Uninstall 独占目录语义**：仅目标 Private 安装（记录或 residual）可 Uninstall；删除完整专属目录（`shutil.rmtree` 不跟随内部 symlink，目录内额外/被替换内容一并删除）、记录和包入口，Mason 同时删除指向该包的 bin 链接与 staging。绝不按依赖/被依赖级联删除其他包，不修改配置、Provider、Feature、Python、外部 Shared、用户项目或目录外文件。根目录/父级路径 symlink、非目录或不安全专用路径拒绝操作并保留证据。RenormTerm 整体卸载继续删除全部 Private 目录及无记录 Mason 包，不读取记录/健康/Mason 所有权；新增回归确认无记录目录/包删除且保留配置。
- **警告派生与 CLI/Manager 一致展示**：`plan_package_uninstall` 用实际 `Dependencies.resolve` 在排除目标专属目录前后计算所有工具/Mason runtime 可用性并调用 `renorm_validation.feature_status`，派生功能/组件影响和 Core 警告：配置 Provider 仍可用仅记录说明且无启动失败警告；删除使当前选定 Core Provider 不可用产生红色/error 警告（明确新工作区可能无法启动、不会自动切换另一 Provider，确认后仍可执行）；删除前已经不可用则 factual 说明先前已不可用且本次删除不改变，不归因本次操作。CLI `manage install --package`（仅已有配置）、`manage repair NAME...`、`manage uninstall --package NAME` 均打印完整计划（含 Additional Installations/Blocked/Warnings/Cannot apply），`--dry-run` 不写状态，`--yes` 供脚本确认，交互确认覆盖整单/警告；Manager `build_operation_plan`/`apply_operation` 使用相同 `install`/`repair`/`package-uninstall` 计划与 `plan_fingerprint`，UI 操作复核用共享 `plan_review_lines`，移除 Redeploy/Activate 动作并允许 Private Core Uninstall；诊断读取新 `renorm_install.transaction_evidence`。
- **旧逻辑删除与架构收敛**：删除 `bin/renorm_app.py` 的旧 `dependency_plan`、`_dependency_plan`、`config_dependency_scope`、`prune_identities`、`review_pins`、`dependency_backend`、`runtime_repairs`、`binding_changes`、`setup_runtime` 及旧 `install` 实现/旧清理分支，`install` 现仅进入步骤 9 首次安装，已有包操作走新核心；删除 `bin/renorm_maintenance.py` 的旧 `plan_package_uninstall`/`apply_package_uninstall`、旧 `_capture_install`/`_install_signature`/包 repair/redeploy 实现、旧 package journal/token/removal 事务与旧 Mason clean 逻辑（Clean/Upgrade 仍撤下）；`renorm_managed.deploy_locked` 删除已不可达的升级/运行时重排旧分支；`renorm_manager.py` 删除旧 installer capture/options 辅助；`renorm_manager_ui.py` 删除旧计划文本解析和旧 Activate/Redeploy 路径；`renorm_managed.workspace_start`/诊断改用统一安装事务证据。旧 `renorm_app` 少约 950 行，`renorm_maintenance` 少约 1600 行；未引入第二套包事务、兼容层或文件级所有权。
- **契约与测试**：`tests/private-maintenance.py` 重写为 11 个聚焦用例（Install 仅无记录/覆盖残留、Repair 仅 BROKEN/失败保留/apply 回滚、PENDING 不自动改、Uninstall 完整目录不级联/不安全路径/外部 Shared 拒绝、活动阻止、陈旧审阅拒绝、Mason 安装/修复/卸载目录边界、整体卸载无记录 Mason 包、三类 Core 警告与共享计划展示）；`tests/project-unit.py` 更新已有安装 `--package` 在无配置时拒绝的新前置；`tests/refactor_contracts.py` 启用步骤 10，加入 12 条可执行检查（Install/Repair/Uninstall 前置、目录边界与不安全路径、配置不变、活动阻止、三类警告、Review 重验）；`docs/architecture.md`、`docs/installation.md`、`docs/user-guide.md` 更新新操作/警告/事务语义。

### macOS 聚焦验证与制品（2026-12-26，实际执行）

- 隔离 uv CPython 3.12.16 + `-B`；报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step10-mac.TvvFrk/`。
  - `tests/refactor_contracts.py --json ...` → exit **0**，`OK: 82 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]`；步骤 10 十二条全部 PASS。
  - `tests/refactor_baseline.py --timeout 300` 聚焦 **11/11 passed**，共 **Ran 256**、无 skip/failure/error/timeout：first-install 13、execution-plan 7、configuration-v3 12、private-records 20、private-maintenance 11、activity 19、project-unit 104、startup-lock 7、settings 35、platform-contract 13、unicode-display 15。
  - `--observe` → exit **0**：`SUMMARY conforms=85, mismatch=8, not-probed=1, partial=13`，`error=0`。
  - `scripts/package_release.py build --local --output-dir <report>/dist-final` exit **0**，`verify` exit **0**，artifact_id `a470622fd75dc258ed69f0e9343ecc8e46276f57cecdc29317663a102b2913f4`；未部署。
  - 真实 CLI 隔离 dry-run（独立 HOME/XDG）：已有配置 `manage install --package typst --dry-run --yes` exit 0 展示完整 Installation plan；`manage repair typst --dry-run` exit 1 明确无记录用 Install；`manage uninstall --package git --dry-run` exit 1 明确 Shared 外部软件无可删除 Private 后端；未产生部署或记录写入。

### Ubuntu 定向验收结果（2026-12-26，实际执行，报告 `/var/tmp/rt-step10-ubuntu.wV5oeg/`）

- 通过 `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到 `8334b30924e1c69f18eb0fdbbd428a677f93857c`（开始/结束仓库干净），Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4；所有真实操作使用隔离 HOME/XDG/TMPDIR 与 `real-iso` 临时目录，未部署至正式路径。
- **契约与聚焦回归**：`tests/refactor_contracts.py` → exit **0**，**82/82 PASS**；`--observe` → exit **0**，`SUMMARY conforms=85, mismatch=8, not-probed=1, partial=13`，`error=0`。隔离 `tests/refactor_baseline.py` 聚焦 **11/11 passed**：first-install 13、execution-plan 7、configuration-v3 12、private-records 20、private-maintenance 10（最终新增总卸载回归后 11 用例在最终同步提交复跑 OK）、activity 19（skip 1）、project-unit 104、startup-lock 7、settings 35、platform-contract 13（skip 2）、unicode-display 15；首轮 **Ran 255**、skip 3 为既知 Linux 环境/平台项，产品 failure/error 0；最终新测试加入后 `tests/private-maintenance.py` 复跑 11/11 OK。
- **本地构建制品**：隔离 HOME/XDG/TMPDIR 下 `package_release.py build --local --output-dir <report>/dist` exit **0**，`verify` exit **0**，artifact_id `37f7096ee71a3f0057407c3df13d9a9b66c3a514255752089f09cdf6308c6e3f`（由 `8334b30` 构建），包含新步骤 10 代码/文档清单。
- **真实首次安装（隔离 `real-iso`）**：使用与步骤 9 相同的隔离测试环境（官方发布归档通过 `--archives` 提供、Neovim 插件由测试本地只读镜像 git daemon、treesitter archive 由回环 HTTPS 代理到可达 codeload；GitHub 直连不稳定为环境原因），新制品 `install.sh --archive ... --yes --preset minimal --archives ...` exit **0**；得到真实 Private `nvim`/`zellij` 健康记录、v3 配置、managed manifest/links、15 lazy 插件、11 编译解析器，无旧 runtime selection/commands/journal/staging。
- **真实 Repair 失败回滚与成功替换（安装制品 CLI）**：
  - 破坏 `runtime/tools/zellij/` 内容并加入 `extra-damage.txt`，以损坏/截断的 zellij 归档运行 `manage repair zellij --yes --archives <corrupt>` → exit **1**，`Checksum mismatch: zellij`；损坏的 `zellij`、`extra-damage.txt`、`private-installations.json`、`config.json` SHA-256 全部不变，无残留 journal/staging（`<report>/repair-fail.txt`、`repair-before.sha256`）。
  - 再以官方校验归档运行 `manage repair zellij --yes --archives <archives>` → exit **0**，输出完整计划 + Completed；`zellij` 可执行恢复、`extra-damage.txt` 被完整目录替换删除，配置/部署清单 SHA-256 不变。
- **真实 Install 覆盖残录（安装制品 CLI）**：删除 zellij 后创建包含 `residual.txt` 与损坏 `zellij` 的专属目录，`manage install --package zellij --yes --archives <archives>` → exit **0**，完整替换为健康记录（版本 `zellij 0.46.1`、pin 匹配），`residual.txt` 消失，配置/部署清单字节不变，nvim 保持健康。
- **真实 Uninstall 不级联（安装制品 CLI）**：在 zellij 专属目录中加入 `extra-uninstall.txt`，`manage uninstall --package zellij --yes` → exit **0**；删除整目录及 zellij 记录，`nvim` 目录/记录完全不变且健康，runtime 的 `lazy`（插件）与配置/部署清单 SHA-256 不变；因额外文件使删除前该 Provider 实际已不可用，计划事实性报告 `core-already-unavailable`（already unavailable before this removal，不归因本次删除）。整体卸载无记录 Mason/目录用例在聚焦套件通过。
- **并发审阅提交重新验证（安装制品代码、真实隔离状态）**：恢复健康后通过 `renorm_manager.build_operation_plan` 生成一份已审阅的 zellij Uninstall 计划（digest `e5b6eff9...`），两个独立进程同时对同一 reviewed request 调用 `renorm_manager.apply_request`：结果 exit **12** 与 **0** 各一；失败进程输出 `PlanChanged: The operation plan changed. Review it again before applying.`，成功进程执行健康 Core Uninstall 并输出红色警告“removes this Private installation ... configured private Provider unavailable ... will not automatically switch ... Confirm explicitly”。最终仅 nvim 保留健康记录，nvim 记录未变，zellij 目录/记录消失，配置/部署清单 SHA-256 不变，无 pending 事务（`<report>/concurrent-before.sha256`、`submit1.txt`、`submit2.txt`、`after-concurrent.json`）。
- **最终状态复验**：再以归档运行 `manage install --package zellij --yes` exit **0**；最后 nvim（`NVIM v0.13.0`）/zellij（`zellij 0.46.1`）两 Private 记录健康、版本/pin 匹配，runtime `lazy` 与 11 编译解析器保留，config version 3，无旧 runtime selection、journal 或 staging（`<report>/real-final-summary.json`）。
- **正式环境核对**：验收前后正式用户 RenormTerm 配置/state/data/app/runtime、入口链接、shell 文件及 native nvim 状态元数据快照 diff 为空（`formal-unchanged=true`，`<report>/formal-before.txt`/`formal-after.txt`/`formal-diff.txt`）；测试专用 git daemon/回环代理已终止，无残留测试进程；临时报告可审核后删除。

### 临时撤下/限制与下一步

- 步骤 10 只迁移已有 Private 安装的 Install/Repair/Uninstall 与整体卸载现有核心；Upgrade/Clean 仍撤下等待步骤 11/12。未重新验证旧 Upgrade/Clean 或完整 GUI/PDF 平台矩阵，不把旧夹具构造旧状态的用例计入通过。
- Manager 步骤 14 的完整安装操作页面与最终 UI 重审交互仍待后续；当前已存在 Manager 操作入口已切换到共享 package 计划并保留危险确认/旧计划重验。
- 未部署、未合并分支、未进入步骤 11。


## 步骤 11：Upgrade、Catalog 变化和格式边界（macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `d3f11fa`；Ubuntu 测试模式修正 `e1aa808`）

- **独立升级计划与共享事务**：`bin/renorm_managed.py` 新增 `plan_upgrade`（公开包装禁用 probe 缓存写入）及恢复 `upgrade_artifact`/`upgrade_locked`；`bin/renorm_install.py` 新增 `_prepare_upgrade_transaction`/`apply_upgrade_plan`，复用 `_run_transaction`、`_prepare_file_entries`、`_prepare_links`、`_verify_release_stage`/`_verify_mason_stage` 与 `records_with_changes`。目标定义为完整型配置：保留 Features/语言组件/Python 与保留 Provider，删除 Catalog 移除项的 Provider，使用 `initialize_providers` 只初始化新增项（兼容 Shared 优先，否则支持 Private，否则显式 Shared 不可用，不安装 Shared）。计划包含 `current`/`target`、`config`、`items`、`installations`、`additional`、`reuse`、`removed`/`removed_private`、`removed_dependencies`、`core`、`blockers`、`errors`、配置/记录摘要与 runtime/lazy/Mason 标志；`plan_presentation`/`plan_review_lines` 对升级展示 Maintained installations、Additional Installations、Removed Catalog dependencies、New Optional dependencies (not installed) 与 Blocked；复用同一 `plan_fingerprint`，确认后在提交前重算计划并对比摘要/错误。
- **全部 Private 记录维护与 Core 保证**：计划遍历所有记录（不被 Provider/Feature/使用情况筛选），在目标 root 下用目标 pins 执行 `renorm_private.health` 与 `Dependencies.resolve(..., policy="private", probe=True, recheck=True)`；Healthy 且兼容/同 pin 列为复用（不重装、不算额外安装）；Broken/pin 不匹配/不兼容按 record backend 直接列为 refresh（Mason 通过既有 Neovim 选择与 `editor_check` 制备，release 先解包校验再 Mason），均列入额外安装；Pending/不安全路径作为 blocker 不修改。目标适用 Core 中 configured Shared 必须经真实兼容检查，否则在任何写入前拒绝；configured Private 无记录或记录缺失则列入新增 Core 安装（额外安装），已健康 Private Core 只读复用；新增 Optional 仅显示为 leave uninstalled，绝不自动安装。
- **Catalog 删除与目录边界**：目标 Catalog 删除的依赖（含仅存在于旧记录的项）列出；有 Private 专属目录/记录时通过 `_dedicated_path` 校验路径边界，计划与事务内删除完整专属目录（含额外/替换内容）、记录和旧 Provider；Mason 删除同时清理 bin 链接/staging；目录不存在但记录存在也清除记录；不安全 symlink/越界/记录位置不符作为 blocker 拒绝全部升级；无 Private 安装的移除共享项只删配置引用，外部 Shared 和专属目录外文件完全不变，不保留 retired/orphan 状态。
- **事务、不替换 runtime 与恢复**：`install-transaction.json` 支持 `runtime.new=None`：当计划没有安装/删除、无需 lazy/Mason 准备且 Darwin helper 无需重编译时，Upgrade 保留原 runtime 目录身份，仅提交配置/记录/链接/清单。需要准备时复制 runtime 到事务暂存，先处理 release 再处理 Mason/lazy 同步，验证所有适用 Core 的分阶段目标，再在目标 root 下通过目标 pins 捕获记录；随后在维护锁内提交 runtime、配置、Private 记录、部署链接与最后写入的 deployment manifest。任何注入失败回滚或中断 `installing` 日志恢复都会还原 runtime、配置、记录、链接和清单并清理事务目录；歧义证据保留；成功提交后按既有 lifecycle 回收已替换且验证过的旧应用版本。CLI `renorm manage upgrade` 解析与 `_apply-upgrade` 委托恢复，`deploy` 不同活动制品明确提示使用 upgrade；`upgrade_root` 适配新事务的未完成切换委托。
- **格式预检与旧逻辑删除**：`check_artifact_compatibility` 在 Project Index/Configuration/Dependency metadata schema 之外新增 Private installation records `SCHEMA_VERSION` 声明核对；`install.sh` checkout 兼容性预检同步加入 `bin/renorm_private.py:SCHEMA_VERSION`。格式检查、制品树验证与策略选项拒绝发生在维护锁、活动检查、计划、制品暂存及任何用户数据写入之前。删除 `renorm_managed.py` 中旧 `application-activation.json` 事务恢复/激活、旧 Upgrade 专用 `runtime_compatible`/`core_runtime_error`/`staged_receipts`/`mason_before_upgrade`/`obsolete_dependency_state`/`private_release_owned`/`cleanup_dependency_records`/`dependency_names` 等逻辑，`renorm_maintenance.locked` 只使用共享安装事务恢复；相关 Clean/旧激活入口不再存在。文档 `docs/architecture.md`、`docs/installation.md`、`docs/user-guide.md`、`docs/development.md` 更新 Upgrade 语义、事务/目录边界、格式声明、旧模式文案与测试入口；完成阶段未恢复 Clean、未新增 Manager 安装操作页面。

### macOS 定向验收（2026-12-26，实际执行，报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step11-mac.73085/`）

- 隔离 uv CPython 3.12.16 + `-B`；`tests/upgrade.py` 14/14 通过；`tests/refactor_baseline.py --timeout 300 --suite upgrade --suite first-install --suite execution-plan --suite configuration-v3 --suite private-records --suite private-maintenance --suite activity --suite project-unit --suite startup-lock --suite settings --suite platform-contract --suite unicode-display` 聚焦 **12/12 passed，Ran 273，无 skip/failure/error/timeout**（upgrade 14、first-install 14、execution-plan 7、configuration-v3 12、private-records 20、private-maintenance 13、activity 19、project-unit 104、startup-lock 7、settings 35、platform-contract 13、unicode-display 15）。`tests/private-maintenance.py` 13/13 与 `tests/first-install.py` 14/14（含新增 Mason 修正回归）单独复跑通过。
- `python -B tests/refactor_contracts.py --json <report>/contracts.json` → exit **0**，`OK: 93 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]`（步骤 11 十一条契约均启用并有可执行探针，含新增升级阻断活动写入、增删 Core/Optional、Catalog 删除保留共享/目录边界、格式预检零写入与事务回滚/中断恢复）。`--observe --json <report>/observe.json` → exit **0**，`SUMMARY conforms=93, mismatch=6, not-probed=1, partial=7`、`error=0`。
- `bin/renorm manage upgrade --help` 隔离调用（`RENORM_PYTHON=<uv 3.12>`，临时 HOME/XDG）exit **0**，输出恢复的 `--dry-run`/`--yes`/`--archive`/`--version`/`--archives`/`--interactive` 选项。`python -B scripts/package_release.py build --local --output-dir <report>/dist-final` exit **0**，`verify` exit **0**，最终干净 HEAD 本地制品 `artifact_id=570311139c4acb773cef02d9ab9e4338a4a5db3da425426779afb9b01cf22ac1`（与随后 Ubuntu 构建的 A 制品 ID 一致）；未部署。`git diff --check` 通过。

### Ubuntu 定向验收结果（2026-12-26，实际执行，报告 `/var/tmp/rt-step11-ubuntu.mb19wx/`）

- 通过 `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到 `e1aa808`（开始/结束仓库干净；验收用 `--local` 从最终干净源码构建 A/B/C 制品后已恢复 `deps/catalog.json`、`bin/renorm_private.py`，未改正式安装）；Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4；全部测试和真实操作使用独立临时 HOME/XDG/TMPDIR/run/tmp，未使用或写入正式用户路径。
- **契约与聚焦回归**：`tests/refactor_contracts.py` → exit **0**，**93/93 PASS**（步骤 1–11；首轮发现测试 fixture 的 deployment manifest 默认 mode 受 Ubuntu umask 影响为 group-writable，产品拒绝 `Unsafe deployment manifest`，以 `e1aa808` 明确将测试 fixture 设为 0600 后复跑全部通过）；`--observe` → exit **0**，`SUMMARY conforms=93, mismatch=6, not-probed=1, partial=7`、`error=0`。`tests/refactor_baseline.py --timeout 300` 聚焦 **12/12 passed**（同 macOS 套件；upgrade 14、first-install 14、execution-plan 7、configuration-v3 12、private-records 20、private-maintenance 13、activity 19（skip 1 为既知平台环境项）、project-unit 104、startup-lock 7、settings 35、platform-contract 13（skip 2 Darwin 专用项）、unicode-display 15），合计 **Ran 273**、skip 3（同步骤 10 既知 Linux 环境/平台项），产品 failure/error 0。
- **真实构建制品**：在隔离构建 HOME/XDG 中 `package_release.py build --local` + `verify` 生成并校验三份真实本地制品（`<report>/archive-A.txt`/`archive-B.txt`/`archive-C.txt`）：A=`570311139c4acb773cef02d9ab9e4338a4a5db3da425426779afb9b01cf22ac1`（最终 HEAD，与 macOS 本地制品同 ID；只解包到独立 staging，不部署）；B=`0545e0ce5cedd8e732455a6cf0a4706d1461237604a9cb96c8b36d326ff819d5`（临时 Catalog 从 Core 移除 `zellij` 后从同一 HEAD dirty 构建，用于真实 Catalog 删除）；C=`f743185dc84d3819862742175d2cf89897ec25b2694d6ee73850633895047711`（临时将 `renorm_private.SCHEMA_VERSION` 改为 99 的格式不兼容制品）。源码文件已恢复并 `git status --short` 为空。
- **真实活动安装基线（隔离复制）**：从未修改的步骤 10 隔离已安装环境 `real-iso` 复制出 `<report>/real-iso`，仅将复制环境中记录的旧报告绝对路径重写到新报告（manifest、Private record locations）并更正符号链接到新路径；健康检查 `nvim`/`zellij` 均为 `healthy`。用真实 A 制品解包内容经 `renorm_managed.stage` 装入复制环境的 managed store 并按真实部署清单形态切换活动 root/links（`<report>/extract-A`、构建报告），安装入口 `--version` 输出最终 HEAD `e1aa808` 的 A 制品 ID；此步骤仅建立隔离活动安装 fixture，未改动原 `real-iso`、正式安装或用户数据。
- **格式兼容零写入验收（真实 CLI/制品 C）**：以复制环境活动入口执行 `renorm manage upgrade --archive <C> --yes` → exit **1**，输出 `Cannot switch to an application that does not support the current private installation records format: the target artifact declares Private installation records SCHEMA_VERSION = 99, but the current private installation records format is 5; cross-format application switching is unsupported`（`<report>/format-reject.out`）。前后对 `home`/`config`/`state`/`data` 全树内容与元数据快照比较 `changed_entries=0`、`format_preflight_no_writes=true`，无 `install-transaction.json`、无 `.renorm-install-*`、无 validation cache、无 C 版本目录（`<report>/format-before.json`、`format-after.json`）。
- **真实异常断开与恢复升级（A → B）**：在真实活动 A 安装代码中注入故障（仅替换测试进程的 `_atomic_write`：写 deployment manifest 时 `SIGKILL` 当前进程），用真实 B 解包源执行同一 `upgrade_artifact` 事务：进程 exit **137**；中断后 `install-transaction.json` 存在且 `state=installing`，staged root 保留，manifest 仍为 A，但入口链接已指向 B、配置已移除 zellij Provider、记录只剩 nvim、runtime 中 zellij 目录已移除——证明处于真实事务中途。随后通过活动安装入口执行 `renorm manage upgrade --archive <B> --dry-run` → exit **1**（`An interrupted installation transaction needs recovery before a new plan`，未写入）；执行 `renorm manage upgrade --archive <B> --yes` → exit **0**，先在同一维护锁内恢复回滚中继，再重跑并完成升级（`<report>/inject-kill.out`、`recover-dryrun.out`、`recover-upgrade.out`）。最终验证：manifest root/artifact_id/links 全部指向 B 且入口链接 B；config 保留 Features/语言/Python，仅移除被删 Catalog 项对应 Provider；Private records 仅剩 `nvim`，其记录与升级前 `nvim-record-before.json` 逐字段一致，`zellij` 记录与专属目录均消失；runtime `nvim` 目录仍在，`lazy` 15 个插件与 `site/parser` 11 个编译解析器（bash/c/cpp/diff/json/lua/markdown/markdown_inline/python/toml/typst）完整保留；shell hook 记录保留；无 journal/staging，managed store 仅保留活动 B 版本（`<report>/real-iso`）。原 `real-iso`、正式 RenormTerm 路径和用户配置未修改。
- **正式环境核对**：以步骤 10 `formal-after.txt` 为基线逐项比较正式用户相关路径（`.config/renormterm`、`.local/state/renormterm`、`.local/share/renormterm*`、`.local/state/nvim`、`.local/bin/renorm`、`.bashrc`/`.profile`/`.zshrc`），共核对 **25762** 项，全部类型/权限/属主/大小/mtime/链接目标一致（仅入口 symlink 按跟随目标比对，与步骤 10 口径一致），**0 changed**；测试专用 git daemon/回环代理/后台进程未启动，无残留测试进程；报告目录保留供审核，可安全删除。

### 临时撤下/限制与下一步

- 步骤 11 恢复并重构的是 managed Application Upgrade、Catalog 增删/Private 记录维护与格式边界；Clean 仍撤下，留待步骤 12；Manager 的安装操作（含 Upgrade）审核/结果页面仍属步骤 14，未在本步骤增加 UI 入口。未重新运行旧 `distribution`/`maintenance`/`manager` 的已废止旧升级夹具与完整 GUI/PDF 平台矩阵，不将它们计入通过。
- 旧 `activate`/`application-activation.json` 兼容逻辑已删除；本次没有迁移工具或历史格式兼容分支。步骤 12 之前不自动清理已验证但未激活的旧制品/残留（成功升级后的旧应用制品由既有 reconcile 处理）。
- 未部署、未合并分支、未进入步骤 12；后续进度/回填提交以 `git log -1` 为准。


## 步骤 12：Clean（macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `b3b45ed`；此前 Mason refresh 修正 `6cb42f7`）

- **清理规则与单一计划**：`bin/renorm_maintenance.py` 的 `plan_clean` 继续作为 CLI 与 Manager 唯一计划来源；`clean()` 非 dry-run 取得既有维护独占锁（`locked()` 先恢复可证明的安装事务并核对部署），`apply_clean` 在锁内先检查独立活动证据（活动或未知证据在任何文件修改前拒绝），再恢复 Clean journal 并按最新状态重验审阅选择。保留 disposable 资源规则：`DATA/.candidate-*` 不完整 runtime 暂存、结束 preview PID 缓存（`CACHE/preview` 与 `CACHE/workspaces/renormterm-*/preview`）、未在当前 lazy-lock 中的旧插件目录、可重建缓存 `CACHE/{nvim,npm,zellij-home,zellij-runtime}`、`STATE/nvim/*.1` 轮转日志，以及 `renorm_managed.application_cleanup_report` 判定可删除的旧已验证应用制品；不可验证应用制品和活动版本作为 blocked/不选中保留。
- **Private 残留与记录/健康边界**：新增 `_residual_items`/`_residual_paths` 以 `renorm_private.load` 与 `renorm_private.health`（无记录残留/unsafe/pending）和 `renorm_install._safe_path_under`/`_dedicated_path` 路径检查识别 `RUNTIME_DATA/tools/<name>` 与 `RUNTIME_DATA/mason/packages/<name>` 的直接子目录。任何有记录的安装名一律跳过，无论健康、缺失、损坏、pending 或路径异常，Clean 不改其记录或文件；仅无记录残留作为 `group="residual"` 条目列出，默认绝不选中，需用户 `--select`/Manager 明确勾选。选中项通过既有 `_quarantine`/`_recover_clean`（`clean-journal.json` 加原子隔离重命名）按完整专属目录边界删除；Mason 残留同时清理指向该包的 bin 符号链接和非符号链接 staging 目录，符号链接/非目录/非当前用户所有残留 blocked 不跟随；外部 Shared、专属目录外用户文件和隐藏/未识别隔离目录保留。Clean 不读取配置、Provider、Feature 或执行计划（测试以损坏配置并禁止 `renorm_config.load`/Dependencies.resolve 证明），不改 Provider/Feature/Python/记录/计划。
- **旧逻辑删除与入口恢复**：删除被替代的旧 `_package_clean_items`（按 Provider/Feature/配置 On 状态和 resolver 使用情况把 Private 包判为 inactive/unused）、旧 Clean 包删除路径、`clean_mason`/旧 `--remove-mason` 入口、`_drop_mason_selection`、`_drop_runtime_records` 及其旧状态写入；`renorm_app.py` 恢复 `renorm manage clean`（`--dry-run`、`--select`）并在未注册部署时仅允许既有 Clean journal 恢复，`renorm_manager_ui.py` Clean Up 标签/说明同步资源边界与记录保护语义。文档 `docs/architecture.md`、`docs/installation.md`、`docs/user-guide.md`、`docs/development.md` 更新 Clean 规则、恢复/权限语义和测试列表。
- **中断、权限与隔离恢复**：复用 `_recover_clean` 的 staging 回滚/删除完成和 `_quarantine` 的 durable journal；清理前恢复已存在 journal，权限导致删除失败时保留 journal/quarantine 并在权限修复后重试成功；替换为符号链接的父目录经 `_open_clean_directory`/`O_NOFOLLOW` 拒绝且不触碰外部目标；损坏 journal 拒绝且不改写；未关联 journal 的 `.renorm-clean-*` 隔离物和 `.renorm-install-*` 事务暂存不删除；安装事务证据存在时只报告保留，不由 Clean 误删。
- **测试与契约**：新增 `tests/clean.py` 8 用例（disposable 资源与旧应用制品、记录/健康/配置不读取与显式残留选择、活动/未知阻止、符号链接与非目录安全、staging/deleting 恢复/损坏 journal/未识别隔离保留、符号链接父目录恢复拒绝、权限失败保留重试、锁内审阅重验及 Manager 计划应用）；`tests/upgrade.py` 15 用例含同 pin 损坏 Mason 包真实重装回归；`tests/refactor_contracts.py` 启用步骤 12（必需 98 条）并新增 `CLEAN-INTERRUPTED-RECOVERY`、`CLEAN-REVIEW-REVALIDATED-BEFORE-COMMIT` 可执行探针；`tests/refactor_baseline.py` 与 `docs/development.md` 加入 clean 套件。未新增状态、配置或依赖，未恢复任何旧兼容分支。

### macOS 定向验收（2026-12-26，实际执行，报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step12-mac.DsZAY7/`）

- 隔离 uv CPython 3.12.16 + `-B`；最终 HEAD `b3b45ed17d0b1c201a227b091e59de7638a1ba32`；`tests/clean.py` 8/8 通过（无 skip），`tests/upgrade.py` 15/15 通过（含同 pin 损坏 Mason 包回归）。
- `tests/refactor_baseline.py --timeout 300 --suite clean --suite upgrade --suite first-install --suite execution-plan --suite configuration-v3 --suite private-records --suite private-maintenance --suite activity --suite project-unit --suite startup-lock --suite settings --suite platform-contract --suite unicode-display` → **13/13 passed，Ran 282，无 skip/failure/error/timeout**（clean 8、upgrade 15、first-install 14、execution-plan 7、configuration-v3 12、private-records 20、private-maintenance 13、activity 19、project-unit 104、startup-lock 7、settings 35、platform-contract 13、unicode-display 15）。
- `python -B tests/refactor_contracts.py` → exit **0**，`OK: 98 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]`；`--observe` → exit **0**，`SUMMARY conforms=98, mismatch=5, not-probed=1, partial=5`、`error=0`（剩余 mismatch/partial 均为后续步骤 13/14/15 的既定未来契约，不是 Clean 失败）。
- `bin/renorm manage clean --help` 隔离调用 exit **0**，输出恢复的 `--dry-run`/`--select`（旧 `--remove-mason` 已不存在）；`python -B scripts/package_release.py build --local --output-dir <report>/dist` exit **0**、`verify` exit **0**，最终 HEAD 本地制品 `artifact_id=c766698ed317837d613d1eb1daaaca11e02a5cbbed760c6f84ade3a952716fc1`；未部署。`git diff --check` 通过。

### Ubuntu 定向验收结果（2026-12-26，实际执行，报告 `/var/tmp/rt-step12-ubuntu.A4Kpjl/`）

- 通过 `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到 `b3b45ed17d0b1c201a227b091e59de7638a1ba32`（开始/结束 `git status --porcelain` 为空）；Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4；全部测试使用隔离临时 `HOME/XDG_CONFIG_HOME/XDG_STATE_HOME/XDG_CACHE_HOME/TMPDIR`（`<report>/iso-*`），未修改正式安装或用户数据，未读取或传输任何 SSH 私钥内容。
- **Clean 定向（真实 Linux 文件系统权限/符号链接/恢复）**：`python3 -B tests/clean.py -v` → exit **0**，**8/8 通过、无 skip**；其中 `test_clean_permission_failure_keeps_quarantine_for_recovery_retry` 以非 root 权限失败注入并验证保留 journal/quarantine 后 retry 成功，`test_clean_recovery_refuses_symlinked_parent_and_keeps_journal` 验证父目录替换为符号链接时拒绝且外部目标不变，`test_clean_recovers_interrupted_quarantine_and_preserves_unrecognized_isolation` 验证 staging/deleting 恢复、损坏 journal、`.renorm-install-*`/`.renorm-clean-*` 未识别隔离保留；日志保存在 `<report>/clean.txt`。
- **必需契约与聚焦回归**：`tests/refactor_contracts.py` → exit **0**，**98/98 PASS**（步骤 1–12，`failures=[]`）；`tests/refactor_baseline.py --timeout 300` 同一 13 套件 → **13/13 passed，Ran 282，skip 3（活动套件 1 个既有 Linux 环境项、platform-contract 2 个既有 Darwin 专用项），产品 failure/error 0**；CLI `bin/renorm manage clean --help` 以隔离环境 `/usr/bin/python3` 调用 exit **0**，输出恢复的 `--dry-run`/`--select`。
- **正式路径核对**：验收前后对 `~/.config/renormterm`、`~/.local/state/renormterm`、`~/.local/share/renormterm`、`~/.local/share/renormterm-app`、`~/.local/bin/renorm`、`~/.bashrc`、`~/.profile`、`~/.zshrc`、`~/.local/state/nvim` 生成元数据快照（路径/类型/权限/属主/大小/mtime/链接目标，共 **25763** 项），`diff -u` 为空、**0 changed**；报告目录保留供审核，可安全删除。

### 限制与下一步

- 与步骤 10/11 相同，未重新运行旧 `distribution`/`maintenance`/`manager` 套件中已废止的旧 Clean/升级夹具及完整 GUI/PDF 平台矩阵，不将它们计入通过；步骤 12 的普通资源规则、权限、符号链接和中断恢复已由 `tests/clean.py`、契约探针与真实 Ubuntu 文件系统验证。Manager 安装操作页面（含 Clean 的完整审核/结果页面交互）仍属步骤 13/14 范围，本步骤只恢复并共享 CLI/现有 Clean Up 的计划与执行核心。未进行完整双平台最终验收、未部署、未合并分支、未进入步骤 13。


## 步骤 13：独立入口、查看和配置（macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `bcab7a6`，测试修正 `612156a`）

- **单一独立入口**：`renorm_manager.run_manage()` 仅要求终端并直接运行独立 UI；删除 `--direct`、`_manager`、`_manager-open`、workspace shortcut `m`/featured 入口、Manager pane 生命周期与当前工作区查询、Manager 会话/记录/单实例锁、工作区主题和启动验证依赖。`_manager-run` 保留为内部审核执行子进程（不算受保护活动）。`renorm_manage.dependency_preflight`、`renorm_python` 维护入口和文档同步为 `renorm manage`。
- **服务与 UI 边界**：`renorm_manager.py` 提供 Overview/config 审核计划、真实 resolver 状态/可用性/清单与共享操作计划摘要；`renorm_manager_ui.py` 重写为展示、输入与草稿状态，直接调用这些服务，不重新解析依赖、检查健康、规划安装或执行事务。Settings 的独立窗格逻辑移入 `renorm_settings_ui.py`，不再依赖旧 Manager。
- **核查与文档**：`tests/manager.py` 重写为 13 用例；`tests/refactor_contracts.py` 启用步骤 13（107 条必需契约）；`tests/project-unit.py` 更新内部窗格边界用例；`README.md`、`docs/user-guide.md`、`docs/architecture.md`、`docs/development.md` 更新独立 Manager 入口/页面/警告/移除快捷键说明；删除 `tests/manager-zellij.py`。

### macOS 定向验收（2026-12-26，隔离 uv CPython 3.12.16 + `-B`）

- `tests/refactor_contracts.py`：exit 0，`OK: 107 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]`；步骤 13 的 Overview 四条、Provider 审核三条、`LOCK-MANAGER-SAME-PROTOCOL`、`ACT-MANAGER-NOT-ACTIVE` 全部 PASS。
- `tests/refactor_baseline.py --timeout 300 --suite manager --suite configuration-v3 --suite execution-plan --suite private-maintenance --suite clean --suite activity --suite project-unit --suite settings --suite python-runtime --suite unicode-display`：**10/10 passed，Ran 250，无 skip/failure/error/timeout**（manager 13、configuration-v3 12、execution-plan 7、private-maintenance 13、clean 10、activity 19、project-unit 103、settings 35、python-runtime 23、unicode-display 15）。报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step13-mac/`。
- 真实 PTY 用例 `test_manager_opens_without_core_or_explicit_python` 通过：PATH 仅隔离 python 链接、无任何 Core 工具、显式 Python `/nonexistent/python3` 经兼容维护解释器进入真实 curses Manager，显示 Overview/Python 维护替代/不可用信息并 `q` 正常退出，配置字节不变、无 Manager 记录。

### Ubuntu 定向验收（2026-12-26，实际执行，报告 `/var/tmp/rt-step13-ubuntu.YA43lV/`）

- `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到 `bcab7a6`（后续测试修正 `612156a` 再快进）；Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4；所有测试使用隔离临时 HOME/XDG/TMPDIR，未修改正式安装/用户数据，未读取或传输 SSH 私钥内容。
- 首次运行 `tests/manager.py` 发现 `test_overview_no_reminder_when_both_usable` 的 UI 断言未注入受控 overview 报告，Ubuntu 宿主存在 fd/gh/lazygit/rg 导致误报；确认是测试夹具平台依赖而非产品逻辑，修正为注入同一 overview 报告（`612156a`）后复跑通过，未放宽产品提醒断言。
- 复跑结果：`tests/manager.py` **13/13 OK**（含真实 curses/PTY 无 Core + 显式 Python 失效维护替代、双 Manager 并发锁、Unicode 搜索簇）、`tests/refactor_contracts.py` **107/107 PASS**（步骤 1–13，`failures=[]`）、`tests/project-unit.py` 103、`tests/settings.py` 35、`tests/unicode-display.py` 15、`tests/configuration-v3.py` 12 全部通过；正式路径元数据快照 `formal-before.txt`/`formal-after.txt` 各 **25763** 行，`diff` 为空 **0 changed**。

### 限制与下一步

- 本步骤仅完成独立 Manager 入口、查看和配置；安装/修复/卸载/升级/Clean 的 Manager 审核/执行/结果交互留待步骤 14。旧大型 `maintenance`/`distribution`/`manager` 历史套件中的已废止夹具不重复运行，不计为通过；未部署、未合并，未进入步骤 15。


## 步骤 14：Manager 安装操作交互（macOS 与 Ubuntu 定向验收完成）

### 实现范围（提交 `c03ac20`，测试补充 `d09d438`）

- **共享计划与操作服务**：`renorm_manager.package_operation_actions()` 依据 `renorm_private.health` 服务结果提供 Install/Repair/Uninstall 动作；`operation_review_lines()` 对 package/install/repair/uninstall/upgrade 直接复用 `renorm_install.plan_review_lines`（与 CLI `format_plan` 同源同文本），对 Clean 展示共享 Clean 计划条目；`build_operation_plan()` 增加 upgrade，`plan_digest()` 对 upgrade 使用共享 `plan_fingerprint`，`apply_operation()` 调用 `renorm_managed.upgrade_locked`。`upgrade_locked` 新增可选 expected 摘要比较，CLI 原有无 expected 流程保持不变。
- **归档与官方来源准备**：`renorm_managed.extract_upgrade_archive()` 在临时目录验证 `.tar.gz` 与实际 SHA-256 sidecar、归档成员路径/类型/权限、artifact identity/元数据与逐文件摘要后解包；`download_upgrade_archive()` 使用 Python 标准库获取稳定版/指定版本官方归档及校验和；`renorm_manager.prepare_upgrade()` 返回临时源、请求与完整共享升级计划，失败立即清理。不新增持久状态或后台服务。
- **UI 审核/执行/结果**：`renorm_manager_ui.py` 增加 Packages 详情操作行、Clean 选择页（默认仅可弃置资源）、Upgrade 输入/审核页与执行/失败结果页。审核页展示完整计划与显著的 Additional Installations 内容（名称、版本/来源、类型、原因、链）；确认只提交当前审核的 `expect` 摘要，执行子进程通过既有 `_manager-run` 重验；失败或摘要过期后清除缓存并从磁盘真实配置/状态刷新，不展示乐观结果。
- **测试与文档**：`tests/manager.py` 18 用例、`tests/upgrade.py` 17 用例、`tests/refactor_contracts.py` 启用步骤 14 共 109 条必需契约；`README.md`、`docs/user-guide.md`、`docs/architecture.md`、`docs/development.md`、`docs/installation.md` 同步 Manager 操作、警告、归档/升级审核与清理语义。

### macOS 定向验收（2026-12-26，隔离 uv CPython 3.12.16 + `-B`）

- `tests/refactor_contracts.py`：exit 0，`OK: 109 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]`；`EXTRA-SAME-SHARED-PLAN-DATA`、`EXTRA-RECONFIRM-AFTER-CHANGE` 及步骤 13 全部检查通过。
- `tests/refactor_baseline.py --timeout 300 --suite manager --suite upgrade --suite clean --suite private-maintenance --suite configuration-v3 --suite execution-plan --suite activity --suite project-unit --suite settings --suite python-runtime --suite unicode-display --suite first-install`：**12/12 passed，Ran 286，无 skip/failure/error/timeout**（manager 18、upgrade 17、clean 10、private-maintenance 13、configuration-v3 12、execution-plan 7、activity 19、project-unit 103、settings 35、python-runtime 23、unicode-display 15、first-install 14）。报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step14-mac/`。

### Ubuntu 定向与真实交互验收（2026-12-26，实际执行，报告 `/var/tmp/rt-step14-ubuntu.edzIjS/`）

- `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到 `d09d438`；Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4；全部测试/交互使用隔离临时 HOME/XDG/TMPDIR/tmux socket，未修改正式安装或用户数据，未读取或传输 SSH 私钥内容。
- 聚焦套件：`tests/refactor_baseline.py --timeout 300 --suite manager --suite upgrade --suite clean --suite private-maintenance --suite configuration-v3 --suite execution-plan --suite activity --suite project-unit --suite settings --suite python-runtime --suite unicode-display --suite first-install` **12/12 passed**（manager 18、clean 10、private-maintenance 13、configuration-v3 12、execution-plan 7、activity 19 skip 1 既有 Darwin owner 项、project-unit 103、settings 35、python-runtime 23、unicode-display 15、first-install 14；补入 Manager 升级额外 Core 用例后 `tests/upgrade.py` 复跑 17/17，共 286 Ran，产品 failure/error 0）。`tests/refactor_contracts.py` → exit 0，**109/109 PASS**（步骤 1–14）。
- **真实 curses/tmux 交互**：`tmux_interaction.py` 在隔离 HOME/XDG/PATH（仅隔离 python，系统 `/usr/bin` 工具发现仍按产品 `public_path` 规则显示，缺失 Core 显示 Unavailable）中启动终端 `renorm manage`，真实发送按键完成：无 Core 可启动 Overview → `3` Packages → `/` 输入 `pyright` 搜索 → End/Enter 打开 Pyright 详情（显示 `Operations` / `Install Private` / 依赖 node,npm / Provider 配置）→ Esc → `4` Maintenance → Enter 打开 Clean Up（显示共享计划说明与 `Review selected cleanup 0 selected`、`Nothing cleanable was found`）→ Esc → `j`/Enter 打开 Application Upgrade（显示 Upgrade target、latest stable release、Review Upgrade）→ Esc/q 正常退出；配置字节未变、无 Manager 记录，脚本成功标记 `tmux_interaction=0`。早期脚本因等待未渲染的 Filter 前缀/按换行拆词/搜索依赖匹配选到 node 而失败，均修正为实际 UI 语义后通过，非产品缺陷。
- **真实双进程竞争提交**：`competing_managers.py` 在两个独立 Python 子进程中同时 `config_plan` 同一配置快照的两个不同 Feature 草稿，再并发 `apply_config_plan` 经真实文件锁竞争：结果恰一个子进程 `OK:0`、另一个 `ConfigChanged:Configuration changed in another session.`，最终配置只包含一个胜出修改（`exactly_one_winner=true`），证明 Manager 并发提交在 OS 进程间也由共同维护锁与快照检查串行化。
- **额外安装可见性**：`tests/upgrade.py::test_manager_upgrade_review_shows_added_core_as_additional_in_primary_content` 在 Ubuntu 通过：目标 Catalog 将未安装的 Private Core `shfmt` 加入 Core 后，`prepare_upgrade()` 经真实归档校验得到升级计划，`operation_review_lines` 与 CLI `format_plan` 完全一致，主审核内容含 `Additional Installations:`、`shfmt@v3.15.0`、`type=upgrade-added Core installation`、原因与 `chain: shfmt`；`tests/manager.py` 在 Ubuntu 同时验证 synthetic 直接/间接/仅制备额外项逐项显示及变更后旧确认被 `PlanChanged` 拒绝。
- **正式路径核对**：验收前后元数据快照 `formal-before.txt`/`formal-after.txt` 各 **25763** 行，`formal-diff.txt` 为空 **0 changed**；仓库 `git status --porcelain` 为空，无残留测试进程/tmux server（隔离 socket 已 kill-server）。

### 限制与下一步

- Manager Upgrade 下载官方最新版本依赖网络可达 GitHub Release；离线/本地验收使用带 `.sha256` sidecar 的归档，按已有共享升级事务处理。未重新运行历史 `distribution`/`maintenance` 已废止夹具与完整双平台最终矩阵；不宣称步骤 15 完成。未部署、未合并分支、未进入步骤 15。


## 最终验收前 Manager 三项修复（macOS 与 Ubuntu 定向验收完成）

### 修复范围（提交 `f2575d7`）

- **Upgrade 格式兼容检查**：唯一检查实现仍是 `renorm_managed.check_artifact_compatibility()`。CLI `upgrade_artifact()` 原有预检保留；共享执行入口 `upgrade_locked()` 开头调用同一函数（因此 CLI 与 Manager 直接执行路径都覆盖）；Manager `upgrade_source_metadata()` 在读取/验证目标元数据后、`plan_upgrade` 前调用同一函数，覆盖审核准备、`build_operation_plan` 与 `apply_request`，拒绝发生在任何持久状态写入之前。没有复制检查逻辑，也没有改变格式版本/兼容政策。
- **配置草稿并发覆盖**：`ManagerUI._load_initial_config()` 将读取配置时的 `renorm_config.snapshot(app)` 保存为 `base_snapshot`；`renorm_manager.config_plan(app, config, *, base_snapshot=...)` 在传入时从该 snapshot 读取基准配置并计算 `base` 摘要，同时比较当前磁盘 snapshot（只用于冲突检测）；不一致抛出现有 `ConfigChanged`，审核不会重新基于新磁盘配置生成计划。`ManagerUI._config_plan()` 缓存键包含 snapshot 摘要并传递 `base_snapshot`；`_start_config_review` 捕获 `ConfigChanged` 后保持草稿、设置 `config_conflict` 与“press r to reload”提示、不进入审核。提交仍走现有 `apply_config_plan` 维护锁内 `snapshot_digest(current) != expected_base` 检查；`CONFIG_CHANGED` 分支不再静默调用 `_reload_config()` 覆盖草稿。
- **Manager 升级后退出**：`_apply_review()` 识别 `request.kind == "upgrade"`；`_run_plan` 返回 0 时清理升级临时目录、清除 review、设置 `_exit_after_upgrade` 并立即返回，不调用 `_invalidate()` 或 `_reload_config()`，不显示旧进程结果页或热切换。`_main` 事件循环在看到退出标记后结束；`run()` 恢复信号/清理临时资源并在 curses 结束后向标准输出打印 `Application upgraded successfully. Reopen RenormTerm Manager to continue.`、返回 0。升级失败（非零/PlanChanged）沿用原有操作失败/重审处理与真实记录重载。
- **文档与测试**：`docs/user-guide.md` 补充草稿 snapshot/ConfigChanged、Upgrade 格式预检与成功后退出说明；新增 `tests/manager.py::test_config_plan_uses_edit_snapshot_and_rejects_other_manager_review`、`test_manager_exits_after_successful_upgrade_and_cleans_temporary_resources`、`test_manager_upgrade_failure_keeps_existing_error_page`；`tests/upgrade.py::test_manager_upgrade_format_preflight_rejects_before_any_persistent_change`。

### macOS 定向验收（2026-12-26，隔离 uv CPython 3.12.16 + `-B`）

- `tests/refactor_baseline.py --timeout 300 --suite manager --suite upgrade --suite configuration-v3 --suite execution-plan --suite activity --suite project-unit --suite clean --suite private-maintenance`：**8/8 passed，Ran 203**（manager 21、upgrade 18、configuration-v3 12、execution-plan 7、activity 19、project-unit 103、clean 10、private-maintenance 13），无 skip/failure/error/timeout。
- `tests/refactor_contracts.py`：exit 0，`OK: 109 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]`。报告目录 `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-manager-fixes-mac/`。

### Ubuntu 定向验收（2026-12-26，实际执行，报告 `/var/tmp/rt-manager-fixes-ubuntu.eLqjJR/`）

- `ssh xx-ubuntu` 在 `~/Projects/RenormTerm` 快进到 `f2575d7`；Ubuntu 26.04.1 LTS / Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4；使用隔离临时 HOME/XDG/TMPDIR，未修改正式安装/用户数据，未读取或传输 SSH 私钥内容。
- `tests/refactor_baseline.py --timeout 300 --suite manager --suite upgrade --suite configuration-v3 --suite execution-plan`：**4/4 passed，Ran 58**（manager 21、upgrade 18、configuration-v3 12、execution-plan 7），无 skip/failure/error/timeout；`tests/refactor_contracts.py` exit 0，**109/109 PASS**（步骤 1–14）。
- 正式路径元数据快照 `formal-before.txt`/`formal-after.txt` 各 **25763** 行，`formal-diff.txt` 为空 **0 changed**；仓库 `git status --porcelain` 为空。

### 验收边界与未重复项

- 三项修复均以定向回归和既有共享核心测试验证；未重复步骤 13–14 的完整验收、未重新运行历史 `distribution`/`maintenance` 已废止夹具或完整双平台最终矩阵。Ubuntu 本次为定向套件验收，未重新执行上一步的 tmux 手工会话/双进程竞争附加脚本（相关回归仍由通过的 manager/upgrade 套件覆盖）。未部署、未合并分支、未进入步骤 15；等待人工审核。


## 步骤 15：最终清理、完整恢复与双平台真实制品验收（完成，等待人工审核）

### 实现提交与范围

- `e70dfb9` `fix(manager): discard stale drafts when reloading changed config`：`ManagerUI._read_config()`/`_adopt_config()` 以一次加载结果提交完整配置与新 snapshot；`_reload_action()` 刷新前比较当前磁盘 snapshot 与编辑基线 `base_snapshot`，未变化保留草稿，变化丢弃旧草稿并使用同一份新配置；清理审核、冲突与缓存；加载或 snapshot 失败保留原 `base_config`/`base_snapshot`/`stage` 与 `config_error` 证据，不覆盖损坏文件。`tests/manager.py` 新增 4 条回归（磁盘未变保留草稿、另一 Manager 保存后刷新丢弃草稿并重新审核保存、刷新失败保留状态并恢复），共 24 用例。
- `c1fbaae` `refactor: remove legacy state and finish step 15 cleanup`：删除不可达旧逻辑与旧架构测试，更新文档和帮助。清理 `renorm_validation` 旧 status/evaluate/startup summary，`renorm_deps` 旧 selection/signature/wrapper mutation，`renorm_app` 旧 RollbackStack/switch_runtime/restore_runtime/restore_file/install_token_write/install_shell_hooks/旧 doctor runtime lock/selection，`renorm_maintenance` 旧 activation/binding/refresh/update/prune 字段与 helper，`renorm_private.health_all`、`renorm_python.compatible_python`、`renorm_manager` 死计划 helper/旧 relocation/activate 分支；移除 Manifest `activation` nonce、bootstrap `RENORM_MASON_UPDATE_ONLY`、`--prune-unused-private`、deploy-local `--dependency-mode` 与 install 旧帮助。删除 `tests/dependencies.py`、`tests/maintenance.py`、`tests/validation.py`（旧架构选择/绑定/验证状态测试，已由新聚焦套件覆盖），裁剪 `tests/configuration.py` 与 `tests/distribution.py` 的旧格式/旧激活夹具并同步 `tests/refactor_baseline.py`、CI 与开发文档。核对并保留全部产品入口：`renorm manage`、Settings UI、`renorm _view`/PDF/Preview、发布打包与 `install.sh`、Install/Repair/Uninstall/Deploy/Upgrade/Clean/Doctor/Test-reap；所有入口只使用完整 v3 配置、Private 记录、全局执行计划、共享事务与维护锁，无兼容层或第二套实现。
- `df65dd2` `fix(plan): ignore dependencies that do not apply to host platform`：真实验收发现 macOS `doctor` 因 Linux-only `gio/systemctl/systemd-run/timg` 失败；`renorm_plan.generate` 只解析 `renorm_deps.platform_tools(Catalog.tool_names())`，补充 `tests/execution-plan.py` 平台过滤回归并同步契约探针。
- `7881ac8` `fix(doctor): ignore absent optional private Mason tools`：最小安装后 `doctor` 因可选 marksman 等未安装 Private Mason 误报 `mason: missing` 并 exit 1；仅在存在可用且 Provider 为 Private 的 Mason 工具时要求专属 Mason 运行目录，缺失可选工具正常显示不可用。
- `62740fd` `test(contracts): account for host-platform execution plan tools`：契约 `PLAN-SINGLE-GLOBAL-ACTIVE-JOIN` 的解析调用计数按平台适用工具集合计算。
- 文档与许可证：更新 `docs/installation.md`（旧 schema/v2 不兼容说明、完整 v3 配置、Preset/Provider/Install 策略、验证/Recheck、Clean/Uninstall、本地部署参数）、`docs/development.md`（测试套件清单、Mason 记录来源、构建/发布校验、回归指南）、`docs/architecture.md`、`docs/user-guide.md`（Manager `r` 刷新草稿/失败语义）、`docs/troubleshooting.md`；复核 `THIRD_PARTY_NOTICES.md`、`bin/vendor/README.md`、`bin/vendor/UNICODE-LICENSE.txt`、`bin/vendor/wcwidth/LICENSE` 与便携 popup 校验和，保持 wcwidth 0.9.6 / Unicode 18.0.0 随制品分发、无运行/构建下载、无系统 utf8proc 依赖。

### 双平台自动化验证（最终实现）

- **macOS**（macOS 27.2.1 arm64，uv CPython 3.12.16 `-B`，隔离 `refactor_baseline.py`）：
  - `tests/refactor_contracts.py`：exit 0，`OK: 109 required contract(s) passed at steps [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]`（`62740fd`）。
  - `tests/refactor_baseline.py --timeout 300`：**17/17 passed，Ran 369，skip 1**，无 failure/error/timeout：activity 19、clean 10、configuration 24(skip1)、configuration-v3 12、distribution 11、execution-plan 8、first-install 14、manager 24、private-maintenance 13、private-records 20、python-runtime 23、project-unit 103、platform-contract 13、settings 35、startup-lock 7、unicode-display 15、upgrade 18。报告：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step15-mac-final/`、`rt-step15-final2-mac/`。
- **Ubuntu**（Ubuntu 26.04.1 LTS，Linux 7.0.0-56-generic x86_64，`/usr/bin/python3` 3.14.4，经 `ssh xx-ubuntu`，隔离 HOME/XDG/TMPDIR）：
  - `tests/refactor_contracts.py`：exit 0，**109/109**（步骤 1–14）。
  - `tests/refactor_baseline.py --timeout 300`：**17/17 passed，Ran 369，skip 5**（activity 平台项 1、configuration 隔离资产 1、distribution 无 zsh 1、platform-contract Darwin 专用 2），无 failure/error/timeout；各套件计数同 macOS。报告：`/var/tmp/rt-step15-ubuntu/`。

### 真实制品与验收结果

- **最终本地制品**：在隔离 HOME/XDG/TMPDIR 从提交 `7881ac8` 用 `scripts/package_release.py build --local` 构建并 `verify`；macOS 与 Ubuntu 独立构建得到相同 `artifact_id=6592f62d10fe03e8383639e3a8f9c7136cc494370b7a990191c9935e0665b9aa`、归档 SHA-256 `516dead9c4c3c298f29a369a445c8567d27ddbd5dbc39a62ddd01b666bda9dc9`。后续提交仅测试/进度文档，不在发行 allowlist。
- **首次安装/Doctor/卸载（真实制品）**：
  - Ubuntu `/var/tmp/rt15u`：`install.sh --archive <制品> --yes --preset minimal --dep zellij=private --dep nvim=private --dep fd=private --dep tree-sitter=private --archives <本地校验归档>` exit 0；生成完整 v3 配置、schema 5 `private-installations.json` 记录 `fd/nvim/tree-sitter/zellij`、runtime lazy/plugins/11 parsers、manifest/links；无旧 `runtime/dependencies.json`、`runtime/commands`、`mason-selected.txt`、`application-activation.json` 或配置级 validation status；`manage doctor` exit 0、`Dependency validation: ok`、`mason: not selected`。
  - macOS `/var/tmp/rt15m` 与最终制品全新 `/var/tmp/rt15mf`：真实安装 exit 0，Private `tree-sitter` 由 `--dep tree-sitter=private --archives` 制备并建立健康记录；完整配置/运行时/清单/链接建立；`doctor` exit 0（`/var/tmp/rt15m` 先安装中间提交制品，随后真实升级链 `fcaf757b` → `714fff2f` → `6592f62d`；`/var/tmp/rt15mf` 从最终制品直接首次安装）。
  - 双平台 `manage uninstall --dry-run` / `--yes` 真实执行 exit 0，移除 managed app/runtime/cache/state/config/links，项目文件与外部 Shared 软件保留。
- **真实工作区/持久终端/活动保护**：双平台已安装最终制品的真实 Zellij+Neovim 工作区启动，生成并保持唯一 `execution-plan.json` schema 6；活动期间 `manage python --set` 与 `manage uninstall --yes` 被拒绝且配置/计划字节不变，独立 Manager 可在真实 PTY 只读打开并退出。通过 `_terminal_new` 创建真实私有 tmux 持久终端；终止连接客户端并 `renorm close` 关闭 UI 后 `renorm ls` 显示 `Closed | 1 persistent terminal`；配置修改仍被阻止，配置/计划未变。证据：`rt-step15-final2-mac/activity-evidence.json`、`/var/tmp/rt-step15-ubuntu/activity-evidence.json`、`activity.out`。
- **Manager 无 Core/无可选工具**：从提取的最终制品在 macOS `sandbox-exec` 与 Ubuntu `bwrap` 中隐藏全部 PATH/public-path Core/可选工具，真实 PTY 启动 `renorm manage`，Overview/Maintenance 正常显示不可用提示，进入 Clean Up 审核并执行，真实 `_manager-run` 删除 disposable cache 后退出码 0；两平台 `manager-no-core.txt`/`manager.out` 记录 `clean_removed=True`。
- **Python 边界**：最终制品/提取入口实测 Auto 从隔离 PATH 选择兼容替代且不写配置/清单；显式 `/nonexistent/python3` 保留配置、普通启动拒绝并提示维护替代、`manage python --set auto` 以维护替代成功恢复；`RENORM_PYTHON` 有效覆盖不持久化、无效失败；macOS 无兼容候选用沙箱隔离 Homebrew/uv 失败、Ubuntu `bwrap` 隐藏解释器 exit 127 "No executable Python found"；结果见双平台 `common-results.json`。
- **Upgrade / Catalog 删除 / 格式拒绝**：双平台真实 Upgrade 切换与回退成功（Ubuntu 用同源码临时克隆构建旧/新/Catalog 变体制品；macOS 真实切换链），健康记录与 runtime 保留。Ubuntu 从 Catalog 移除 `fd` 的真实升级列出并删除 `fd` 专属目录/记录/Provider，其余 nvim/zellij/tree-sitter 健康，再升级最终 Catalog 自动恢复为可用 Shared `fdfind`；macOS 移除 `tree-sitter` 的真实升级删除 Private 专属目录/记录/Provider，恢复最终 Catalog 后初始化 Shared `/opt/homebrew/bin/tree-sitter`。临时构建 `SCHEMA_VERSION=99` 目标制品执行真实 `manage upgrade --archive`：双平台均 exit 1 明确拒绝，安装目录全树内容/权限 snapshot `changed_entries=0`。
- **失败回滚/中断**：`tests/upgrade.py`、`tests/first-install.py`、`tests/private-maintenance.py` 的失败注入、事务回滚、中断恢复与歧义证据测试在双平台通过；本轮未对最终本地制品再次执行进程击杀/落盘半途故障注入的实机复跑，列入下方验收边界。
- **正式路径核对**：Ubuntu 验收前后元数据快照（25763 项，路径/类型/权限/属主/size/mtime/link，浮点打印精度归一化）**0 changed**；macOS 最终快照 `rt-step15-final2-mac/formal-after.txt`，窗口内仅观察到用户并发使用的正式 Diary workspace/native Neovim shada 条目更新（非隔离验收命令路径；所有验收命令使用临时 HOME/XDG/TMPDIR 与 `/var/tmp/rt15m*`、`/var/tmp/rt15u`，未部署/安装/升级正式环境）。

### 本轮未完全重复的验收边界（不计为通过）

- 最终制品上的完整真实 PDF/Preview 像素与 Typst live 同步、语言服务诊断交互、支持终端 Unicode 输入显示手工矩阵未逐项重录；由已通过的 `unicode-display`（含真实 PTY/curses）、`project-unit`、`execution-plan`、`settings`、`distribution` 回归及先前步骤真实终端/PDF/Preview 证据覆盖，人工审核可抽查。
- 无开发编译工具时 macOS 原生辅助程序/Ubuntu 系统能力完整实测与需要编译器时额外安装确认流程未在最终制品上单独重跑；本轮验证了现机编译辅助程序、用户 systemd 作用域与真实 Private 制备工具安装，相关逻辑由 `first-install`、`platform-contract`、`startup-lock` 覆盖。
- 最终制品上的故障注入回滚/中断恢复实机复跑（见上）；由双平台自动化事务测试及历史步骤 11 Ubuntu 隔离真实制品中断恢复证据覆盖。

## 步骤 16：未知 Mason 残留回归修复与最终制品真实烟雾验收（完成，等待人工审核）

### 根因与修复（提交 `c9ef18b`）

- **问题**：`d8e5d6d` 之后，`runtime/mason/packages/ghost-tool` 这类 Catalog 之外的未知 Mason 残留被 `bin/renorm_maintenance.py::_inventory()` 当作候选包记录并送入 `deps.resolve`，导致 Manager Packages 页面显示 `Package inventory unavailable` 或对不存在的 Catalog 工具解析失败。
- **修复**：`_inventory()` 统一使用 `supported_catalog = (catalog.tool_names() | catalog.mason) & supported_names`；观察名集合、`private_tools`、`mason_packages`、`shared_records` 均按该集合过滤，Provider resolution 仅处理 Catalog 支持的依赖；删除未知 Mason 候选注入与 `not-checked` 伪 Provider 状态。Clean 的 `_residual_items()` 继续独立按专属目录边界发现未知 Mason / `runtime/tools` 残留，不依赖 inventory 或 Provider resolution；正常 Private 安装、记录、目录边界和清理行为保持不变。
- **定向回归**（macOS + Ubuntu）：`tests/clean.py` 11/11（含 `test_inventory_ignores_unknown_mason_residual_and_clean_preserves_private_package`）、`tests/manager.py` 25/25（含 `test_manager_packages_ignores_unknown_mason_residual`）、`tests/private-maintenance.py` 13/13。按用户要求未重跑完整 17 套件矩阵。

### 最终制品与隔离安装

- 从干净提交 `c9ef18b6d95b7f7df4025def4f49634281ea184e` 在 macOS 与 Ubuntu 独立执行 `scripts/package_release.py build --local` 并 `verify`，得到相同：
  - `artifact_id=a51b3c3a92e697db936daeb1bc53bd3df76f02e56af559e56820cf72f001bd76`
  - 归档 SHA-256 `0fb874142f113a41f4813029f023d823f9fe84465f759a7983dbcce9730dc621`
- 双平台在隔离目录全新安装最终制品并 `manage doctor` exit 0：macOS 安装根 `/var/tmp/rt16m`（Private 记录 `tree-sitter`）；Ubuntu `/var/tmp/rt16u`（Private 记录 `fd/nvim/tree-sitter/zellij`）。所有烟雾命令均以隔离 `HOME`/`XDG_*`/`TMPDIR` 运行（macOS 额外 `RENORM_OUTER_HOME`），未调用正式部署/维护路径。
- Ubuntu 烟雾工具补齐（仅隔离环境）：从 `deps/tools.json` 的固定 URL 下载并核对 SHA-256 后，用最终制品 `manage install --package typst --archives ... --yes` 与 `--package termpdf` 安装 Private `typst`/`termpdf`；`manage install --package tinymist --yes` 经 Mason 安装 Private `tinymist`（`doctor` exit 0，`pdf_preview`/`typst_static_preview`/`typst_preview` 可用，仅可选的 `document_preview` 因未安装 pandoc 显示不可用）。

### macOS 最终制品真实烟雾（证据目录 `rt-step16-mac/`）

- **A 核心编辑 / PDF / Typst / LSP / Unicode**：
  - `preview_shortcuts` 最终制品烟雾 `PREVIEW_SHORTCUTS_OK`（隔离真实 Zellij+Neovim Preview/PDF/Typst/Markdown/图片交互）。
  - `core`：`LSP_OK`（pyright 诊断 `Undefined name undefined_symbol`，hover 返回函数签名）；`TYPST_PREVIEW_UPDATE_OK`（真实 Typst 编译与静态 Preview 保存后 PDF 内容更新）；`PDF_PAGING_LINK_OK`（TermPDF marks 页 0→2，`f` + 链接提示跳转后 page_index=2）；`UNICODE_EDITOR_OK`（真实 pane 输入 `中文 é 👩🏽‍💻 1️⃣ 🇨🇳`，显示宽度 14，光标列 1→4）。
  - `sync`：`PREVIEW_SYNC_OK`（源/PDF 双向同步、多文档、超时、丢失 bridge 报告、关闭预览与 socket 清理）。按仓库 `project-darwin.py` 的 `sync_only` 前置，在隔离配置中临时关闭 `typst.lsp`/`typst.formatter` 后运行；随后恢复完整配置并重建计划，已确认隔离状态一致。
- **B Manager Packages / Clean Up（真实 PTY）**：`manager-mac-evidence.json`、`manager-mac-raw.txt`。
  - 植入未知 Mason 残留 `ghost-tool` 后，Packages 正常加载无 `Package inventory unavailable`，列表中无 ghost-tool；搜索 ghost-tool 显示 `No packages match the current filter.`；过滤 typst 打开详情显示 `Configured  Shared`、`Evidence  Compatible`、`Installed Providers` / `Shared (Homebrew)`，无 ghost 残留或错误。
  - Clean Up 列出 `ghost-tool`（Residual Private，默认未选）与默认可清理缓存；显式勾选残留后进入 `Selected cleanup` 审核并 Apply（Exit 0）。执行后 ghost-tool 删除，正常 Private `tree-sitter` 文件 SHA-256 与记录/配置字节不变，`/opt/homebrew/bin/typst`、`/usr/bin/git` 未变，默认 nvim 缓存清理完成。
- **B Manager Application Upgrade（真实 PTY）**：`manager-upgrade-mac-evidence.json`、`manager-upgrade-mac-raw.txt`、`doctor-upgraded.txt`。
  - 在全新隔离旧制品安装 `/var/tmp/rt16m-up`（`6592f62d10fe03e8383639e3a8f9c7136cc494370b7a990191c9935e0665b9aa`，revision `7881ac8fb063`）上进入 Maintenance → Application Upgrade，输入最终归档路径并打开 Review：显示 `6592f62d10fe -> a51b3c3a92e6`、复用健康 Private `tree-sitter`、验证 Shared Core、`Additional Installations: None`、`Blocked: None`；Apply 后 Manager exit 0，输出 `Upgrade complete.`。
  - 升级后 `--version` 为 `c9ef18b6d95b` / `a51b3c3a...`，`deployment.json` 指向最终 artifact；`config.json`、`private-installations.json`、runtime 全树、测试项目文件与外部 Shared 工具 stat 均与升级前一致；`doctor` exit 0 且 `Dependency validation: ok`；从升级后空闲部署生成首份执行计划（schema 6），`configured_components` 与配置一致，`tree-sitter` Private 可用、`typst` Shared 可用。
- **C 活动保护与清理**：`activity-mac-evidence.json`、`activity-mac.out`。
  - 在升级后最终安装 `/var/tmp/rt16m-up` 启动真实 workspace（真实 Zellij+Neovim）与持久终端；活动 workspace 与关闭 UI 后仅持久终端存活两个阶段，`manage python --set`、`manage uninstall --yes`、`manage clean --select <guard>` 共 6 次调用均被拒绝（非零退出，提示 blocked/active/persistent terminal），配置、执行计划、Private 记录、`tree-sitter` 文件哈希、项目文件、外部 `/opt/homebrew/bin/typst` 与 `/usr/bin/git` 均未变；人工植入的 `guard-tool` 残留未被清理。测试结束后停止 workspace/tmux/scope 进程并移除测试项目与残留；隔离运行目录 socket 已清理。

### Ubuntu 最终制品真实烟雾（证据目录 `/var/tmp/rt-step16-ubuntu/`）

- **A 核心编辑 / PDF / Typst / LSP / Unicode**：
  - `core-smoke.out`：改用真实 TinyMist LSP（Ubuntu 安装的 Private tinymist）：`LSP_OK`（诊断 `unknown variable: undefined_symbol`，hover 返回 `let greet(name: str)` 文档）；关闭唯一 Typst buffer 后客户端停止 `LSP_STOP_OK`；随后重新打开 Typst 文件时客户端重新建立并完成 `TYPST_PREVIEW_UPDATE_OK`、`PDF_PAGING_LINK_OK`（0→2，链接跳转后 2）、`UNICODE_EDITOR_OK`（双向中文/组合/emoji/ZWJ/keycap/旗帜，宽度 14，光标列 1→4）。
  - `sync-smoke.out`：`PREVIEW_SYNC_OK`（真实 TermPDF 控制 socket + TinyMist live sync 全流程，包括源/PDF 双向映射、多点点击、多文档、超时与丢失 bridge）；同样按 `sync_only` 前置临时关闭隔离配置的 `typst.lsp`/`typst.formatter`，运行后恢复完整配置并由安装制品在空闲状态重建执行计划（schema 6，`typst` 组件与 `tinymist`/`termpdf`/`typst` 工具可用）。
- **B Manager Packages / Clean Up（真实 PTY）**：`manager-ubuntu-evidence.json`、`manager-ubuntu-raw.txt`。
  - 植入未知 `ghost-tool` 残留后 Packages 加载正常，无 inventory 错误；搜索 ghost-tool 无匹配；详情显示 `Configured  Private`、`Evidence  Compatible`、`Private (Official Release)`；Clean Up 列出未选中的 Residual Private `ghost-tool` 与 2 个默认缓存，显式勾选残留后审核 Apply exit 0；ghost-tool 删除，全部正常 Private runtime 文件逐文件哈希与记录、配置字节不变，外部 `/usr/bin/git`、`/usr/bin/tmux` 未变。
- **B Manager Application Upgrade（真实 PTY）**：`manager-upgrade-ubuntu-evidence.json`、`manager-upgrade-ubuntu-raw.txt`、`doctor-upgraded-ubuntu.txt`。
  - 在隔离全新旧制品安装 `/var/tmp/rt16u-up`（`6592f62d10fe...`，revision `7881ac8fb063`）上通过真实 PTY Manager 审核并 Apply 最终归档：Review 显示旧→新、复用健康 Private `tree-sitter`、`Additional Installations: None`、`Blocked: None`；Apply exit 0；升级后版本为 `c9ef18b6d95b`/`a51b3c3a...`，部署 manifest/doctor exit 0/Dependency validation ok；配置、Private 记录、runtime 全树哈希、项目文件与外部 Shared 工具未变；从升级后空闲部署 ensure 生成的执行计划 schema 6，配置组件/功能与 v3 配置一致，`tree-sitter` Private 可用。旧安装首次尝试因 Ubuntu 到 GitHub 的 TLS 连接中断在 lazy.nvim fetch 失败（环境/网络问题），第二次尝试成功；未将第一次失败计为产品通过。
  - 注意：为避免网络重试影响验收，`/var/tmp/rt16u-up` 是隔离旧制品安装；正式环境未安装/升级。
- **C 活动保护与清理**：`activity-linux-evidence.json`、`activity-ubuntu.out`。
  - 在最终制品隔离安装 `/var/tmp/rt16u` 启动真实 workspace + 持久终端，活动 workspace 与 terminal-only 阶段 `manage clean --select`/`manage python --set`/`manage uninstall --yes` 6 次全部被拒绝；配置、执行计划、Private 记录、`tree-sitter` 哈希、项目文件、外部 `/usr/bin/git` 与 `/usr/bin/tmux` 均未变，人工植入的 `guard-tool` 残留保留未被 Clean 误删。结束后回收 workspace/tmux/scope 进程、scope 列表为空、隔离项目与 socket 已清理；内核 systemd user `renormterm*` scopes 核对为空。

### 验收边界、清理与正式环境

- 本轮只运行修复定向回归 + 双平台最终制品真实烟雾；未重跑完整 17 套件矩阵、未重跑步骤 15 的其他历史重型套件/故障注入事务回滚实机复跑，也未部署、未合并分支、未修改系统软件或正式 RenormTerm 安装。
- macOS `preview_shortcuts` 完整文档转换/图片矩阵仅在本轮最终制品上验证；Ubuntu 因未安装可选 pandoc 的 `document_preview` 不可用，未重跑完整的 `preview_shortcuts` 文档转换矩阵；Ubuntu 的 PDF/Typst 静态预览更新、LSP 诊断/悬停/停止、Unicode 编辑与 Typst live sync 已实际通过上述 core/sync 烟雾。双平台 Typst live sync 均在隔离配置中按官方 `sync_only` 前置临时关闭语言服务后验证，随后恢复配置和计划（该测试最后断言“关闭预览后 TinyMist client 为 0”仅在语言服务关闭、由 preview 独占客户端时成立；默认配置中语言自有客户端按设计随打开 Typst buffer 保留）。
- macOS 旧制品升级验收中，旧制品全新安装初始没有执行计划（正常由首次 workspace 启动生成）；Manager 成功升级后由隔离安装制品在空闲状态 `renorm_plan.ensure` 生成并校验 schema 6 计划，未把未生成计划当成失败。
- 清理与临时材料：本轮所有 workspace、Zellij、tmux、systemd scope、预览/终端子进程已回收；`/var/tmp/rt16proj-*` 测试项目、隔离 `run/renormterm` sockets 与临时 extract 目录已删除；未触碰其他进程/用户临时资源。审计目录保留：macOS `/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step16-mac/`（含 smoke/manager/upgrade/activity 脚本、日志、证据、制品 dist/、旧制品提取物）与 Ubuntu `/var/tmp/rt-step16-ubuntu/`；隔离安装 `/var/tmp/rt16m`、`/var/tmp/rt16m-up`、`/var/tmp/rt16u`、`/var/tmp/rt16u-up` 保留供人工复核，可变状态/审计日志均不在正式环境。
- 正式路径核对：步骤 16 全部命令只使用隔离环境变量；macOS 正式 `~/.config/renormterm/config.json` 与 `~/.local/state/renormterm/deployment.json` 未被写入（mtime 仍为 2026-12-24）；Ubuntu 正式 `~/.config/renormterm`、`~/.local/state/renormterm`、`~/.local/share/renormterm*` 保持既有 2026-12-23 元数据，未执行正式部署、管理操作或系统安装。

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

步骤 1 checkpoint 当时新增测试文件的 SHA-256（历史记录；步骤 2 已更新 `refactor_baseline.py` 和 `refactor_contracts.py`，当前值以 git 为准）：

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
- Ubuntu（步骤 1）：`/var/tmp/rt-step1-ubuntu.2q2uAx/` 包含 `formal-before.txt`/`formal-after.txt`/`formal-diff.txt`、`contracts-required.txt`/`.json`、`baseline.txt`/`.json`、`logs/`、`verbose-logs/`、`contracts-observe.txt`/`.json`。
- Ubuntu（步骤 2）：`/var/tmp/rt-step2-ubuntu.dmNQIV/` 包含 `formal-before.txt`/`formal-after.txt`/`formal-diff.txt`、`contracts-required.txt`/`.json`、`unicode-display.txt`、`unicode-display-after-fix.txt`、`baseline.txt`/`.json`（修正前失败记录）、`logs/`、`baseline-after-fix.txt`/`.json`、`logs-after-fix/`、`contracts-observe.txt`/`.json`、`dist/`（本地制品及 `.sha256`）、`extract-check.txt`、`artifact-import.txt`、`terminal-check.txt`、`terminal-micro.txt`。
- Ubuntu（步骤 3）：`/var/tmp/rt-step3-ubuntu.Bv3qXl/` 包含 `environment.txt`、`formal-before.txt`/`formal-after.txt`/`formal-diff.txt`、`contracts-required.txt`/`.json`、`python-runtime.txt`、`baseline.txt`/`.json`、`logs/`、`contracts-observe.txt`/`.json`、`build.txt`/`build.err`、`verify.txt`/`verify.err`、`archive.sha256`、`archive-path.txt`、`dist/`、`install.txt`/`install.err`、`installed-check.py`/`.json`/`.err`（含隔离 HOME/XDG、安装链接、安装后入口与解释器状态检查）。
- Ubuntu（步骤 4，历史）：`/var/tmp/rt-s4-ubuntu.IXb2jQ/` 包含 `environment.txt`、`formal-before.txt`/`formal-after.txt`/`formal-diff.txt`、`contracts-required*.txt`/`.json`、`baseline*.txt`/`.json`、`logs*/`、`contracts-observe-after-fix.txt`/`.json`、`activity-after-fix.txt`、`final-build/`（隔离构建输出、日志与本地制品归档/sha256）、`final-install*.txt`/`.err`、`final-real.py`/`.json`/`.err`（真实验收脚本与完整证据）、`explore-baseline.*`（修复前问题复现）；重型隔离 runtime/安装副本已清理，仅保留日志/报告/1.4MB 本地制品供审核。
- macOS（步骤 4 最终收尾）：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step4-final/` 包含 `baseline.json`、`logs/`、`contracts` 输出、`build-committed.txt`/`verify-committed.txt`、`dist-committed/` 本地干净制品、`acceptance-committed/` 真实三阶段验收 `acceptance.json`/`stdout.txt`/`cleanup.txt` 与只读验收脚本；隔离 base 已清理。
- Ubuntu（步骤 4 最终收尾）：`/var/tmp/rt-s4-ubuntu-final/` 包含 `contracts.txt`、`activity.txt`、`project-unit.txt`、`maintenance.txt`、`ubuntu_real.py`/`ubuntu-real.json`/`ubuntu-real.stdout`/`ubuntu-real-cleanup.txt`；隔离测试 base/runtime 副本与 scope 进程已清理。
- macOS（步骤 5）：`/private/var/folders/y8/sj9jd5kx2794m0gb16_0h1740000gn/T/opencode/rt-step5-mac/`（`baseline.json`、`logs/`、`observe.json`/`.txt`）与 `rt-step5-contracts.json`；测试自有临时 socket/进程已回收。
- Ubuntu（步骤 5）：`/var/tmp/rt-s5-ubuntu.0tdmH2/` 包含 `environment.txt`、`formal-before.txt`/`formal-after.txt`/`formal-diff.txt`、`contracts-required.txt`/`.json`、`startup-lock.txt`、`activity.txt`、`project-unit.txt`、`maintenance.txt`、`manager.txt`、`observe.txt`/`.json`、`rc.txt`、`checkout.txt`；测试自有隔离环境已由运行器清理，无残留 fake server 进程。

所有测试自有临时 HOME/XDG/worktree/进程已清理；没有后台测试进程残留。这些目录仅用于审核诊断，不进入 Git，不是运行时或发布所需资源。

## 后续工作与阶段边界

1. **步骤 1 已完成并通过人工审核**：macOS 与 Ubuntu 重构前基线验收全部通过，实际结果见上文历史记录；回填 checkpoint 已提交并推送到 `origin/refactor/dependency-model`（`f740618`）。
2. **步骤 2 已完成**：macOS 实施、审查收尾和 Ubuntu 专项验收全部通过；内置 wcwidth 0.9.6（Unicode 18.0.0）完整分发、无系统 utf8proc 依赖、测试与真实终端结果见上文。步骤 2 检查点为 `341f0bf`、`c92531c`、`06716a4`、`6e870ed`。
3. **步骤 3 已完成，等待人工审核**：macOS 实施、轻量探针、惰性候选选择、性能对比与隔离验收，以及 Ubuntu 专项验收（必需契约 27/27、python-runtime 23/23、完整 11 套件 11/11、安装后入口/符号链接/真实解释器路径、Auto/Explicit/`RENORM_PYTHON`/维护替代、清单字段与部署制品源码校验）全部通过；详见“步骤 3：Python 薄入口与解释器选择”章节。本次验收未修改产品代码，未进入步骤 4。
4. **步骤 4 已完成最终收尾**：维护安全由独立直接证据判定，`renorm ls` 恢复正常 Zellij/tmux 只读查询并只读过滤过期终端，仅在工具不可用时回退直接证据保守判断；macOS 与 Ubuntu 的真实活动/终端验收、契约与回归已通过。最终实现提交 `4adbfd4`，详见“步骤 4：独立活动证据”章节。
5. **步骤 5 已完成，等待人工审核**：启动与持久终端创建复用既有维护独占锁，工作区启动/终端创建在锁内完成验证、进程创建、证据可见与登记，维护在锁内重查活动；macOS 必需契约 37/37、完整 13 套件 13/13（Ran 802，非 skip 793，skip 9）、观察 `error=0`；Ubuntu 必需契约 37/37、`startup-lock` 7/7（真实 flock 竞争、SIGKILL、故障注入与残留 socket 分类）、`activity` 19、`project-unit` 104、`maintenance` 189、`manager` 175、观察 `error=0`，正式路径快照未变化。实现提交 `d0bb1c0`，详见“步骤 5：启动与维护共同锁”章节；未部署、未合并分支、未进入步骤 6。
6. **步骤 6 已完成（等待人工审核）；步骤 7 同步架构简化**：实现提交 `ecd6221`、进度 `6f55952`；步骤 7 提交 `a4c1a47` 同步把步骤 6 记录扩展为专属安装目录边界所有权（schema 5）并更新 `plan.md`/`stages.md`/契约/测试，不重新开启步骤 6 验收。
7. **步骤 7 已完成，等待人工审核**：完整配置 v3、严格只读拒绝、显式 Provider 与初始化器、独立配置写入、目录边界所有权与整体卸载简化均已完成；实现提交 `a4c1a47`。临时撤下 Upgrade/Clean 等旧入口与未迁移旧回归用例说明见“步骤 7”章节。
8. **步骤 8 已完成，等待人工审核**：唯一全局执行计划、运行时消费者切换、旧 runtime selection/commands/validation 状态删除、CLI/Manager 纯配置保存统一与 no-op 已完成；实现提交 `e34bb9b`，首次启动顺序修复提交 `bec1d2e`，详见“步骤 8：全局执行计划与运行消费者切换”章节。未部署、未合并分支、未进入步骤 9。
9. **步骤 9 已完成，等待人工审核**：首次安装共享制备设施/完整计划与额外安装披露、内容验证后记录提交、持久可恢复事务、真实 Ubuntu 制品安装及事务失败回滚已完成；实现提交 `d25b3e6`，Private Neovim 制备修复提交 `36adabd`，测试补充提交 `57ad087`，父目录权限安全修正 `6308d26`；macOS/Ubuntu 契约与聚焦回归、macOS 本地制品 build/verify、Ubuntu 从本地制品真实首次安装与回滚通过；详见“步骤 9：共享制备设施和首次安装”章节及后续修正记录。未部署、未合并分支。
10. **步骤 10 已完成，等待人工审核**：已有安装的 Install/Repair/Uninstall 已迁移到步骤 9 共享计划/持久事务，旧依赖规划/运行时制备/包日志/repair/redeploy 逻辑已删除；实现提交 `8334b30`；macOS 与 Ubuntu 必需契约 82/82、聚焦 11 套件 11/11、macOS 本地制品 build/verify、Ubuntu 新制品真实 Repair 失败回滚/成功替换、Install 覆盖残留、Uninstall 不级联、并发审阅重验和最终健康复验通过；详见“步骤 10：Install、Repair、Uninstall 迁移”章节。未部署、未合并分支。
11. **步骤 11 已完成，等待人工审核**：步骤 10 遗留 Mason 制备修正已独立提交 `b516e57`（进度 `4615d33`）。Upgrade 已恢复并重构为复用共享计划/持久事务的独立事务，Catalog 新增/删除、全部 Private 记录维护、缺失/新增 Core 保证、Optional 不自动安装、共享不受修改、目录边界与格式预检均完成；实现提交 `d3f11fa`、测试 fixture 私有模式修正 `e1aa808`；macOS 与 Ubuntu 契约 93/93、聚焦 12 套件 12/12（Ran 273）、macOS 本地制品 build/verify（`57031113…`）、Ubuntu 真实三制品（A/B/C）升级/中断恢复/格式预检零写入和正式路径核对 25762 项 0 changed 全部通过；详见“步骤 11：Upgrade、Catalog 变化和格式边界”章节。未部署、未合并、未进入步骤 12。
12. **步骤 12 已完成，等待人工审核**：Clean 已按最终资源边界模型恢复并重构，macOS 与 Ubuntu 定向验收全部通过；实现提交 `b3b45ed`，Mason refresh 修正 `6cb42f7`（进度 `da74bb6`）。未部署、未合并，未进入步骤 13，不宣称完成步骤 13 的 Manager 安装操作 UI 或完整平台矩阵。后续进度/回填提交自身 hash 以 `git log -1` 为准。
13. **步骤 13 已完成，等待人工审核**：独立 Manager 单入口、Overview/配置派生警告、双 Manager 并发提交与无 Core/显式 Python 替代真实 curses 验收通过；实现提交 `bcab7a6`，平台无关测试修正 `612156a`，详见“步骤 13”章节。下一步步骤 14（Manager 安装操作交互）。
14. **步骤 14 已完成，等待人工审核**：Manager 安装操作交互（Install/Repair/Uninstall/Clean/Upgrade）已完成，共享计划/摘要与 CLI 一致，额外安装显著披露，审核漂移拒绝，失败回到真实记录；实现提交 `c03ac20`，升级额外 Core 披露测试 `d09d438`，macOS/Ubuntu 定向与真实 curses/双进程竞争验收通过，详见“步骤 14”章节。未部署、未合并、未进入步骤 15（最终清理、完整恢复与双平台验收）。后续进度回填/提交自身 hash 以 `git log -1` 为准。
15. **最终验收前 Manager 三项修复已完成（等待人工审核）**：Upgrade 共享执行路径格式预检、配置草稿 snapshot/ConfigChanged 并发保护、升级成功后清理退出，实现提交 `f2575d7`；macOS 8 套件 Ran 203、Ubuntu 4 套件 Ran 58、契约 109/109、Ubuntu 正式路径快照 0 changed。未重复步骤 13–14 完整验收，未部署、未合并、未进入步骤 15。
16. **步骤 15 已完成，等待人工审核**：最终清理、完整恢复、Manager 刷新修复、平台/doctor 真实修复与双平台真实制品验收完成；实现提交 `e70dfb9`、`c1fbaae`、`df65dd2`、`7881ac8`，测试同步 `62740fd`；最终制品双平台 ID `6592f62d10fe03e8383639e3a8f9c7136cc494370b7a990191c9935e0665b9aa`；17 套件 369 Ran 全部通过、契约 109/109；真实安装/升级/Catalog 删除/格式拒绝/卸载/活动保护/持久终端/Manager 无 Core/Python 边界记录见“步骤 15”章节。未部署、未合并；三份重构文档保留至人工审核后按 stages §1.2 删除。
8. **非强制优化候选（已评估，未实施）**：非显示命令不必要的 `wcwidth` 导入开销仍存在（修复后 `renorm --help` 兼容解释器首位约 164ms，其中相对步骤 2 的启动验证增量仅约 6ms）；避免它需要延迟多处显示模块导入并影响步骤 2 已验收导入检查，未在步骤 3 改动；不作为后续步骤的强制前置。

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
