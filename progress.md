# 私有 Neovim 环境重构进度

## Mac 从这里接手

2026-12-27，Ubuntu 已整理开发基线和[实施计划](plan.md)。新分支仅增加计划与进度文件，尚未修改 Neovim 或移除任何 Manager 功能。下一步从计划第 1 阶段开始。

在 Mac 的 RenormTerm 仓库中先查看 `git status -sb`。若有本地修改或未推送的旧分支提交，先保留并核对，不要重置工作区。远端发布后，首次接手运行以下命令。

```bash
git fetch origin
git branch -r --contains bd7bdda
git switch --track origin/refactor/nvim-environment
git status -sb
git log -2 --oneline
git diff --name-only bd7bdda..HEAD
```

若本地已有同名分支，改用 `git switch refactor/nvim-environment` 和 `git merge --ff-only origin/refactor/nvim-environment`。分叉时先核对历史。首次交接时应只看到 `plan.md` 和 `progress.md` 两个新增文件。无需先合并本地 dev 或重新应用旧重构提交。以上仅同步源码，不会更新 Mac 上已安装的应用。

### 第一个工作单元

1. 先读 `AGENTS.md` 和 `plan.md`。报告 Mac 测试计划并运行下列五组基线，区分平台跳过和失败。不要在真实安装目录中试改个人配置。
2. 检查部署链接和维护启动路径。用隔离环境验证一款个人插件和一款普通语言工具，记录安装、启用、删除和重装分别写入哪些目录。验证核心锁文件、Tinymist 和外部 Neovim 未被修改。
3. 根据结果在此记录实际目录、清单维护办法和 Manager 配置入口的打开方式。先完成隔离验证，再移交编辑行为。当前 `~/.config/renormterm/nvim` 指向本体，不能作为个人仓库直接写入。

## 分支和验证记录

- 原依赖重构已快进合入 dev，末次提交为 `1902b68`。需要查旧规划时可用 `git show dbe3db0:plan.md`、`git show dbe3db0:stages.md` 和 `git show dbe3db0:progress.md`。无需重建旧分支。
- `53f34af` 之后的 `bd7bdda` 收录此前工作区的 12 个文件，涉及 Manager 导航、后台加载、依赖检查复用和工作区启动。它是本轮开发基线。不要把这些已有修改当作新重构的实现。
- 以下为 Ubuntu 对上述 12 个文件的定向回归，合计 186 项通过。Mac 尚未复验。

| 命令 | Ubuntu | Mac |
| --- | --- | --- |
| `python3 -B tests/manager.py` | 35 通过 | 待跑 |
| `python3 -B tests/execution-plan.py` | 15 通过 | 待跑 |
| `python3 -B tests/project-unit.py` | 103 通过 | 待跑 |
| `python3 -B tests/private-records.py` | 20 通过 | 待跑 |
| `python3 -B tests/private-maintenance.py` | 13 通过 | 待跑 |

Ubuntu 沙箱限制了 /var/tmp 写入和本地套接字。Manager 和项目测试在沙箱外原样重跑通过。私有维护测试在沙箱内调用 Zellij 时达到 120 秒上限，沙箱外加 -v 重跑通过。已清理超时残留的两个临时目录。未运行完整主机验收、跨版本升级或真实部署。

## 阶段跟踪

| 阶段 | 状态 | 下次记录的证据 |
| --- | --- | --- |
| 1 基线与隔离 | Ubuntu 定向基线完成，待 Mac 验证 | 平台差异、目录与工具隔离实测 |
| 2 个人配置 | 未开始 | 默认体验、配置修改及错误恢复 |
| 3 插件和语言工具 | 未开始 | 私有增删、实际启用、恢复与冲突处理 |
| 4 Manager 精简 | 未开始 | 删除范围、入口和维护行为 |
| 5 升级与卸载 | 未开始 | 跨版本模拟、回滚、清理和保留清单 |
| 6 收尾 | 未开始 | 文档、制品、双平台验收及遗留问题 |

每次交接更新当前阶段和下一步，附实现提交、测试结果、未验证项及临时资源。详细目标只维护在 plan.md。
