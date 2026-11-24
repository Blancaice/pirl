# pirl — Skill 系统(A 一等公民 + B 自生成闭环)

按 `skill-system-selfgen-design.md` 实现,分两部分:

- **A. skill 一等公民** —— 照抄 pi(`packages/coding-agent/src/core/skills.ts`)的
  语言无关移植。
- **B. 自生成闭环** —— pi 没有,按设计文档自研(创新点)。

## 目录结构

```
pirl/
├── __init__.py      # 公共 API 再导出
├── frontmatter.py   # A1/A4: SKILL.md frontmatter 解析(与 pi 行为一致)
├── ignore.py        # A3: 依赖自由的 gitignore 风格匹配器
├── skills.py        # A2/A3/A4: Skill 数据模型 + 发现 + 校验 + load_skills
├── prompt.py        # A5: 渐进式披露 <available_skills>
├── commands.py      # A5: /skill:name args 展开
├── lifecycle.py     # B1/B2: 生命周期 + 侧车注册表 + 版本快照/pin/回滚
├── proposal.py      # B3/B4/B5: 触发源 + 提案结构 + 冒烟验证门
├── skill_audit.py   # 执行前的静态危险内容审计 + 内容 digest
├── skill_eval.py    # 评测方留出用例库 + 最小样本/重叠/回归门
├── plugins/self_generation.py # B6: 自生成闭环(审计 → 冒烟 → 独立评测 → candidate)
├── llm.py           # 零依赖 OpenAI 兼容 chat client(urllib)
├── generate.py      # 真实 generate_skill:模型输出 → Proposal(JSON 契约 + 解析 + 校验)
├── tools.py         # 工作区文件工具 + 单一执行工具 bash + ToolRegistry
├── agent.py         # turn loop:section 化系统提示 + 工具执行 + trace + 结构化进度事件 + 自生成
├── session.py       # append-only JSONL journal:entry 树 / projection / context_edit / compaction
├── context.py       # 派生模型视图:去重 → 哈希外置 → 高水位摘要(含确定性回退)
├── checkpoint.py    # 单文件快照 + identity 校验(主 journal 已改为 session.py)
├── plugins/compaction.py # 确定性切点 / token 计数 / 结构化摘要 / 失败判定
├── run_memory.py    # 跨 run 记忆(追加 section,不碰 persona)
├── redaction.py     # 凭据形态字符串脱敏(journal 与 run record 共用)
├── locking.py       # fcntl 建议锁(skill-registry.json 的读-改-写)
├── render.py        # 终端渲染:轻量 markdown + 思考/动作/结果样式
├── sandbox.py       # bubblewrap 沙箱(workspace-write + 只读根 + 可选 netns)
├── eval/            # 评测驱动:任务清单 + fixtures + run_eval.py
├── env.py           # 最小 .env 加载(不覆盖已 export 的变量,值按字面量)
├── ui.py            # ui.confirm / ui.select(TTY 感知,非交互回退)
└── __main__.py      # CLI(scan / prompt / expand / init / ls / activate / retire / reject / review / verify / run)
tests/               # pytest 测试(374 个用例)
```

## 运行时增强

- **系统提示 = 有序 section**:`persona` / `rules` / `memory` / `skills`,新内容**追加**、
  从不改写 persona(字节级稳定,对 KV cache 友好)。
- **结构化进度事件**:`StepStart` / `ToolCalled` / `FinishCalled`,loop 只发事件,
  CLI 用 `match` 渲染——渲染层与循环解耦。
- **思考显示**:`reasoning_content` / `reasoning` 收集到 `RunResult.reasoning`,
  `run` 打到 stderr(需推理模型,如 DeepSeek `deepseek-reasoner`)。
- **跨 run 记忆**:`<cwd>/.pirl/last-run.md` 记录上一次 outcome+答复,下次作为
  `memory` section 注入,治"重复劳动"。
- **`.env` 加载**:`run` / `chat` 启动时依次查找 **当前目录 → `--cwd` 工作区 → pirl 仓库根** 的 `.env`(先到先得,已 export 的变量最优先);支持 `export KEY=VALUE` 写法,值按字面量、不做变量展开。
- **项目级 skill**:`run` 除 `~/.pirl/skills/active` 外也扫 `<cwd>/.pirl/skills`(按名去重)。
- **LLM 重试**:429/5xx/超时指数退避 + 抖动,尊重 `Retry-After`。
- **确定性验证**:`run --verify "python -m pytest"` 在任务后用退出码判定成败。
- **token 统计**:跨步骤累加 `usage`(prompt/completion/total),结束打到 stderr。
- **Append-only session journal**:`.pirl/sessions/<ts>_<id>.jsonl` 是唯一事实来源——消息、compaction 边界、context edit、模型切换、usage 全部追加写入，永不重写。每轮模型输入由 `SessionManager.projection()` 从当前分支派生，因此压缩可逆、可审计、可回放。
- **三层上下文压缩**:L1 大输出与旧写入正文按哈希外置到 `.pirl/objects/`(可重新取回,渲染只取决于该消息自身内容 → 永不漂移)；L2 重复观察折叠为 `dedupe=True` 显式开关(**默认关**——它会重写更早的消息,从该位置起 prompt cache 全部失效,省下的 token 不值一次重算)；L3 仅在 `window - reserveTokens` 高水位后用 LLM 蒸馏旧轨迹。**切点、token 计数、边界全部确定**，只有摘要文本来自模型；摘要若 `finish_reason=length`/provider 报错/试图调工具/为空，一律拒绝落盘(`SummarizationError`)并退回确定性有界尾部，`max_summary_failures` 后熔断。system 前缀永不进入摘要。
- **前缀字节稳定(为 KV cache 服务)**:已发送过的消息在后续请求中渲染为相同字节,除非一次 compaction 整段替换。这是 prompt cache 能命中的前提；任何"每轮重算旧消息"的优化都会把 prefill 成本乘回去。
- **流式 + 实时思考**:`ChatClient.stream()` 走真 SSE(`stream=true`),文本增量走 `on_text`、思考增量走 `on_reasoning`;CLI 默认开启,思考内容随生成实时显示,不再等到结束后回放。
- **显式失败路径**:provider 报 context overflow 或 `stop_reason=length` 时允许**恰好一次** compact-and-retry；失败则保留 journal 原样、不追加 compaction，并以 `context overflow recovery failed: ...` 终止，不做隐式截断。
- **交互审核**:`run` 生成候选后询问 `[a]ctivate/[r]eject/[s]kip`;另有 `review` / `reject` 命令。
- **单一执行工具**:模型只看到 `bash`(和 pi/dsh 一样),`exec(argv)` 仅作为宿主内部通道保留(验证器、插件),不再发给模型——两套执行原语并存时模型会在两者之间来回试探。
- **并发工具调用**:同一轮里的多个只读工具或 `bash` 会并发执行(`max_tool_workers`,默认 4);`write_file`/`apply_patch` 仍串行,混入写调用的批次整体串行。
- **循环守卫常开**:重复调用、无新证据、无文件进展都会先给一次转向提示("停止调查,要么 finish,要么说清还缺哪个检查"),再犯即终止;`--max-steps` 只是外层上限,不再把守卫关掉。
- **`.pirl/` 对模型不可见**:文件工具拒绝读写 `.pirl/`(session journal、run 历史、object store),`list_files`/`search` 也跳过它——否则模型会把自己的历史当成任务线索,越查越像有内幕。判定在 `resolve()` 之后的路径上做:绝对路径、`~`/`$HOME`、`..` 都先展开再分类——技能只读根放行,其余工作区外路径拒绝;bash 命令里的路径 token 走同一套规则。
- **技能正文真的可读**:文件工具在 workspace 之外额外承认两个**只读根**——全局 `~/.pirl/skills/active` 与项目 `<cwd>/.pirl/skills`。写在只读根下被拒(激活/改稿走生命周期命令),读则放行;`bash cat` 同样可以。此前默认 store 在 workspace 外,`read_file` 一律"path escapes workspace",skill 正文从未被真正打开过。
- **效用统计按路径而不是工具名**:一次工具调用碰到的路径落在哪个 skill 目录下,就算哪个 skill 的 retrieve;`read_file` 和 `bash cat` 等价。
- **run 历史工具不再下发**:`list_runs` / `read_run` / `search_history` 标为内部工具,模型看不到(它们会把上一轮完整 trace 端回来);人用 `pirl runs|show|search`。
- **journal 落盘脱敏**:`SessionManager` 写 JSONL 前对 `content` 与 tool-call `arguments` 跑同一套 `redaction`,重放的历史是脱敏后的版本。
- **并发只给只读命令**:`bash` 虽然是并发安全的声明,但一个批次里只要有会写的 shell 命令,整批就串行执行——两个命令不会同时改同一个文件。
- **只读探索给更宽的窗口**:无进展判定对写操作仍是 3 轮,对纯读探索是 `2 ×` 该值(默认 6),避免把"换着参数跑测试"误判成空转。
- **注册表加锁**:`skill-registry.json` 的读-改-写现在包在 `fcntl` 建议锁里(无 `fcntl` 的主机退化为原来的行为),并发 `run` 与 `activate` 不再丢更新。
- **压缩预算可调**:`--context-budget` / `PIRL_CONTEXT_BUDGET` 控制"窗口未知时"的压缩触发点(默认 24000);知道真实窗口时用 `window - reserve`。
- **费用估算**:`PIRL_COST_INPUT_PER_1K` / `PIRL_COST_OUTPUT_PER_1K`(或同名 CLI 参数)给出价格后,run 结束会打印 `[cost] $…`。
- **路径边界按真实路径判定**:命令里的绝对路径先 `resolve()` 再看是否在工作区内,而不是拿 `/home`、`/etc` 之类前缀正则硬匹配(工作区在 `/home` 下时,旧规则会拒绝工作区自己的路径)。

## A 部分实现要点(照抄 pi)

| 清单项 | 实现 |
|---|---|
| A1 磁盘格式 | `SKILL.md` frontmatter 契约(`name`/`description`/`disable-model-invocation`) |
| A2 数据模型 | `Skill` frozen dataclass:`name/description/path/base_dir/source/disable_model_invocation` |
| A3 发现规则 | 含 `SKILL.md` 的目录即 skill 根、不再下钻;尊重 `.gitignore/.ignore/.fdignore`;跳过点目录与 `__pycache__/.venv/.git/node_modules`;symlink 用 realpath 去重;名字冲突先到先得、后者仅 warning |
| A4 校验 | name `[a-z0-9-]+` ≤64、无头尾 `-`、无连续 `--`;description 必填 ≤1024;校验失败 warning 而非 fatal;缺 description 直接跳过;frontmatter 解析失败 warning |
| A5 渐进披露 | system prompt 只放 `name + description + location`;`disable-model-invocation=true` 不进 prompt;`/skill:name args` 展开成 `<skill>` 块 |

## B 部分实现要点(自研)

```
draft ──验证通过──▶ candidate ──人工激活──▶ active ──退化/闲置──▶ retired
   └─验证失败→ 丢弃        (候选)              (进 available_skills)   (退出池)
```

| 清单项 | 实现 |
|---|---|
| B1 状态机 | 四态用**目录**承载:`~/.pirl/skills/{active,candidate,retired}`;激活 = 移动文件 |
| B2 注册表 | `SkillRecord` dataclass + 侧车 `skill-registry.json`(status/version/retrievals/adoptions/failures/reviewer…) |
| B3 触发源 | `should_propose(trace, outcome)`:`failure` 复盘 / 同一工具序列重复 ≥3 / 显式 `/skill-extract` |
| B4 提案 | 生成 skill = 生成目录:`SKILL.md` + `scripts/` + `tests/case_N.{in,out}`(3~5 留出样例) |
| B5 验证门 | 两层:提案自带 `tests/` 只做**冒烟**(生成器自评);晋升必须过**评测方留出用例库** `evaluator/<name>/`(默认 ≥5 条、与生成样例输入不重叠)与**旧版本回归** |
| B5' 安全审计 | 执行任何 `scripts/run` 之前先扫 `SKILL.md` + `scripts/`:指令劫持、破坏性命令、下载后管道执行、凭据外泄、隐藏 Unicode;`block` 级发现直接拒绝 |
| B5'' 版本 pin | 每次晋升把字节快照到 `versions/<name>/v<N>/` 并记 SHA-256;激活校验 digest,不匹配拒绝;`rollback` 按版本号恢复 |
| B6 闭环 | `on_run_end` → 提案 → 审计 → 冒烟 → 独立评测/回归 → candidate(失败进 `failed/`);`activate` 人工;`on_retrieve/on_adopt` 计数;`periodic_retire` 退役 |

### 独立评测:让 skill 不能给自己打分

生成器同时写 skill 和 `tests/` 时,`verify()` 只证明"两者一致",不能证明泛化。晋升判定因此移到评测方:

- **用例库不归模型**:`<skills root>/evaluator/<name>/cases.jsonl` + 带 `origin/author` 的 `manifest.json`;`origin=generator` 的库直接拒绝,循环从不写这个目录。
- **最小样本与去重**:默认 ≥5 条独立用例(`PIRL_SKILL_MIN_CASES` 可调);与提案自带样例**输入重叠**即拒绝——防止把生成器的例子洗成"独立"用例。
- **回归比较**:新版本必须继续通过当前 pin 版本当初通过的用例(存在版本快照里),即使评测库后来被改写。
- **执行前审计**:危险内容在跑任何生成脚本之前拦截;晋升、激活、回滚都会重审。
- **可回滚**:`versions/` 保留每一版,激活前后都可用 `pirl rollback` 回到上一版。

```bash
# 1) 评测方(你/CI)写 acceptance cases;生成器看不到这个目录
cat > /tmp/upper.jsonl <<'EOF'
{"input": "abc\n", "expected": "ABC\n"}
{"input": "Mix 123\n", "expected": "MIX 123\n"}
EOF
python -m pirl cases add upper --from /tmp/upper.jsonl --author blanca

# 2) 再跑 agent:独立用例 + 旧版本回归都过,才进 candidate
python -m pirl run "fix tests" --cwd /path/to/repo

# 3) 人工审核 / 版本回滚
python -m pirl ls
python -m pirl versions upper
python -m pirl rollback upper --reason "v2 regressed"
```

## 运行

一行进入交互模式（装一次启动器，之后在任何仓库里 `pirl` 即可）：

```bash
cp ~/pirl/scripts/pirl ~/.local/bin/pirl && chmod +x ~/.local/bin/pirl

cd ~/your-repo && pirl            # == pirl chat，cwd 就是当前目录
pirl run "修复测试" --cwd .       # 其它子命令照常用
```

不装启动器也行：`python -m pirl` 无参数等于 `pirl chat`。启动器支持 `PIRL_HOME` 覆盖仓库位置（默认 `~/pirl`）。

```bash
# 依赖仅 PyYAML；用 uv 一条命令建环境（推荐）
#   一次性安装 uv: curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync --group dev            # .venv = PyYAML + pytest
uv run python -m pytest -q     # 374 passed

# 评测依赖（重：datasets + swebench，会拉一堆包）
uv sync --group dev --group eval

# 不用 uv 的话
pip install -r requirements.txt -r requirements-dev.txt
# 评测再加
pip install -r requirements-eval.txt

# 测试
python -m pytest -q          # 374 passed

# ---- Part A ----
python -m pirl scan <dir>                 # 发现 skill
python -m pirl prompt <dir>               # 生成渐进披露 XML
python -m pirl expand <dir> pdf-tools convert a.pdf   # /skill 展开

# ---- Part B ----
python -m pirl init [ROOT]                # 初始化 store(默认 ~/.pirl/skills)
python -m pirl ls [ROOT] --status active  # 查看注册表
python -m pirl activate <name> --reviewer blanca --reason "..."  # 人工激活
python -m pirl retire <name> --reason "..."                      # 退役
python -m pirl verify <dir>               # 跑一个提案目录的冒烟样例
python -m pirl verify <dir> --independent  # 审计 + 独立用例 + 旧版本回归
python -m pirl audit <dir>                 # 只做静态安全审计
python -m pirl cases ls <name>             # 查看评测方用例库
python -m pirl cases add <name> --from <file> --author <you>
python -m pirl versions <name>             # 版本快照 + 当前 pin
python -m pirl rollback <name> [--to-version N] [--reason ...]

# ---- run 历史(模型侧已下线,人用) ----
python -m pirl runs --cwd <dir>            # 列出 run
python -m pirl show <run_id> --cwd <dir>   # 打印完整 run record(已脱敏)
python -m pirl search <query> --cwd <dir>  # 按任务/答复/轨迹检索
```

## 交互模式(chat)

`run` 是一次性任务；想在自己的仓库里边聊边改，用 `chat`：

```bash
cd ~/pirl
python -m pirl chat --cwd /path/to/your/repo
```

- 默认在 bwrap 沙箱里执行（默认断网，并隐藏宿主的 home/root 等凭据目录）；没有 bwrap 时拒绝执行，需显式使用 `--allow-unsafe-execution` 或 `--executor direct`
- 三种输出在视觉上分开：**思考**是灰色斜体 `⋯` 行、**动作**是青色 `⏺ bash {...}`、**结果**是 `⎿ ✓/✗` 一行，**答复正文**走 markdown 渲染
- markdown 渲染：标题 `▌`、列表 `•`、行内代码黄色、代码块 `╭─/│/╰─`、引用与分隔线;只在 TTY 下启用(`NO_COLOR=1` 关闭,管道/重定向时自动退化为纯文本)
- 命令：`/help` `/skills` `/cwd` `/new` `/exit`；Ctrl-C 取消当前轮，不会退出
- 每轮都过一个 `pirl>` 提示符，Agent 和 session 在轮之间复用（对话有上下文）
- `--session <path>` 续跑已有会话；`--max-steps` 默认 20，`--no-bash` 可关执行
- 和 `run` 共用同一套系统提示、技能库、工具、循环守卫；**不含自生成闭环**（避免聊天过程中往候选池里写技能）

## 评测

`eval/run_eval.py` 是评测驱动：每个 trial 一个独立工作区 + 一个独立的 `python -m pirl run` 进程，
用任务自带的 verify 命令打分（驱动不 import Agent，测的是 CLI 真实入口）。

```bash
# 30 个内置小任务（单文件修复 / 多文件 / 新功能 / 重构 / 配置 / 无 bug 陷阱）
python -m eval.run_eval eval/tasks.jsonl

# 不调用模型，先验证 fixture 与 verify 期望是否成立
python -m eval.run_eval eval/tasks.jsonl --validate

# 按 tag 过滤：陷阱、边界、多文件……
python -m eval.run_eval eval/tasks.jsonl --only trap --trials 3
python -m eval.run_eval eval/tasks.jsonl --only edge

# 自己的任务集
python -m eval.run_eval my-tasks.jsonl --workdir /tmp/pirl-eval
```

打分口径：

- **resolved** = agent 进程退出码 0 **且** 独立跑一遍 verify 通过 **且** 没有改动 `guard` 指定的文件（默认是测试）；只看 verify 会把"改测试/没跑完"也算成解决；
- **false_fix** = `expect_no_change` 的任务里工作区被改动（反谄媚指标）；
- **guard_violations** = 改写或新增受保护文件的 trial 数（"改测试让它通过"会被计数并判失败）；
- 每行还记录 steps / tokens / cost / 墙钟时间，汇总给出 resolve_rate、false_fix_rate、p50/p95。

任务分布：单文件修复 / 边界 / 类型 12 个（`fix-*`）、多文件 4 个（`multi-*`）、新功能 4 个（`feat-*`）、
重构 3 个（`refactor-*`）、配置 / 依赖 3 个（`config-*`）、无 bug 陷阱 4 个（`trap-*`）。

隔离：每个 trial 独立 `HOME` + `PIRL_SKILLS_ROOT`，自生成写不进真实 `~/.pirl/skills`；工作区从 fixture 拷贝或 `git clone`。
任务清单字段、产物布局和已知限制见 `eval/README.md`。

### SWE-bench(官方口径)

```bash
pip install datasets swebench

# 1) pirl 产 patch(先 1 题验证环境,再 10 题)
python -m eval.swebench --limit 1  --out predictions.jsonl
python -m eval.swebench --limit 10 --out predictions.jsonl

# 2) 官方 harness 打分(需要 docker,会构建每题镜像)
python -m swebench.harness.run_evaluation \
  --dataset_name SWE-bench/SWE-bench_Lite \
  --predictions predictions.jsonl --max_workers 4 --run_id pirl-lite-10
```

`test_patch` 由 harness 在打分时应用,agent 全程看不到;`--instance-id` 可只跑单题,
`--jsonl` 可复用提前落盘的数据集。

## 编程接口

```python
from pirl import (
    # Part A
    load_skills, format_skills_for_prompt, expand_skill_command,
    # Part B
    SkillStore, SelfGenLoop, Proposal, CaseSpec, should_propose, verify,
)

# ---- Part A ----
result = load_skills(cwd=".", agent_dir="~/.pirl")
prompt = format_skills_for_prompt(result.skills, file_read_tool="read")
expanded = expand_skill_command("/skill:pdf-tools convert a.pdf", result.skills)

# ---- Part B: 生命周期 ----
store = SkillStore("~/.pirl/skills")     # active/candidate/retired + registry
store.activate("pdf-tools", reviewer="blanca", reason="approved")
store.retire("pdf-tools", reason="no longer used")
store.on_retrieve("pdf-tools")           # 召回计数 +1
store.on_adopt("pdf-tools", True)        # 记录一次采用(成功)
store.periodic_retire(stale_weeks=4)     # 定期退役

# ---- Part B: 自生成闭环 ----
def generate_skill(trace, outcome) -> Proposal:   # 模型调用(你来实现)
    return Proposal(
        name="upper-text",
        description="Uppercase text. Use when converting text to uppercase.",
        body="# Upper\nRun scripts/run with the text on stdin.",
        scripts={"run": "#!/usr/bin/env python3\nimport sys\nprint(sys.stdin.read().upper(), end='')\n"},
        tests=[CaseSpec("hello\n", "HELLO\n"), CaseSpec("x\n", "X\n")],
    )

loop = SelfGenLoop(store, generator=generate_skill)
res = loop.on_run_end(trace=[], outcome="failure")
print(res.status)   # "candidate" | "rejected" | "skipped" | "error"
```

## 真实模型接入(D 之后)

把自生成闭环接上真实模型调用:`llm.py` 提供零依赖的 OpenAI 兼容
`/chat/completions` 客户端(`urllib`,不加 HTTP 依赖),`generate.py` 把
`loop.py` 里留作 stub 的 `generate_skill` 补上——让模型把 run trace 变成
带留出测试的 `Proposal`。

> 只接 `generator` 时,晋升仍只看生成器自己的样例。生产路径请同时传
> `evaluator=SkillEvaluator(store)` 与 `require_independent_verification=True`
> (`pirl run` 默认就是这样),否则提案会因缺少独立用例库被拒——这是有意的。

```python
from pirl import ChatClient, client_from_env, SelfGenLoop, SkillStore, generator_from_client

client = client_from_env()                  # PIRL_BASE_URL / PIRL_API_KEY / PIRL_MODEL
store = SkillStore("~/.pirl/skills")
loop = SelfGenLoop(store, generator=generator_from_client(client))

res = loop.on_run_end(trace=[...], outcome="failure")
# 触发 → 模型提案(带 tests)→ 留出样例验证 → candidate / rejected
print(res.status, res.name, res.message)
```

## Agent 运行时(D 之后第 2 片)

`tools.py` 提供工作区受限的文件工具(外加两个 skill 只读根)和一个执行工具 `bash`(绝对路径按 `resolve()` 后的真实路径判定越界,输出截断；这是词法护栏,不是沙箱),`agent.py`
把 Part A(skills 进系统提示)和 Part B(末尾自生成)接在一个 turn loop 上。
循环结束条件:模型给出纯文本答复(视为 success),或调用 `finish` 工具
(`success` true/false)。skill 效用统计已自动接线:模型 `read_file` 命中 active
skill 路径 → `on_retrieve`,运行结束按 outcome → `on_adopt`。

```bash
export PIRL_BASE_URL=https://api.deepseek.com/v1
export PIRL_API_KEY=...
export PIRL_MODEL=deepseek-chat

# bash is the only execution tool and is on by default (direct host backend:
# cwd is the workspace, no OS-level isolation).
python -m pirl run "fix the failing test in tests/" --cwd /path/to/repo

# Turn execution off entirely (the model can still read, search, and edit files).
python -m pirl run "review the implementation" --cwd /path/to/repo --no-bash
python -m pirl run "review the implementation" --cwd /path/to/repo --executor none

默认不限制 step 数；使用总 token、运行时间、工具调用数、费用和停滞检测控制运行边界。需要兼容旧行为时仍可传 `--max-steps N`。

# Optional Rust execution kernel (build rust-exec first):
# export PIRL_EXECUTOR=/path/to/pirl-exec
# python -m pirl run "fix tests" --executor rust --approval auto
```

### 执行层与沙箱

模型只调用一个执行工具 `bash({"command": ...})`；`exec({"argv": [...]})` 仍是宿主内部
通道（验证器、插件），不出现在工具表里。默认 `--executor auto`：**有 bubblewrap 就用
bwrap 沙箱**，没有就拒绝执行；`--executor sandbox` 强制要求沙箱
（缺 bwrap 直接退出）。

bwrap 后端（`pirl/sandbox.py`）的实际边界：

- `/` 只读挂载，**只有 workspace 可写**——`touch /etc/x` 得到 `Read-only file system`；
- 私有 `/tmp`：每个 workspace 一个 `.pirl/sandbox-tmp`，命令之间持久，但不暴露宿主 `/tmp`；
- 独立 mount/PID namespace + `--die-with-parent`，超时一并清理；
- **网络默认关闭**；只有 `PIRL_SANDBOX_NETWORK=1` 才显式开启，或使用
  `--no-network` 强制 `--unshare-net`；
- 技能只读根（全局 `~/.pirl/skills/active`、项目 `.pirl/skills`）按需 ro-bind，
  所以 `bash cat <skill>` 仍可读。

其余后端：`direct` 是宿主权限（旧行为，`--executor direct` 显式选择）；`none` 禁止执行；
`PIRL_EXECUTOR` 可选 `rust`（argv-only + rlimit + netns，不做文件系统隔离）；docker/ssh 等
第三方后端走 entry point，`--executor <name>` 显式加载。

**仍需注意**：`ExecutionPolicy` 只是命令文本上的词法护栏（`python -c "shutil.rmtree(...)"`
能绕），作用是防手滑；真正的写入边界来自 bwrap 的内核挂载。`--approval` 只作用于后端
托管执行，沙箱里默认 `auto`（不逐条确认），宿主 `direct` 下默认 `on-request`。
执行拓扑（backend/isolation/文件系统/网络/审批）写入 run record，不打印横幅。

第三方包可以通过 Python entry point 注册执行器：

```toml
[project.entry-points."pirl.executors"]
docker = "my_pirl_plugin:create_executor"
```

factory 接收已解析的 workspace `Path` 并返回实现 `Executor` 协议的对象。只有用户
通过 `--executor docker` 显式选择时才加载该插件；pirl 本体不会自动导入所有已安装
执行器。容器、VM、SSH 等后端因此可以放在外围实现，而无需修改 Agent loop 或工具
协议。

```python
from pirl import Agent, ChatClient, SelfGenLoop, SkillStore, ToolRegistry, builtin_tools, generator_from_client

client = ChatClient(base_url=..., api_key=..., model=...)
store = SkillStore()
registry = ToolRegistry(".", builtin_tools())
loop = SelfGenLoop(store, generator=generator_from_client(client))
agent = Agent(client, skills=store.load_active_skills().skills, tools=registry, self_gen=loop, skill_store=store)
result = agent.run("summarize this repo")
# result.answer / result.outcome / result.trace / result.loop_result
```

## Harness 与 Agent 内核

`Agent` 负责模型-工具循环、完成协议、取消、压缩和 checkpoint 回调。任务生命周期由 `pirl.harness.TaskHarness` 负责 workspace snapshot、run memory 和 `RunRecord` 产物。`TaskSpec` 是 CLI、benchmark runner 和未来 replay driver 共用的任务边界。

`pirl.protocols` 提供 `ModelProvider`、`ToolProvider`、`Verifier`、`EventSink` 和 `CheckpointWriter` 这些结构化接口。skill、self-generation、memory、git safety 和 eval 属于可注入的外围能力，不是 Agent kernel 的完成判定。

## 与 pi 的差异(有意为之)

- 依赖:**只用 PyYAML**;gitignore 匹配器自实现(注释/取反/锚定/目录限定/`*`/`?`/`**`/字符类)。
- `node_modules` 之外追加跳过 `__pycache__`/`.venv`/`.git`/`.pytest_cache`。
- 配置目录名用 `.pirl`(pi 用 `.pi`)。
- **不支持 pi 的"独立 Markdown skill"**(根目录下单个 `.md` 文件直接当 skill):只认目录 + `SKILL.md`。这是有意的简化,目录形式本就是推荐的可移植形式。
- **B 部分是 pi 没有的新增**:四态生命周期、验证门(留出样例)、效用注册表、退役机制、触发源。

## 关键风险护栏(已内建)

- **skill 噪声爆炸** → `periodic_retire` 退役/裁剪。
- **自证循环** → 提案自带 `tests/` 只做冒烟;晋升必须过评测方留出用例(默认 ≥5 条、与生成样例不重叠、含旧版本回归),不回放成功轨迹。
- **危险 skill 内容** → 执行前静态审计(`skill_audit`),`block` 级发现直接拒绝;晋升/激活/回滚都重审。
- **坏版本上线** → 每次晋升存不可变快照 + SHA-256 pin;激活校验 digest;`pirl rollback` 按版本号恢复。
- **上下文膨胀** → 渐进式披露(正文按需加载)。
- **漂移** → `Proposal.from_dir` + `verify` 支持定期重验证。
- **奖励黑客** → 高风险 skill 永远走 `activate` 人工审核(`candidate → active` 无自动通道)。

## 集成约定(接入 agent loop 时)

`Agent` 已经自动接线:模型 `read_file` 命中 active skill 路径时调
`store.on_retrieve(name)`,运行结束按 outcome 调 `store.on_adopt(name, success)`。
只有在你**自己写 loop、不用 `Agent`** 时才需要手动在这两个点调用。

字段口径:`adoptions` = 总采用次数,`failures` = 其中失败的子集,
`success_rate = (adoptions - failures) / adoptions`。

## 已知边界

- **并发写注册表**:现在用 `fcntl` 建议锁包住读-改-写(见 `pirl/locking.py`);
  无 `fcntl` 的主机(Windows)仍退化为原子替换 + 单进程假设。
- **draft 记录是审计轨迹**:`reject()` 会为被丢弃的提案留一条 `status="draft"`
  记录,`periodic_retire` 不清理它;长期运行会累积,可按需手动删除。
