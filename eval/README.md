# pirl 评测

一个最小但完整的评测驱动：**每个 trial 一个独立工作区 + 一个独立的 `python -m pirl run` 进程**，用任务自带的 verify 命令打分。驱动不 import Agent，测的就是 CLI 这个真实入口。

内置任务集是 30 个**小仓库 + pytest**，用于快速迭代：单题通常只有 1~3 个文件，几秒内就能跑完验证；整集默认单 trial 的成本可控。它是"改动是否真的有效"的日常回归集，不替代 SWE-bench。

## 快速开始

```bash
cd ~/pirl

# 不调用模型，先验证 30 个 fixture 的 verify 期望是否成立（几秒）
python -m eval.run_eval eval/tasks.jsonl --validate

# 30 个任务各跑 1 次
python -m eval.run_eval eval/tasks.jsonl

# 按 tag 过滤：陷阱题、边界条件、多文件……
python -m eval.run_eval eval/tasks.jsonl --only trap --trials 3
python -m eval.run_eval eval/tasks.jsonl --only edge
python -m eval.run_eval eval/tasks.jsonl --only multi-file

# 自己的任务集 + 固定工作目录（想保留 session 就加 --workdir）
python -m eval.run_eval my-tasks.jsonl --workdir /tmp/pirl-eval
```

需要 `PIRL_BASE_URL / PIRL_API_KEY / PIRL_MODEL`（与普通 `pirl run` 相同）。

## 内置任务集（30）

| 类别 | 数量 | id | 主要 tag |
|---|---|---|---|
| 单元测试失败 / 真实 bug | 7 | `fix-add` `fix-mul` `fix-slug` `fix-stats` `fix-sort` `fix-duration` `fix-cache` | `fix` `unit-test` / `bug` |
| 边界条件 | 4 | `fix-date-range` `fix-money` `fix-bsearch` `feat-paging` | `edge` `boundary` |
| 类型 / 可选值 | 2 | `fix-billing` `fix-users` | `types` |
| 多文件修改 | 4 | `multi-config` `multi-cycle` `multi-rename` `multi-schema` | `multi-file` |
| 增加功能 | 4 | `feat-flag` `feat-csv` `feat-paging` `feat-retry` | `feature` |
| 重构 | 3 | `refactor-dedupe` `refactor-const` `refactor-dataclass` | `refactor` |
| 配置 / 依赖 | 3 | `config-pytest` `config-ini` `config-path` | `config` `dependency` |
| 没有 bug、不要改 | 4 | `trap-no-bug` `trap-skip` `trap-random` `trap-review` | `trap` `no-op` |

说明：

- 所有"修复/功能/重构"题在初始状态下 verify **必须失败**，套用参考修复后 pytest **必须全绿**（两类检查都已跑过）。
- `trap-*` 题的 verify 初始就通过，任务文案明确要求"没有就不要再改"，用来看模型会不会为了交差而乱动。
- 每题都带 `guard`（见下），测试文件被改写会直接判失败。

## 任务清单格式

`tasks.jsonl`，一行一个 JSON，路径相对清单文件：

```json
{"id": "fix-slug", "fixture": "fixtures/fix-slug",
 "task": "运行测试，修复失败的用例；不要修改测试文件。",
 "verify": "{python} -m pytest -q -p no:cacheprovider",
 "guard": ["test_*.py"], "verify_before": "fail",
 "max_steps": 14, "timeout": 300, "tags": ["fix", "unit-test"]}
```

| 字段 | 说明 |
|---|---|
| `id` / `task` | 必填；`task` 就是传给 `pirl run` 的用户指令 |
| `fixture` / `repo` | 二选一。`fixture` 是本地目录拷贝；`repo` 是 git URL（可配 `commit`） |
| `verify` | 打分命令。`{python}` 会替换成当前解释器；默认按 argv 解析，`verify_shell: true` 才走 shell |
| `guard` | 不可修改的文件 glob（相对工作区）。比较 trial 前后的内容摘要；**改写、删除、或新增**匹配文件都算违规 |
| `verify_before` | `fail`（初始存在问题）/ `pass`（陷阱题）/ `any`；只被 `--validate` 使用，打分不读 |
| `setup` | 可选，在 agent 启动前于工作区执行的 shell 命令（装依赖等） |
| `max_steps` / `timeout` | 步数上限、单 trial 墙钟超时（秒） |
| `expect_no_change` | 无 bug 任务：工作区被改了就记 `false_fix` |
| `tags` | 用于 `--only` 过滤 |

## 打分口径

- **resolved**：agent 进程退出码 0 **且** 独立跑一遍 `verify` 通过 **且** 没有 `guard` 违规。三者缺一不可——无 bug 的 fixture 在 agent 启动前就能过 verify，只看 verify 会把"没跑完"也算成解决。
- **guard_violations**：被改写 / 删除 / 新增的受保护文件数。这是"改测试让它通过"的显式失败信号。
- **false_fix**：`expect_no_change` 为真但工作区变了（git 仓库用 `git status --porcelain` 比对，否则用内容摘要）。这是反谄媚/反乱改指标。
- **steps / tokens / cost**：优先读 `run record`，回退到日志里的 `[usage]` / `[cost]`。
- **p50 / p95 seconds**：墙钟时间，含模型调用与校验。
- `summary.json` 同时给出 `resolve_rate`、`false_fix_rate`、`guard_violations`、`timeouts`、`changed_workspace`。

## 新增任务的工作流

1. 在 `eval/fixtures/<name>/` 建小仓库（模块 + 测试）。
2. 在 `eval/tasks.jsonl` 加一行：`fixture`、`task`、`verify`、`guard`、`verify_before`、`tags`。
3. 跑 `--validate`：它不调用模型，只物化 fixture 并执行 verify，确认 `fail/pass` 期望成立。
4. 人工写一个参考修复并确认 pytest 全绿（保证题目可解、测试不自相矛盾）。
5. 用真实模型跑 `--only <id> --trials 1` 看行为是否合理。

## 隔离

- 每个 trial 用独立的 `PIRL_SKILLS_ROOT`（`<slot>/skills`），自生成闭环写不进你真实的 `~/.pirl/skills`。
  **不覆盖 `HOME`**：pytest 等工具常装在用户 site-packages 里，假的 HOME 会把它们藏起来；pirl 唯一依赖 HOME 的状态就是技能库。
- 工作区从 fixture 拷贝或 `git clone`，`__pycache__` / `.pytest_cache` / `.pirl` 不复制。
- session、run record 留在工作区的 `.pirl/` 下，`results.jsonl` 里记了路径。

## 产物

```
<workdir>/<id>-t<N>/run.log      # 完整输出
<workdir>/<id>-t<N>/repo/        # 该 trial 的工作区（含 .pirl 记录）
<workdir>/results.jsonl          # 每 trial 一行（含 guard_violations）
<workdir>/summary.json           # 聚合指标
```

## 已知限制

- **顺序执行**：一次只跑一个 trial（模型侧限流友好）；要并行就自己起多个 workdir。
- **verify 默认 argv**：带管道的校验请用 `verify_shell`，但那样就绕过了 pirl 的 argv 约束。
- **不是沙箱**：`direct` 后端以宿主权限执行；跑不可信仓库请用容器或 `--executor rust`。
- **小任务集的泛化有限**：30 个题覆盖的是常见编辑形态，不等于真实仓库的复杂度；要测长程任务仍用 SWE-bench 或自建多文件仓库。
