# pirl

**一个会自己写技能、自己出题考试、再决定要不要留下的 Python 编程 agent。**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-PyYAML-4B8BBE)
![Tests](https://img.shields.io/badge/tests-454%20passed-brightgreen)

pirl 在你的仓库里工作：读代码、改文件、执行命令，用任何 OpenAI 兼容接口的模型驱动。
和常见 coding agent 不同的是，pirl 把 **skill 当作一等公民**——技能就是一个带
`SKILL.md` 的目录，按需加载进上下文；在此之上它实现了 **自生成闭环**：任务失败后，
agent 会把这次失败提炼成一个新技能提案，先做安全审计与冒烟测试，再交给一套模型
看不到的独立用例库打分，合格的才进入候选池，最终由人决定是否激活。

> 个人研究与工程实验项目：Python 3.10+，运行时依赖只有 PyYAML。接口仍在演进，
> 不承诺生产级稳定性。

## 特性

- **技能即目录**：`SKILL.md` + 可选 `scripts/`、`references/`、`assets/`；system prompt
  只放 `name + description + location`，正文按需读取（渐进式披露）。
- **自生成闭环**：失败触发 → 提案 → 安全审计 → 冒烟 → 独立用例 + 旧版本回归 →
  candidate → 人工激活；生成器无法给自己打分。
- **长会话不漂移**：append-only JSONL 会话日志 + 三层上下文压缩，已发送消息的字节
  前缀保持稳定，prompt cache 才能真正命中。
- **默认沙箱**：bubblewrap 下根文件系统只读、仅工作区可写、网络默认关闭；没有
  bwrap 时拒绝执行，而不是静默降级。
- **可审计、可恢复**：请求与工具调用全部留痕并脱敏，崩溃只丢尾部半条记录；
  技能版本有字节快照和 SHA-256 pin，可回滚。
- **零框架依赖**：LLM 客户端（urllib + SSE）、gitignore 匹配器、终端渲染都是自己
  实现的，加上 PyYAML 就是全部依赖。

## 快速开始

要求：Python ≥ 3.10、git；推荐安装 bubblewrap。模型侧需要任意 OpenAI 兼容的
`/chat/completions` 接口。

```bash
git clone https://github.com/Blancaice/pirl.git
cd pirl

# 推荐 uv（仓库带 uv.lock）
uv sync --group dev

# 或者用 venv + pip
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt

export PIRL_BASE_URL=https://api.deepseek.com/v1
export PIRL_API_KEY=sk-...
export PIRL_MODEL=deepseek-chat
```

不想每次导出环境变量，可以写 `.env`（已被 `.gitignore` 忽略）：`pirl` 启动时会依次
查找当前目录 → `--cwd` 指定目录 → 仓库根的 `.env`，已导出的变量优先。

```bash
# 一次性任务
python -m pirl run "修复 tests/ 里失败的用例" --cwd /path/to/repo

# 交互模式：cwd 就是工作区
python -m pirl chat --cwd /path/to/repo
```

可选：装一个启动器，之后在任何仓库里直接敲 `pirl`（无参数等于 `pirl chat`）：

```bash
install -m 755 scripts/pirl ~/.local/bin/pirl
cd ~/your-repo && pirl
```

启动器用 `PIRL_HOME` 定位仓库位置（默认 `~/pirl`）。

## 用法

### 命令行

```bash
# 技能（Part A）
python -m pirl scan <dir>                  # 发现目录下的 skill
python -m pirl prompt <dir>                # 渲染 <available_skills> 块
python -m pirl expand <dir> pdf-tools convert a.pdf   # 展开 /skill:name args

# 技能库（Part B）
python -m pirl init [ROOT]                 # 初始化 store，默认 ~/.pirl/skills
python -m pirl ls [ROOT] --status active   # 查看注册表
python -m pirl activate <name> --reason "..."          # 人工激活
python -m pirl retire <name> --reason "..."            # 退役
python -m pirl verify <dir>                # 跑提案自带的冒烟样例
python -m pirl verify <dir> --independent  # 审计 + 独立用例 + 旧版本回归
python -m pirl audit <dir>                 # 只做静态安全审计
python -m pirl cases ls <name>             # 查看评测方用例库
python -m pirl cases add <name> --from <file> --author <you>
python -m pirl versions <name>             # 版本快照与当前 pin
python -m pirl rollback <name> [--to-version N] [--reason "..."]

# 会话与记录
python -m pirl chat --cwd <dir>            # 交互模式
python -m pirl run "<task>" --cwd <dir>    # 单次任务
python -m pirl runs --cwd <dir>            # 列出历史 run
python -m pirl show <run_id> --cwd <dir>   # 打印完整 run record（已脱敏）
python -m pirl search <query> --cwd <dir>  # 检索历史
python -m pirl fork <src> <dst> --from <entry_id>   # 从旧节点复制出新会话链
python -m pirl restore <run_id> --cwd <dir>         # 回滚到某次 run 前的 git 快照
python -m pirl gc --cwd <dir> [--apply]    # 报告/清理对象库孤儿 blob
```

### run 的常用开关

```bash
python -m pirl run "fix the failing test" --cwd /path/to/repo \
  --verify "python -m pytest -q" \
  --max-total-tokens 200000 \
  --max-runtime-seconds 900 \
  --max-cost-usd 0.50

# 只看不改：关闭执行（模型仍可读、搜、改文件）
python -m pirl run "review this module" --cwd . --no-bash

# 探索型任务放宽停滞守卫（默认 3，纯只读探索是其 2 倍）
python -m pirl run "investigate the flaky test" --cwd . --no-progress-limit 8
```

`--max-steps` 默认 20，设为 0 关闭上限。另有总 token、运行时间、工具调用数、费用和
停滞检测作为运行边界。

### 交互模式

在 `pirl>` 提示符下逐轮对话，Agent 与 session 在轮之间复用；Ctrl-C 取消当前轮而
不退出。内置命令：`/help` `/skills` `/cwd` `/new` `/exit`。

- **思考**以灰色斜体 `⋯` 行实时输出，**动作**是青色 `⏺ bash {...}`，**结果**是
  `⎿ ✓/✗` 一行，答复正文走 markdown 渲染；非 TTY 或 `NO_COLOR=1` 时退化为纯文本。
- `--session <path>` 续跑已有会话，`--no-bash` 关闭执行。
- 和 `run` 共用系统提示、技能库、工具与守卫，但不含自生成闭环——聊天不会往候选池
  里写技能。

## 技能

一个技能就是一个目录，入口是 `SKILL.md`：

```markdown
---
name: pdf-tools
description: Extract text and tables from PDF files. Use when asked to read or summarise a PDF.
---

# PDF tools

把文本或表格从 PDF 里抽出来时使用本技能，具体命令见 `scripts/`。
```

- `name`：`[a-z0-9-]+`，≤64 字符，不能有头尾 `-` 或连续 `--`。
- `description`：必填，≤1024 字符；它是模型唯一能看到的技能说明，写清“何时用”。
- `disable-model-invocation: true`：不进入 system prompt，只能通过 `/skill:name`
  手动触发。

发现规则：含 `SKILL.md` 的目录就是技能根，不再向下钻；尊重
`.gitignore/.ignore/.fdignore`，跳过点目录与 `__pycache__`、`.venv`、`.git`、
`node_modules`；同名技能先到先得。默认扫描 `~/.pirl/skills/active`，`run`/`chat`
还会扫描项目内的 `<cwd>/.pirl/skills`（按名去重）。

## 自生成闭环

```
失败 run ──▶ 触发（失败签名累计 ≥3，或同一非只读操作重复 3 次）
         ──▶ 提案（SKILL.md + scripts/ + tests/）
         ──▶ 安全审计 ──▶ 冒烟验证 ──▶ 独立用例库 + 旧版本回归
         ──▶ candidate ──人工激活──▶ active ──退化/闲置──▶ retired
                              └─未通过──▶ failed/
```

关键点在于**谁来评分**：

| 阶段 | 谁来做 | 作用 |
|---|---|---|
| 安全审计 | 本地静态扫描 | 拦截指令劫持、破坏性命令、下载后执行、凭据外泄、隐藏 Unicode |
| 冒烟测试 | 提案自带的 `tests/` | 只证明“技能和自己的样例一致” |
| 独立评测 | 评测方维护的 `evaluator/<name>/` | 至少 5 条与提案样例不重叠的用例，生成器写不进去 |
| 回归 | 当前 pin 版本的快照 | 新版本不能弄坏旧版本已经通过的用例 |
| 激活 | 人 | `candidate → active` 没有自动通道 |

评测方出题的典型流程：

```bash
# 1) 你/CI 写验收用例，生成器看不到这个目录
cat > /tmp/upper.jsonl <<'EOF'
{"input": "abc\n", "expected": "ABC\n"}
{"input": "Mix 123\n", "expected": "MIX 123\n"}
EOF
python -m pirl cases add upper --from /tmp/upper.jsonl --author "$USER"

# 2) 跑任务：只有独立用例与旧版本回归都过，提案才进 candidate
python -m pirl run "fix the failing tests" --cwd /path/to/repo

# 3) 人工审核，必要时回滚
python -m pirl ls
python -m pirl versions upper
python -m pirl rollback upper --reason "v2 regressed"
```

## 架构

```
pirl/
├── frontmatter.py        # SKILL.md frontmatter 解析
├── ignore.py             # gitignore 风格匹配器
├── prompt.py             # 渐进式披露 <available_skills>
├── commands.py           # /skill:name args 展开
├── plugins/
│   ├── skills.py         # Skill 模型 + 发现 + 校验
│   ├── self_generation.py# 自生成闭环
│   ├── skill_learning.py # 失败签名累积与阈值触发
│   ├── compaction.py     # 切点 / token 计数 / 结构化摘要
│   ├── memory.py         # 跨 run 记忆
│   ├── git_safety.py     # git snapshot / restore
│   └── hooks.py          # 效用统计 / 自生成适配器
├── lifecycle.py          # 生命周期 + 注册表 + 版本快照/pin/rollback
├── proposal.py           # 触发源 + 提案结构 + 冒烟验证门
├── skill_audit.py        # 执行前静态审计 + 内容 digest
├── skill_eval.py         # 独立用例库 / 重叠剔除 / 回归门
├── generate.py           # 模型输出 → Proposal
├── llm.py                # 零依赖 OpenAI 兼容客户端（urllib + SSE）
├── tools.py              # 文件/搜索工具 + bash + 路径与执行策略
├── agent.py              # turn loop + 完成协议 + 上下文视图
├── harness.py            # TaskHarness：snapshot + memory + RunRecord
├── session.py            # append-only JSONL journal + projection
├── context.py            # 派生模型视图 + compaction 决策
├── sandbox.py            # bubblewrap 沙箱
├── execution.py          # Executor 协议 + 审批/策略包装
├── cli.py                # CLI
└── ...
eval/                     # 评测驱动与任务集
tests/                    # pytest 测试（454 个用例）
scripts/                  # 启动器
```

一次 `run` 的循环：

```
task → snapshot → 系统提示（persona/rules/memory/skills）
     → 模型 ⇄ 工具（read/write/patch/search/bash）
     → finish(success?) → verifier 门 → 自生成闭环 → run record
```

系统提示是有序 section 拼接，新内容只追加、从不改写 persona；工具执行、步骤开始、
`finish` 都是结构化事件，渲染层与循环解耦。

更多实现细节（会话日志格式、压缩策略、前缀稳定性、锁与恢复、沙箱边界）见
[docs/architecture.md](docs/architecture.md)。

## 执行与沙箱

模型只调用一个执行工具 `bash`；执行后端由 `--executor` 决定：

| 后端 | 行为 |
|---|---|
| `auto`（默认） | 有 bubblewrap 就用沙箱；没有就拒绝执行 |
| `sandbox` | 强制要求 bwrap，缺失直接退出 |
| `direct` | 宿主权限执行，需显式选择 |
| `none` | 禁止执行 |
| 插件名 | 通过 entry point 加载第三方执行器 |

bwrap 后端下：`/` 只读挂载，**只有 workspace 可写**；私有 `/tmp` 每个工作区一份；
独立 mount/PID namespace，超时一并清理；**网络默认关闭**，只有
`PIRL_SANDBOX_NETWORK=1` 才开启。技能目录按需只读挂载，所以 `bash cat` 仍能读到
技能正文。

注意：命令文本上的执行策略只是防手滑的词法护栏，真正的写入边界来自内核挂载。
`--executor direct` 没有隔离，只建议在一次性容器或受信任仓库里用。

## 配置

| 变量 | 作用 |
|---|---|
| `PIRL_BASE_URL` / `PIRL_API_KEY` / `PIRL_MODEL` | 模型端点、密钥、模型名（必需） |
| `PIRL_SKILLS_ROOT` | 技能 store 根目录（默认 `~/.pirl/skills`） |
| `PIRL_SKILL_MIN_CASES` | 晋升所需的最少独立用例数（默认 5） |
| `PIRL_SKILL_FAILURE_THRESHOLD` | 失败签名达到多少次触发提案（默认 3，最小 2） |
| `PIRL_CONTEXT_BUDGET` / `PIRL_CONTEXT_WINDOW` / `PIRL_KEEP_RECENT_TOKENS` | 压缩触发点 / 真实窗口 / 保留尾部 token |
| `PIRL_SUMMARIZER_MODEL` / `PIRL_REQUEST_TIMEOUT` | 摘要模型覆盖 / 请求超时秒数 |
| `PIRL_COST_INPUT_PER_1K` / `PIRL_COST_OUTPUT_PER_1K` / `PIRL_COST_CACHE_HIT_PER_1K` | 费用估算单价（USD / 1k tokens） |
| `PIRL_SANDBOX_NETWORK=1` | 允许沙箱内网络（默认断网） |
| `PIRL_ALLOW_LOCAL_HTTP=1` | 仅评测用：允许探测 localhost 的 oracle |
| `PIRL_HOME` | 启动器定位仓库（默认 `~/pirl`） |

## 评测

`eval/run_eval.py` 是一个不 import Agent 的评测驱动：每个 trial 一个独立工作区 +
一个独立的 `python -m pirl run` 进程，用任务自带的 verify 命令打分，测的是 CLI 这
个真实入口。

```bash
python -m eval.run_eval eval/tasks.jsonl --validate    # 不调模型，先校验 fixture
python -m eval.run_eval eval/tasks.jsonl               # 30 个基础题
python -m eval.run_eval eval/tasks-hard.jsonl          # 6 个多文件 hard 题
python -m eval.run_eval eval/tasks-vague.jsonl         # 3 个黑盒 oracle 题
```

打分不只看退出码：`resolved` 要求 verify 通过 **且** 隐藏 checks 全过 **且**
没有改动 `guard` 保护的文件；`false_fix` 统计反谄媚指标（该不改的任务有没有被改），
`guard_violations` 记录“改测试让它通过”的行为。每行还记录 steps、tokens、成本与墙钟
时间，汇总给出 resolve rate 和 p50/p95。

SWE-bench 走官方口径：`python -m eval.swebench` 产出 predictions，再交给官方 harness
打分（需要 Docker）。在一个 10 题的 SWE-bench Lite 子集上，官方 harness 报告
`completed=10, resolved=7`；这是人工选的小子集，不能代表完整 Verified 榜单的能力。

另外还有两层零 token 自检：

```bash
python -m eval.selfcheck       # 12 项，覆盖 finish 门、守卫、路径隔离、取消、预算、压缩、resume
python -m eval.skillevolve     # 14 个带标签提案，测门禁的 false-accept / 误杀
```

评测集的安装、任务格式和已知限制见 [eval/README.md](eval/README.md)。

## 开发

```bash
uv run python -m pytest -q     # 454 passed
python -m eval.selfcheck       # 零 token 自检
```

代码风格：标准库优先，新增依赖需要说明理由；公共 API 从 `pirl/__init__.py` 导出；
改动 agent 循环或工具边界时请同时补 `tests/` 与 `eval/selfcheck` 的覆盖。

## 文档

- [docs/architecture.md](docs/architecture.md)：运行时、会话日志、压缩、沙箱的内部实现
- [skill-system-selfgen-design.md](skill-system-selfgen-design.md)：技能系统与自生成闭环的设计清单
- [eval/README.md](eval/README.md)：评测驱动、任务集与 SWE-bench 流程

## 致谢

技能系统的磁盘格式、发现规则和渐进式披露语义参考了
[pi](https://github.com/earendil-works/pi) 的设计；自生成闭环、独立评测与运行时
是本项目在此基础上做的扩展。
