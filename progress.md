# 私有 Neovim 环境重构进度

## 当前交接

2026-12-28，分支 `refactor/nvim-environment` 已完成第 1 阶段（`112de76`）、第 2 阶段（`cbbf6eb`）、第 3 阶段（`fa6a1bc`）、第 4 阶段（`4f07f0b`）、第 5 阶段（`3dffb5c`）和第 6 阶段（`7aada6b`）。另有独立的 `rb` 修复（`bf1dbba`）。第 7 阶段已在 Mac 与 Ubuntu 验收，插件适配版 `18b78c7` 已在两端部署。

**下一步**按[计划](plan.md)收集试用反馈。问题在重构分支上修复并按影响范围验证。用户确认试用稳定后再进入第 8 阶段。未合并到 `dev` 或 `main`，未发布。

- Mac 自带的 Python 3.9.6 不满足要求。可在当前终端临时使用 `export PATH="$HOME/.local/share/uv/python/cpython-3.12-macos-aarch64-none/bin:$PATH"`，已验证 Python 3.12.16，无需安装。
- 需要 Ubuntu 验证时可从 Mac 用 `ssh xx-ubuntu`，仓库在 `~/Projects/RenormTerm`。先核对 `git status -sb` 和 `git rev-parse --short HEAD`。Ubuntu 工作树仍为 `8d7735c`，第 2 至 7 阶段使用临时源码副本。日常安装版本与 Ubuntu 的源码工作树独立。首次安装测试需要可解析的 Git HEAD，可在独立临时副本中初始化并提交测试快照。SSH 会话没有 Node.js 时可临时把已有的 `~/.nvm/versions/node/v24.21.0/bin` 放入 PATH。使用已装的 Private Neovim 0.13.0。不要改全局环境。

## 第 7 阶段验收、部署与试用

### 试用反馈 · 默认插件适配与升级修复

- **当前版本** 2026-12-28，Mac 和 Ubuntu 均从 `c170e4c` 升至 `18b78c7`。试用包 ID 为 `034789c3302d064043848fb17cbae9c612331a076d98e80e6a487cd0d39fa3d1`。两端回退包、校验和、之前的个人配置及被替换的插件目录放在 `~/.local/share/renormterm-backups/pre-blink-trial-945cc99dc411/`。试用稳定后可按需移除这份备份。
- **补全** Mac 上个人 Lazy 已更新到 blink.cmp 的 2.x 主分支代码，旧模板缺少 blink.lib。默认模板声明依赖并继续使用 Lua 匹配。安装时预备依赖供离线首次启动。更新了 6 个核心插件和 4 个个人模板插件的起始版本，已有个人目录仍由用户管理。经同意核对两端未改动的模板并单独应用，Mac 保留原 5 个版本，只增加 blink.lib。Ubuntu 用 Lazy 恢复 4 个更新和新依赖。老模板的手动步骤见[安装说明](docs/installation.md#plugins-and-language-tools)。
- **核心升级** 首个试用包在两端升级时安全退出，旧安装仍生效。Lazy 安装时会把原有版本写回临时清单，随后按该清单恢复就会选回旧版。现在安装和更新直接使用核心声明中的目标提交，逐个核验。增加离线回归，区分旧版、目标版和上游最新版。安装时同时更新过期的 Tree-sitter 解析器并检查结果，编译工具要求至少 0.26.1。两端 11 个解析器里有 6 个更新。未改动 Shared 软件。
- **验证** 两端各通过安装与升级、配置 82 项和编辑器 18 项（含新增专项）。真实输入触发候选菜单、Ctrl+Y 选词和折行移动均通过。两端工作区 UI 通过。Mac 首次临时环境缺少原生辅助程序，补入后单测废纸篓和撤销通过，再跑工作区 UI 通过。Ubuntu SSH 默认 nvim 为 0.11，改用现有 Private 0.13 后交接专项通过。GitHub 直连超时，使用本机已有代理完成下载。两端用旧版副本验证核心升级和个人插件恢复，通过后重新构建、校验、预览和部署。
- **部署后** 两端各核对 10 个核心仓库、6 个个人仓库和 11 个解析器。日常入口、Settings、Manager、偏好与 Private 记录检查通过。实测 Git 行标记、格式化、Markdown 检查、配对和补全。Doctor 重查通过，Mac 14 项语言工具和前置依赖均兼容。Ubuntu 仍缺选装的 texlab 和 chktex。按本轮变更范围未重跑整机验收、性能基准或卸载。

### 试用反馈 · 语言服务热切换和个人配置入口

- **上一版** 2026-12-28，Mac 和 Ubuntu 从 `62242d0` 更新到 `c170e4c`。试用包 ID 为 `945cc99dc411a50f1c6d0246b3b9fe42bce965462c60314dd8fcab686a610429`。两端预览无新增、移除或阻塞。部署后已核对实际日常入口、菜单、偏好和 Private 记录。上版回退包及校验和在两端的 `~/.local/share/renormterm-backups/pre-hot-trial-4254dddd301c/`，不需要回退时可删除。
- **Languages** 旧开关与软件维护共用空闲限制。现在只接受内置语言服务和自动检查的布尔值，保留维护锁及原配置快照检查。启动和保存共用执行计划中已验证的工具，不变更软件来源和路径。保存后通知所有可达的工作区，未收到通知的编辑器重开后读取。Tinymist 正在服务预览时延后关闭，预览和同步收尾后释放。自管的个人服务不受开关控制。Manager 的软件操作仍需空闲。
- **插件和工具** Settings → Editor 直接打开个人配置文件、目录或 Lazy。Packages → Language Tools 分组列出语言服务、格式化与检查工具、Typst 集成。旧版 Markdown 和 LaTeX 插件配置只在加载时读开关。经用户明确同意并逐字核对，已单独更新两端完全未改动的个人 `plugins.lua` 至新模板。其余个人文件保持原样。正常升级仍不覆盖个人配置。
- **验证** 两端各通过 296 项回归（前轮八组及 editor-extensions）。Mac 工作区界面测试通过。Ubuntu 该套件最后的格式化测试因 SSH 环境缺少工具路径失败，临时加入现有 plan-commands 目录后单跑 `features-config.lua` 通过。真实终端发现包表格漏绘标题，修正后两端 48 项 Manager 回归及部署前后菜单实测通过。实测采用隔离的设置和工作区，调用实际 Neovim、Pyright、Ruff、Tinymist 进程，模拟预览占用后确认释放。预览和同步由工作区专项覆盖，未跑真实预览窗口与热切换的联动全流程，未重复主机全量和卸载验收。Ubuntu 仍未安装 chktex 和 texlab。

### 试用反馈 · 自动检查和按需功能

- **上一版** 2026-12-28，Mac 和 Ubuntu 已从 `0cb610b` 更新至 `62242d0`。两端使用同一份已校验的试用包 `4254dddd301c236d44ed9f2b2397f1f4676583e18e825a0346221b8c2878b2fb`。未新增或移除软件。配置、偏好、个人文件与 Private 记录逐项比对未变。回退包和校验和在两台机器的 `~/.local/share/renormterm-backups/pre-usage-trial-90f1de2ad916/`，不再需要回退时可以删除。
- **Settings** 原先仅读取已有验证结果。现在独立打开和按 `r` 时后台检查自动语言服务、自动检查工具及运行依赖，复用有效结果。工作区内只读本次执行计划。第 5 页仅控制自动运行的内置项。Python 的 Pyright 和 Ruff 分开控制。预览保留打开方式和刷新偏好。集成、手动格式化和编译按需使用，旧配置中的关闭项保持不变，恢复示例见[使用指南](docs/user-guide.md#settings)。
- **Manager** Packages → Language Tools 和详情页说明普通 LSP 可通过个人 `editor/tools.lua` 替换。Tinymist 保留给 Typst 预览和跳转。关掉语言服务时，Overview 不再催用户为关联格式化重新打开它。
- **验证** 两端各通过 279 项回归，涉及 manager、settings、execution-plan、configuration、configuration-v3、project-unit、platform-contract、private-maintenance。Neovim 加载检查通过。部署前后均用真实终端验证自动检查、展开、刷新、预览偏好和 LSP 提示。部署后 14 个语言工具和运行依赖均有明确结果，Mac 全部可用，Ubuntu 仅缺 LaTeX 的 texlab 和 chktex，未增装。未重跑无关的主机全量和卸载验收。

### 试用反馈 · 开关可用性、刷新与版本显示

- **上一版** 2026-12-28，两端已通过正常升级入口从 `ae89e95` 更新到 `0cb610b`，制品 ID 为 `90f1de2ad9168a1b3166a916e9759f4ff198a7085dc4a42e60099a4086585214`。升级预览无新增或移除，部署后配置、偏好、个人文件和 Private 记录保持不变。两端均保留校验过的上一版安装包及校验和，位于 `~/.local/share/renormterm-backups/pre-switches-trial-65919b4d63ea/`，不再需要回退时可删除。
- **Settings** 仅在进入相应页面时后台读取已有结果。未安装、不兼容、未检查及缺前置开关分别显示原因。整组切换、重置及鼠标操作均保留不可用项偏好，个人 Lua 不受影响。Preview 分为三组，`r` 刷新，`R` 打开重置菜单。
- **Manager** 刷新遇到其他窗口修改时默认保留草稿，确认后才丢弃。Packages 和状态查询使用解析器确定的首个候选，避免后一个兼容版本掩盖前一个版本的问题。Overview 汇总兼容数量及受影响功能。Mac 28/28，Ubuntu 29/32，后者缺少 texlab、tex-fmt、chktex，未增装。未增设 Attention。
- **验证** 两端各通过 276 项回归（manager、settings、execution-plan、configuration、configuration-v3、project-unit、platform-contract、private-maintenance）。部署前后通过真实终端复查分组、刷新、语言提示和概览。Ubuntu 初次专项按连续文本匹配时遇到终端增量绘制，等状态加载后再展开，三项提示均完整显示。未重跑完整主机、卸载验收。仍在试用，未合并 dev。

### 试用反馈 · Settings 与 Manager

- **上一版本** 两端均部署 `ae89e95`，制品 ID 为 `65919b4d63eae49d305352543fdbe3202ac853ad2eb538a47f4c855294af92f6`。本轮从 `9add02b` 升级到 `24c3c5e`，现场看到备用 Neovim 的问题提示没有路径，补上路径、原因及已选来源的兼容性后再次更新。两次预览均无需安装或移除工具。原配置、偏好、个人文件、Private 记录保持不变。两端保留已验证的上一版回滚包和校验和，位于 `~/.local/share/renormterm-backups/pre-settings-trial-cb774fae6164/`，无需回退时可删除。
- **开关** Manager 移除 Features。Settings 的第 3、5、6 页分别控制预览、语言与集成。Enter 展开语言，Space 切换。通过原配置保存入口写入 `config.json`，保护活动工作区、持久终端和并发修改。普通偏好与开关分开重置。个人插件和语言服务仍由个人 Lua 管理。
- **检查** 旧 Manager 只读已有结果。终端环境变化会让旧结果不再适用。现在打开 Manager 或按 `r` 时补查所需工具，Maintenance → Validate All 可重新检查所有安装副本。Mac 33 份全部通过。Ubuntu 36 份中只有 `/usr/bin/nvim` 0.11.6 不兼容，已选 Private 0.13.0 正常。Ubuntu 未安装的 LaTeX 工具为 chktex、tex-fmt、texlab，本轮未增装。切换终端环境后，暂未用到的安装副本可能重新显示 Not checked。
- **验证** 两端各通过 253 项测试，覆盖 manager、settings、execution-plan、configuration、configuration-v3、project-unit、platform-contract。提示改进后每端再通过 41 项 Manager 专项。用独立缓存验证首次补查与复用，第二次均无重复探测。真实入口复查设置、菜单、全查与文件保留，Ubuntu 实测失败副本路径及选用版本正常的提示。未重跑与本次设置界面无关的主机全量及卸载验收。

### 首次试用部署

- **首版** 两台机器均已从重构分支 `9add02b` 部署，安装包 ID 为 `cb774fae6164cb2ea4440c95ca28943b2db558bc53dc22f368cd39f734cc0874`。两端分别构建、校验，均为 161 个发行文件，不含计划和进度。已验证实际安装目录、入口链接、启动浏览器、顶部新建提示、取消退出、`renorm manage doctor` 及空闲状态。两台机器的配置、Settings 和已有 Private 记录内容不变，新建的四份个人文件与模板一致。
- **试用重点**。照常使用 `renorm`、`rb`，观察配对、方向键、预览、终端和多连接。默认前缀仍为 Ctrl-r，在 Settings 第 4 页选择其他前缀后重新连接。换走 Ctrl-r 后检查重做、插入寄存器和历史搜索。提示延迟要重启工作区。保留此处记录反馈。
- **修复**。Zellij 的连接按各自前缀打开菜单，但部分内部动作仍回发固定 Ctrl-r。客户端现在使用生成本次按键配置时的同一组字节。两平台真实 F8 图片预览切回编辑器并返回通过。四种前缀的内部动作均有单元回归。已补充帮助、使用说明及离线 CI 测试。
- **验收**。每端 221 项针对性测试通过（settings、manager、project-unit、platform-contract、execution-plan、upgrade-handoff）。工作区 UI 回归分段通过。更新前缀提示和不安全配置的旧断言，为模拟预览提供独立执行计划、Typst 编译开关和目录。真实主机测试改用当前 Providers、按隔离副本路径调整的 Private 记录和实际启动校验。未重跑此前通过且本次无变化的完整下载和卸载测试。
- **真实主机**。Mac 的 `project-darwin.py` 默认、预览和同步各一次通过，前缀修复后只补测相关操作。Ubuntu 首次因固定行号误点文件、断言要求根目录提供无效菜单而失败，改为按实际目录和正文定位，专项通过。第二次发现 F8 返回编辑器失效，专项修复验证通过后经用户同意第三次 `project-host.py` 全部通过。Ubuntu 另用已有同步场景测试实际 Typst 源码与 PDF 双向跳转、未保存快速编辑和错误恢复。首次临时入口误用了 Mac 专属就绪条件，改用实际编辑窗格后通过。Mac 的临时前缀测试修正了导入路径和转义。未做真实图形终端的人工观感和长期日常使用验证。
- **耗时**。两端顺序测试，每版预热后交替三次取中位数，单位为毫秒。Mac 旧版到新版的无界面编辑器启动为 25.9 → 30.7，Manager 首屏为 157.6 → 157.7，打开 Features 为 0.7 → 0.7。Ubuntu 分别为 25.8 → 30.8、285.5 → 284.9、1.8 → 1.9。首屏测到 Overview 出现，未计完整依赖扫描，编辑器耗时不含工作区启动。
- **升级过程**。两台旧开发版均无法为新版准备脚本提供 `RENORM_MASON_TARGETS`。Ubuntu 旧升级器还会尝试刷新已固定的 Mason 工具。两端先在隔离副本验证过渡方案。正式部署前确认空闲并备份。Mac 唯一偏差为旧版锁文件排版，确认 JSON 内容相同后按旧提交及包内哈希恢复原始字节。用分支 `b4b9f50` 和 `8d7735c` 的两份 Mason 清单及 `bootstrap.lua` 构建临时过渡包 `4c17651a8f0c`，再经新版升级入口切到最终包，两步均先预览，没有新增或移除依赖。自动审批因替换 HOME 的风险拒绝了一次额外的 Mac 副本自动升级，未重试该动作。正式部署使用正常用户目录，已验证成功。过渡方案仅供本轮两个旧开发版本使用。
- **回退资料**。分别在各机 `~/.local/share/renormterm-backups/` 下保留 Mac 的 `pre-nvim-trial-7f45bd08556c`（68 MiB）和 Ubuntu 的 `pre-nvim-trial-32d088a9f20c`（848 MiB）。含已校验的旧应用包、运行目录存档和配置记录。旧版本没有 v1 入口，不能直接用新版升级命令降级。需要回退时先保留试用期的新配置、确认无活动会话，再按旧安装记录单独恢复。未执行整机回退。试用结束并确认不再需要回退前保留备份。两端专用临时目录已清理。

## 第 6 阶段结果

- 原先首次创建中断后可能只留下 `init.lua`，再次打开时误认为模板已完成。现先在同级临时目录准备好文件，再以系统提供的禁止覆盖操作放到目标位置。已存在的个人仓库（含空目录）、主动删除的文件和未保存修改都保留。突然断电或强杀可能留下临时目录，不影响重试，不自动删除未知内容。
- 明确设为 `enabled = false` 或 `cond = false` 的声明不再因自身、导入或依赖与核心重名而拦下其他插件。实际冲突仍报告来源并停用个人插件组。动态条件和复杂合并保守处理。工作区外从 Personal configuration 可绕开个人启动脚本修复文件，工作区内复用已打开的配置。暂不增加诊断页面、按文件备份和新启动模式。
- Manager → Maintenance → Restore personal extensions 分开审阅插件和个人语言工具。只加载所选类别需要的可信声明，插件代码仍可能执行。逐项记录恢复、已满足、缺少版本记录、由 Manager 管理、缺少前置条件和失败。可取消、重试，用 `:messages` 看详情，`:qa` 返回。保留 Features，区分默认开关、工具就绪与实际文件中运行的服务。暂不把语言开关移到 Settings 或即时启停服务。
- Mac 与 Ubuntu 各通过 102 项针对性测试（`editor-extensions.py` 15、`manager.py` 37、`settings.py` 39、`upgrade-handoff.py` 11）。Manager 窄屏测试已按新列名检查。Ubuntu 默认克隆目录可能允许同组写入，验证了拒绝不安全目录，仅对自己信任的测试仓库设为 700 后重试成功。操作见[换机指南](docs/installation.md#moving-your-editor-to-another-machine)。
- 换机测试仅携带四个个人文件。模拟 Manager 菜单选择，使用真实 Neovim、Lazy、Mason、本地 Git 和本机 HTTP 下载，先让一项返回 404，再重试。确认版本、编辑行为和本机 Settings 保留，实际 C 文件收到 clangd 的未声明标识符诊断。未访问公共插件市场，未进行完整交互式主机验收。

### 同轮独立修复 rb

- 复现 Tab 选中后右键 Move 把原目录当作目标而静默退出。现询问目标，单项支持文件夹或完整新路径，多项可输入目标文件夹或右键目标目录。受保护的根目录等不适用的菜单操作隐藏。Open as Project 使用右键点中的目录。顶部显示可点击的 `a New File` 和 `A New Folder`，随宽度调整快捷键提示。
- 补齐侧栏测试缺失的执行计划，避免伪终端等待响应，修复 Mac 测试失败后读取线程阻塞清理。单独触发超时验证退出和临时目录清理。两平台各通过 `tests/browser-ui.py` 六组交互场景及 `tests/workspace-ui.lua` 的浏览器 q 分支。覆盖多选、右键移动、取消替换、重命名、点击新建、窗口缩放和按目录打开项目。两平台本地发布包均已构建并校验。

## 第 5 阶段结果

- 改动前固定候选 v0.3.0，用命令行和 Manager 升到离线构造的 v0.5.0。安装参数不变时两者都成功。目标 Python 和 Lua 同时将 `RENORM_MASON_TARGETS` 改名后，两者都在 Neovim 准备阶段报缺少参数。旧 Python 只切换了读取文件的根目录，仍按旧约定调用新 Lua。失败后保留了未启用的已校验副本、检测缓存和日志，原部署、链接、配置和运行目录未改变。
- 新版两条入口均通过上述对照。发起端校验当前安装和目标包，拒绝来源或完整性不符、未声明文件、缺少入口以及项目索引、配置、依赖元数据、Private 记录、恢复日志格式不匹配的包。只有目标包解释依赖清单、持维护锁、检查活动工作区、执行前复核、准备、提交及恢复。Manager 预览无锁，提交时凭审阅摘要重算。交互式命令行确认后再复核。有未完成事务时只读预览会停止，由后续维护操作恢复。
- **v1 调用约定**。发起端用自己的 Python 加 `-IB` 启动目标的 `bin/renorm_upgrade_v1.py`。唯一参数为 JSON，含 `mode`（`cli`、`review` 或 `apply`）、`active` 和 `target` 两个包 ID、`expect`（仅 Manager 执行时必须提供审阅摘要）、`archives`、`yes`、`dry_run`。仅 `review` 从标准输出返回 JSON，包含 `kind=upgrade`、`lines`（样式和文字）、`blockers` 与 `digest`。执行成功返回 0，方案变化返回 12，其余失败停止。旧版无需理解新版内部方案。预览会运行目标代码，校验和无法证明本地包的作者，请只使用可信来源。
- 已发布的 v0.2.0、v0.2.1 仍使用原升级脚本。核对版本标签确认其配置格式为 2，依赖元数据格式为 3，当前分别为 3 和 6。不能直接原地升级。先备份，按[安装文档](docs/installation.md)处理旧数据。旧卸载器也没有本轮的链接保护。
- 清理、两种卸载和替换运行目录前检查个人配置位置。临时 Git 仓库验证了预览、实际执行、审阅后改链接以及个人文件链接指向待删范围。冲突时停止，先移动仓库并更新链接。普通卸载移除已识别配置，`--keep-config` 保留，两者均保留外部个人仓库、未知配置和外部项目，移除专属下载。日常清理保留个人 Lazy、Mason 下载。
- Mac 基线 58 项。最终 Mac 和 Ubuntu 各通过 118 项，涵盖 `upgrade`、`upgrade-handoff`、`first-install`、`private-maintenance`、`clean`、`manager`、`editor-extensions`。跨版本测试使用真实 Neovim 0.13 和离线下载替身，覆盖新增功能、依赖和同名核心插件、退回兼容旧包、预览后篡改、中断、回滚、重试和清理。另用现有本地插件复验编辑器隔离。Ubuntu 第一次临时打包因 tar 参数位置遗漏源码，修正后完整通过。两边本地发布包构建和校验通过。未改 WASM，未下载正式新版本，未部署或发布。

## 第 4 阶段结果

- Manager 保留四页。Features 继续管理常用语言组件，Packages 继续选择和验证 Private 或 Shared。普通 Private 语言工具首次安装按 Mason 当前清单选版本，记录实际版本、收据及文件。修复按记录恢复，正常启动不更新。Tinymist 仍固定，本体不修改 Shared 软件。个人 tools.lua 可省略版本，也可要求具体版本。没有新增全局更新按钮。
- Maintenance 增加 Restore personal extensions。用户选择个人插件或语言工具后进入独立 Neovim，读取可信个人配置，跳过项目 .lazy.lua，复用原有审阅命令。安装完成用 `:qa` 返回。没有个人仓库的用户按模板初始化。已有仓库不会自动添加新文件或改键位。
- Settings 第四页 Workspace 可选 Ctrl+r、Ctrl+g、Ctrl+b、F8，默认 Ctrl+r。每个连接只绑定所选键，单次 F8 覆盖不写回。Space 与全局前缀菜单共用提示延迟，重启工作区生效。Editor 增加文件树跟随、隐藏文件和 Git 忽略项偏好，下次打开树时读取。修复了重新打开时旧选中项盖过当前文件的问题。新模板的上下键在普通和插入模式按显示行移动，计数及 j/k 保持原生。
- Mac 基线 223 项。最终 Mac Shared Neovim 与 Ubuntu Private Neovim 各通过 296 项，覆盖 settings、project-unit、manager、configuration、execution-plan、editor-extensions、private-records、private-maintenance、first-install、upgrade。期间更新了旧版本号和菜单行顺序的测试数据，Ubuntu 临时副本补齐 Git 提交后首次安装测试通过。版本选择使用本地测试源及离线模拟，未下载各平台最新语言包。
- Mac 隔离 Zellij 实测四种前缀、Esc、双击透传、未选按键释放、Bash 历史、Neovim 重做和插入寄存器、TermPDF 文字模式下调出菜单及分离、切换前缀重连、重连维持 250 ms、重启后 0 ms 和快速连按。模拟终端不响应颜色查询，测试使用 NVIM_NOTTYFAST，PDF 图像模式未验。一次模拟终端退出超时，已按测试路径核实并清理进程。最终无测试会话和临时文件保留。
- 本地发布包 build --local 和 verify 通过，确认不包含计划和进度文件。未改 WASM，未部署或发布。双客户端、完整图形预览、Manager 恢复入口到真实下载的全流程及双平台主机验收仍待后续验证。

## 第 3 阶段结果

- 首次创建个人目录时同时提供 `init.lua`、`plugins.lua`、`lazy-lock.json`、`tools.lua`。已有目录一律不补写，包括只有第 2 阶段入口的开发配置。需要时可自行从 `config/nvim/starter/` 选取后三个文件。下载在 XDG 数据目录下的 `renormterm/editor/{lazy,mason}`。详见[使用说明](docs/installation.md#plugins-and-language-tools)。
- 配对、补全、Git 行提示、Conform 和 nvim-lint 进入个人模板。安装器在没有个人目录时预备锁定副本，初次启动离线复制，之后本体清理可回收原副本。核心改用原生运行路径，交互 Lazy 看不到这些插件。个人插件、导入模块、依赖和可信项目声明在加载前检查冲突。一个冲突会停用本批插件，工作区和个人文件保留。恢复命令仅处理已声明且锁定的插件，失败保留原锁。直接使用 Lazy 更新会改个人锁。
- 普通语言服务从个人清单启动。默认的 `managed = true` 条目仍使用 Manager 已启用和验证的绑定，不随个人仓库迁移。个人版本条目使用独立 Mason，按声明检查前置程序、版本、收据和可执行文件链接。直接用 Mason 安装不自动加入清单。恢复须在编辑器里分别确认 `:EditorRestorePlugins` 和 `:EditorRestoreTools`。第 4 阶段已接入 Manager。个人 Lua 仍需信任，不提供任意发行版兼容或恶意代码隔离。
- 移除了主动读取外部工具设置的桥接，原生项目配置保留。Tinymist 继续由本体提供，关闭编辑支持时预览仍使用验证过的命令。新终端使用选中的 Python 环境。快捷键前缀、文件树和 Settings 偏好未改。
- Mac Shared、Ubuntu Private 均通过 `tests/user-config.sh`、`tests/editor-extensions.py` 6 组、`tests/markdownlint-config.sh`、`features-config.lua`、`preview-unit.lua`、`preview-live-paths.lua`、`sync-unit.lua`、`tinymist-lifecycle.lua` 和 `tests/tinymist-sync.py` 7 项。更新了已过期的配置测试，旧工具桥接和命令测试由现行执行计划及真实编辑器接入测试替代。Mac 通过 14 项 private-maintenance 和本地包 build、verify，Ubuntu 单跑新增的清理用例。Mac 首轮维护超时，Taplo 单独在沙箱内也崩溃，沙箱外隔离复测通过。Ubuntu 补入现有 Node.js 路径，终端测试改为等子进程退出再读取结果，两端均通过。
- 真实 Lazy 和 Mason 使用本地测试源，实际格式化使用 StyLua、Taplo、markdownlint-cli2。清单外的语言服务使用能实际连接缓冲区的测试程序，平台不支持与离线失败用受控样例验证。预览和双向跳转验证覆盖模拟窗格、坐标、客户端和本地通信，未做完整图形界面验收。未在线下载全套工具、安装到日常环境、实测跨版本升级或发布。两端临时副本和本地制品已清理。

## 第 2 阶段结果

- 个人入口为 XDG 配置目录下的 `renormterm/editor/init.lua`。首次正常启动或主动打开配置时，仅创建不存在的目录并放入一份带注释的 `starter.lua` 副本。已有目录、链接、Git 文件和自行删除的条目均不补写。可用原生模块和 `after/ftplugin`。独立 Neovim 的白名单导入和旧解析器已移除。
- Settings → Editor 和 Manager → Overview 共用入口。工作区复用编辑器或文件选择器，独立打开使用经过执行计划绑定的 Neovim 和 `--clean`。语法错误和运行错误会提示文件路径，个人 Lua 出错前已执行的操作不会自动回滚。仅加载可信代码。
- Mac Shared 与校验过的 Private 0.13.0 通过 `bash tests/user-config.sh`，验证首次创建、修改、错误恢复、目录与文件保护、原生配置、配对、维护与浏览隔离。另过方向键、终端鼠标和真实 Neovim 远程打开。模拟终端首次未读完输出导致超时，持续读取后验证独立修复返回原页和退出。该实验替代了启动检查及客户端登记服务，完整部署下的多客户端交互留第 7 阶段。
- Mac 与 Ubuntu 均通过 Manager 36、Settings 38、configuration 25 项。Mac 另过 execution-plan 15 项。曾出现 Overview 首行变化及历史测试依赖旧 v2 配置的问题，已保留原页面结构并验证拒绝旧格式和现有执行计划的语言开关。首轮 Mac 下载超时，通过 Ubuntu 转取同一官方制品并匹配仓库 SHA-256。
- Ubuntu 系统 Neovim 0.11.6 低于项目要求，改用已有 Private 0.13.0。默认 umask 002 暴露个人文件权限误判。修复后在 Mac 和 Ubuntu 验证私有目录中的普通文件可用，外部可写文件及不安全链接被拒绝，Ubuntu 个人配置套件通过。未修改系统软件。
- 本地发布包 build 和 verify 通过，确认新模板与加载模块入包，旧解析器和开发计划未入包。已验证测试失败与超时清理。两端临时副本、下载与本地包均已清理。未安装、合并或发布，未运行完整主机验收、跨版本升级及真实卸载。

## 第 1 阶段实测与后续选择

### 可以继续做

- `paths()` 管理的 `~/.config/renormterm/nvim` 在 Mac 确实链接到版本目录。`nvim_env()` 使用 `NVIM_APPNAME=renormterm/nvim`。保留这个入口。个人仓库选用 XDG 配置目录下的 `renormterm/editor/`，下载放 XDG 数据目录下的 `renormterm/editor/{lazy,mason}/`。这些路径只在临时环境中创建过。
- Mac 使用 Neovim 0.13.0 和本体锁定的 Lazy、Mason 副本。离线试验使用真实 mini.pairs 源码建立两次本地 Git 提交。普通启动未补装，显式安装后输入左括号得到一对括号。更新、按旧锁恢复、清理、重新安装均成功。个人 `lazy-lock.json` 只有 mini.pairs。最初直接复制的部分克隆缺少历史对象，达到 15 秒上限后改用完整的本地样例仓库。
- Mason 用本地测试源安装 StyLua 2.7.0 副本，实际将 `local x=1` 格式化为 `local x = 1`。更换测试包版本、卸载、恢复原版本均成功。两个包用的是同一可执行文件，未验证上游不同版本下载。命令链接和安装记录分别位于个人 `mason/bin/` 和 `mason/packages/stylua/`。保持 `PATH = "skip"`，样例按绝对路径调用，拒绝缺失、指到外部的链接和个人 Tinymist 冒名入口。本机 Tinymist 是 Shared。
- 对比试验前后文件内容和链接，真实运行目录、核心锁、独立 Neovim 配置、Neovim、StyLua 和 Tinymist 均未改变。实验副本最终内容也一致。未修改已安装应用。

### 需要保留的限制

- 只分开安装目录不够。直接及间接声明另一份 which-key.nvim 都会被 Lazy 合并到核心配置。默认更新还会重写内置 Lazy 的 `doc/tags`，内容相同也算写入。可行样例每进程只初始化一次 Lazy，核心以本地目录加载，个人管理列表禁用 Lazy 自身条目，关闭自动读取项目规格与包内规格。用锁定版本的 Lazy 规格解析器预检个人声明，发现冲突就拒绝该批。两种冲突都被拦住，重跑增删改和恢复时核心文件修改时间未变。
- 上述方案仍是实验。接入前要覆盖导入模块、别名和实际路径冲突，避免重复执行配置。不能保证任意 Lua 无副作用，也不自动兼容整套外部发行版。Lazy 内部接口变动时先重跑隔离用例。保留旧入口直到产品路径通过。个人 Mason 仅在编辑环境使用，核心 Mason 仍由独立维护进程管理。
- 已修复一个实际问题。原来在已信任的项目中启动维护会执行项目 `.lazy.lua`。现在安装与检查都跳过项目规格和个人入口，检查仍启动核心编辑器。临时环境实测 `editor_check()` 通过，普通启动仍读取已信任的项目规格。首次测试信任目录缺失、实际检查的临时运行目录权限不合要求，改用独立私有目录后通过。
- 清单建议采用个人原生插件声明和独立锁文件。语言工具使用个人仓库内显式清单，区分安装意图与 Mason 收据，界面临时安装不自动视为可恢复。Manager 与 Settings 在工作区复用 `renorm.files.open_file`，独立运行先展示可复制路径，打开入口留第 2 阶段验证。
- Settings 当前为 Ctrl+r，F8 仅追加。两个菜单默认延迟 250 ms。文件树不跟随、隐藏点文件、显示 Git 忽略项。由现有实现及定向测试核对，未做真实 PDF 键盘交互或延迟计时。

## 分支和验证记录

- 原依赖重构已快进合入 dev，末次提交为 `1902b68`。需要查旧规划时可用 `git show dbe3db0:plan.md`、`git show dbe3db0:stages.md` 和 `git show dbe3db0:progress.md`。无需重建旧分支。
- `53f34af` 之后的 `bd7bdda` 收录此前工作区的 12 个文件，涉及 Manager 导航、后台加载、依赖检查复用和工作区启动。它是本轮开发基线。不要把这些已有修改当作新重构的实现。
- 两平台各 221 项基线通过，无跳过。Ubuntu 前五组沿用同一源码基线的 186 项，本次经 SSH 补测 Settings。

| 命令 | Ubuntu | Mac |
| --- | --- | --- |
| `python3 -B tests/manager.py` | 35 通过 | 35 通过 |
| `python3 -B tests/execution-plan.py` | 15 通过 | 15 通过 |
| `python3 -B tests/project-unit.py` | 103 通过 | 103 通过 |
| `python3 -B tests/private-records.py` | 20 通过 | 20 通过 |
| `python3 -B tests/private-maintenance.py` | 13 通过 | 13 通过 |
| `python3 -B tests/settings.py` | 35 通过 | 35 通过 |

Ubuntu 沙箱限制了 /var/tmp 写入和本地套接字。Manager 和项目测试在沙箱外原样重跑通过。私有维护测试在沙箱内调用 Zellij 时达到 120 秒上限，沙箱外加 -v 重跑通过。已清理超时残留的两个临时目录。未运行完整主机验收、跨版本升级或真实部署。

Mac 首轮中 private-records 通过，其余受 Python 3.9、沙箱进程查询或套接字限制影响，private-maintenance 达到 150 秒上限。使用已有 Python 3.12 在沙箱外重跑受影响的五组通过。修复后另跑 execution-plan 15 项和 `bash tests/user-config.sh` 通过。

Mac 方向键、模拟预览启动与恢复、真实 Neovim 终端鼠标测试通过。终端测试最初停在回车提示，模拟终端无法回答颜色查询且测试指向不存在的执行计划。仅调整测试环境，原断言保留。未跑 Ubuntu 新改动、Private Neovim、真实下载、完整工作区验收或跨版本升级。实验目录与超时残留已清理。

## 阶段跟踪

| 阶段 | 状态 | 下次记录的证据 |
| --- | --- | --- |
| 1 基线与隔离 | 基线与样例完成 | 产品接入时复验冲突、核心写入及跨平台行为 |
| 2 个人配置 | 已完成 | 后续移交插件时复验模板、修改及错误恢复 |
| 3 插件和语言工具 | 已完成 | 换机恢复、升级冲突和实际下载 |
| 4 Manager 与 Settings | 已完成 | 跨版本保留偏好、双客户端及图形预览 |
| 5 升级机制与数据保护 | 已完成 | 旧版发起升级、失败恢复和卸载保护 |
| 6 个人配置修复与换机 | 已完成 | 中断重试、冲突处理、真实恢复结果和换机验证 |
| 7 验收、部署与试用 | 两端已部署，试用中 | 收集日常使用反馈并按影响范围回归 |
| 8 合并 | 等待试用确认 | 试用稳定后再合并 dev |

每次交接更新当前阶段和下一步，附实现提交、测试结果、未验证项及临时资源。详细目标只维护在 plan.md。
