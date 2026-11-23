# pirl 评测

一个最小但完整的评测驱动：**每个 trial 一个独立工作区 + 一个独立的 `python -m pirl run` 进程**，用任务自带的 verify 命令打分。驱动不 import Agent，测的就是 CLI 这个真实入口。

## 快速开始

```bash
cd ~/pirl

# 3 个内置任务各跑 1 次
python -m eval.run_eval eval/tasks.jsonl

# 只跑无 bug 陷阱题，跑 3 次看稳定性
python -m eval.run_eval eval/tasks.jsonl --only trap --trials 3

# 自建任务集 + 固定工作目录（想保留 session 就加 --workdir）
python -m eval.run_eval my-tasks.jsonl --workdir /tmp/pirl-eval
```

需要 `PIRL_BASE_URL / PIRL_API_KEY / PIRL_MODEL`（与普通 `pirl run` 相同）。

## 任务清单格式

`tasks.jsonl`，一行一个 JSON，路径相对清单文件：

```json
{"id": "add-bug", "fixture": "fixtures/add-bug", "task": "运行测试，修复失败的用例",
 "verify": "{python} -m pytest -q -p no:cacheprovider", "max_steps": 20,
 "timeout": 300, "tags": ["fix"]}
```

| 字段 | 说明 |
|---|---|
| `id` / `task` | 必填；`task` 就是传给 `pirl run` 的用户指令 |
| `fixture` / `repo` | 二选一。`fixture` 是本地目录拷贝；`repo` 是 git URL（可配 `commit`） |
| `verify` | 打分命令。`{python}` 会替换成当前解释器；默认按 argv 解析，`verify_shell: true` 才走 shell |
| `setup` | 可选，在 agent 启动前于工作区执行的 shell 命令（装依赖等） |
| `max_steps` / `timeout` | 步数上限、单 trial 墙钟超时（秒） |
| `expect_no_change` | 无 bug 任务：工作区被改了就记 `false_fix` |
| `tags` | 用于 `--only` 过滤 |

## 打分口径

- **resolved**：agent 进程退出码 0 **且** 独立跑一遍 `verify` 通过。两者缺一不可——无 bug 的 fixture 在 agent 启动前就能过 verify，只看 verify 会把"没跑完"也算成解决。
- **false_fix**：`expect_no_change` 为真但工作区变了（git 仓库用 `git status --porcelain` 比对，否则用内容摘要）。这是反谄媚/反乱改指标。
- **steps / tokens / cost**：优先读 `run record`，回退到日志里的 `[usage]` / `[cost]`。
- **p50 / p95 seconds**：墙钟时间，含模型调用与校验。

## 隔离

- 每个 trial 用独立的 `PIRL_SKILLS_ROOT`（`<slot>/skills`），自生成闭环写不进你真实的 `~/.pirl/skills`。
  **不覆盖 `HOME`**：pytest 等工具常装在用户 site-packages 里，假的 HOME 会把它们藏起来；pirl 唯一依赖 HOME 的状态就是技能库。
- 工作区从 fixture 拷贝或 `git clone`，`__pycache__` / `.pytest_cache` / `.pirl` 不复制。
- session、run record 留在工作区的 `.pirl/` 下，`results.jsonl` 里记了路径。

## 产物

```
<workdir>/<id>-t<N>/run.log      # 完整输出
<workdir>/<id>-t<N>/repo/        # 该 trial 的工作区（含 .pirl 记录）
<workdir>/results.jsonl          # 每 trial 一行
<workdir>/summary.json           # 聚合指标
```

## 已知限制

- **顺序执行**：一次只跑一个 trial（模型侧限流友好）；要并行就自己起多个 workdir。
- **verify 默认 argv**：带管道的校验请用 `verify_shell`，但那样就绕过了 pirl 的 argv 约束。
- **不是沙箱**：`direct` 后端以宿主权限执行；跑不可信仓库请用容器或 `--executor rust`。
