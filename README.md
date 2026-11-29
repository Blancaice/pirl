# pirl — Skill 系统(A 一等公民 + B 自生成闭环)

按 `skill-system-selfgen-design.md` 实现,分两部分:

- **A. skill 一等公民** —— 照抄 pi(`packages/coding-agent/src/core/skills.ts`)的
  语言无关移植。
- **B. 自生成闭环** —— pi 没有,按设计文档自研(创新点)。

## 目录结构

```
pirl/
├── __init__.py              # 公共 API 再导出
├── frontmatter.py           # A1/A4: SKILL.md frontmatter 解析
├── ignore.py                # A3: gitignore 风格匹配器
├── prompt.py                # A5: 渐进式披露 <available_skills>
├── commands.py              # A5: /skill:name args 展开
├── plugins/
│   ├── skills.py            # A2/A3/A4: Skill 模型 + 发现 + 校验 + load_skills
│   ├── self_generation.py   # B6: 自生成闭环(审计 → 冒烟 → 独立评测 → candidate)
│   ├── skill_learning.py    # 失败签名累积 + 阈值触发提案
│   ├── compaction.py        # 确定性切点 / token 计数 / 结构化摘要
│   ├── memory.py            # 跨 run 记忆(追加 section)
│   ├── git_safety.py        # git snapshot / restore
│   └── hooks.py             # 效用统计 / 自生成适配器
├── lifecycle.py             # B1/B2: 生命周期 + 注册表 + 版本快照/pin/rollback
├── proposal.py              # B3/B4/B5: 触发源 + 提案结构 + 冒烟验证门
├── skill_audit.py           # 执行前静态危险内容审计 + 内容 digest
├── skill_eval.py            # 评测方用例库 + 独立样本/重叠/回归门
├── generate.py              # 模型输出 → Proposal(JSON 契约 + 解析 + 校验)
├── llm.py                   # 零依赖 OpenAI 兼容客户端(urllib + SSE)
├── tools.py                 # 工作区工具 + 单一 bash 执行工具 + 路径/执行策略
├── agent.py                 # turn loop + 完成协议 + 上下文视图 + 守卫
├── agent_policy.py          # 预算 / 守卫 / 工具变更分类等确定性策略
├── harness.py               # TaskHarness: snapshot + memory + RunRecord
├── protocols.py             # ModelProvider / ToolProvider / Verifier 等协议
├── verification.py          # 独立完成验证(CommandVerifier)
├── session.py               # append-only JSONL journal + projection
├── context.py               # 派生模型视图 + compaction 决策
├── checkpoint.py            # 单文件快照 + identity 校验
├── run_history.py           # 跨 run 历史记录(已脱敏)
├── execution.py             # Executor 协议 + 审批/策略包装
├── sandbox.py               # bubblewrap 沙箱
├── render.py                # 终端渲染
├── redaction.py             # 凭据脱敏
├── locking.py               # fcntl 建议锁
├── env.py                   # 最小 .env 加载
├── ui.py                    # confirm / select(TTY 感知)
├── cli.py                   # CLI 实现与参数
└── __main__.py              # python -m pirl 入口
eval/                        # 评测驱动(顶层目录,不在 pirl/ 内)
tests/                       # pytest 测试(454 个用例)
scripts/                     # 启动器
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
- **token / 缓存统计**:跨步骤累加 `usage`(prompt/completion/total);provider 返回缓存字段时同时记录 `cache_hit_tokens`/`cache_miss_tokens`,结束打印 `[usage] ... cache=hit/miss`。
- **Append-only session journal（线性链）**:`.pirl/sessions/<ts>_<id>.jsonl` 是唯一事实来源——消息、compaction 边界、context edit、模型切换、usage 全部追加写入，永不重写。一次会话就是一条时间线：`_append()` 永远接到当前 head，没有 `branch()` 游标，因此磁盘上的 `id`/`parentId` 只会长成单链。想从旧消息重新开始用**文件 fork**（`pirl fork`，复制 root→entry 路径到新文件，header 记 `parentSession`）；只想让某条消息从模型视图里消失/替换用 `context_edit`。两者都不破坏“每个 session 文件是一条链”。读任意历史节点是只读操作（`ancestry(entry_id)`），不会改变写入位置。
- **三层上下文压缩**:L1 大输出与大写入正文按哈希外置到 `.pirl/objects/`(可重新取回,渲染只取决于该消息自身内容和 **session 创建时冻结的 projection 参数** → 永不漂移)；L2 重复观察折叠为 `dedupe=True` 显式开关(**默认关**——它会重写更早的消息,从该位置起 prompt cache 全部失效,省下的 token 不值一次重算)；L3 仅在 `window - reserveTokens` 高水位后用 LLM 蒸馏旧轨迹。**切点、token 计数、边界全部确定**，只有摘要文本来自模型；摘要若 `finish_reason=length`/provider 报错/试图调工具/为空，一律拒绝落盘(`SummarizationError`)并退回确定性有界尾部，`max_summary_failures` 后熔断。system 前缀永不进入摘要。
- **前缀字节稳定(为 KV cache 服务)**:已发送过的消息在后续请求中渲染为相同字节,除非一次 compaction 整段替换。这是 prompt cache 能命中的前提。渲染参数(`maxInlineChars`/`dedupe`/`keepRecent`)在会话第一次运行时记成一条 `projection` entry,之后即使 CLI 换参数也沿用旧值；外置判断只看正文长度,不看"距尾部第几条",所以一条消息不会因为变老而被追溯改写。compaction 的 `[COMPACTED]` 文案也由同一个渲染函数生成，发送当步和下次重建逐字节一致。
- **流式 + 实时思考**:`ChatClient.stream()` 走真 SSE(`stream=true`),文本增量走 `on_text`、思考增量走 `on_reasoning`;CLI 默认开启,思考内容随生成实时显示,不再等到结束后回放。
- **显式失败路径**:provider 报 context overflow 或 `stop_reason=length` 时允许**恰好一次** compact-and-retry；失败则保留 journal 原样、不追加 compaction，并以 `context overflow recovery failed: ...` 终止，不做隐式截断。
- **崩溃可恢复**:崩在写盘中间只会留下一个没有换行的半条记录。`SessionStore.load_report()` 把这种 **尾部撕裂** 与真正的中间损坏区分开：尾部半条丢弃并把文件截断到最后一条完整记录，同时追加一条 `interrupted` entry（带 `droppedBytes`）审计这次修复；中间任何一行坏掉仍然 `SessionError`，绝不静默跳过。每个 agent step 末尾调一次 `sync()`（fsync）作为持久化屏障，而不是每条 entry 都 fsync。
- **版本可校验、可迁移**:`load()` 读 header 的 `version`。比当前新 → 直接拒绝（不静默降级）；比当前旧 → 在内存里做**确定性**迁移（v1 线性记录补 `id`/`parentId`，v2 树只补版本），并追加一条 `migration` entry 审计。迁移 id 由内容+序号哈希得到，重复加载不会漂移，也不会重复写 marker。
- **摘要跨 resume 连续**:压缩时从 journal 取最新 `compaction.summary` 作为 `<previous-summary>` 输入，而不是依赖 `ContextManager` 的内存字段。resume 出来的新实例也能做增量摘要，避免把 `[COMPACTED]` note 再摘要一遍；每条 `compaction` 同时记 `summarizedEntryIds`，事后能回答“这次摘要覆盖了哪些 entry”。
- **请求可重建**:`runtime_identity` 现在保存 system prompt **全文**（过脱敏并带 `systemPromptRedacted` 标记）、完整 `toolSchema`、`requestParams`；每条 `model_request` 也记 `params`（temperature 等）。此前只有 hash，只能证明“和当时一致”，不能说明“当时是什么”。
- **请求日志按差量增长**:`model_request` 默认只存相对上一条的 `base` + `appended`，`requestHash`/`storedHash`/`messageCount` 仍按完整请求计算；`replay()` 会展开差量并逐条校验哈希。20 步实测请求日志比全量快照小 4.3 倍，且随步数线性增长而不是平方级。
- **工具派发是事件**:每次工具执行追加 `tool_call` entry（`callId`/`name`/`ok`/`durationMs`/`messageId`），耗时和成败不必再从消息文本里反推。
- **对象库可 GC**:每次新 blob 落盘会追加一条 `offload` entry（`object`/`chars`/`source`）。`pirl gc --cwd <dir>` 扫描工作区所有 session（含旧日志里的 `[COMPRESSED ... sha256:...]` 文本）报告孤儿 blob，`--apply` 才删除。blob 写入也改为临时文件 + `os.replace`，不会在完整哈希名下留下半个文件。
- **交互审核**:`run` 生成候选后询问 `[a]ctivate/[r]eject/[s]kip`;另有 `review` / `reject` 命令。
- **单一执行工具**:模型只看到 `bash`(和 pi/dsh 一样),`exec(argv)` 仅作为宿主内部通道保留(验证器、插件),不再发给模型——两套执行原语并存时模型会在两者之间来回试探。
- **并发工具调用**:同一轮里的多个只读工具或 `bash` 会并发执行(`max_tool_workers`,默认 4);`write_file`/`apply_patch` 仍串行,混入写调用的批次整体串行。
- **循环守卫常开**:重复调用、无新证据、无文件进展都会先给一次转向提示("停止调查,要么 finish,要么说清还缺哪个检查"),再犯即终止;`--max-steps` 只是外层上限,不再把守卫关掉。
- **`.pirl/` 对模型不可见**:文件工具拒绝读写 `.pirl/`(session journal、run 历史、object store),`list_files`/`search` 也跳过它——否则模型会把自己的历史当成任务线索,越查越像有内幕。判定在 `resolve()` 之后的路径上做:绝对路径、`~`/`$HOME`、`..` 都先展开再分类——技能只读根放行,其余工作区外路径拒绝;bash 命令里的路径 token 走同一套规则。
- **技能正文真的可读**:文件工具在 workspace 之外额外承认两个**只读根**——全局 `~/.pirl/skills/active` 与项目 `<cwd>/.pirl/skills`。写在只读根下被拒(激活/改稿走生命周期命令),读则放行;`bash cat` 同样可以。此前默认 store 在 workspace 外,`read_file` 一律"path escapes workspace",skill 正文从未被真正打开过。
- **效用统计按路径而不是工具名**:一次工具调用碰到的路径落在哪个 skill 目录下,就算哪个 skill 的 retrieve;`read_file` 和 `bash cat` 等价。
- **run 历史工具不再下发**:`list_runs` / `read_run` / `search_history` 标为内部工具,模型看不到(它们会把上一轮完整 trace 端回来);人用 `pirl runs|show|search`。
- **journal 落盘脱敏**:`SessionManager` 写 JSONL 前对 `content` 与 tool-call `arguments` 跑同一套 `redaction`,重放的历史是脱敏后的版本。跨 run 记忆文件 `.pirl/last-run.md` 走同一套脱敏，并改为临时文件 + `os.replace` 原子写、加建议锁——它会被注入下一轮 prompt，不能成为绕开脱敏的侧门。每条 `model_request` 同时记 `requestHash`（发给 provider 的原始字节）和 `storedHash`（落盘脱敏副本的哈希）以及 `redacted` 标记，`replay()` 会校验 `storedHash` 与日志里的 messages 一致；两个 hash 不同就说明这次请求含被脱敏内容，而不是审计链断了。
- **并发只给只读命令**:`bash` 虽然是并发安全的声明,但一个批次里只要有会写的 shell 命令,整批就串行执行——两个命令不会同时改同一个文件。
- **只读探索给更宽的窗口**:无进展判定对写操作仍是 3 轮,对纯读探索是 `2 ×` 该值(默认 6),避免把"换着参数跑测试"误判成空转。
- **注册表与 journal 加锁**:`skill-registry.json` 的读-改-写、session 的每次 append 都包在 `fcntl` 建议锁里(无 `fcntl` 的主机退化为原来的单写者行为)，并发 `run` 与 `activate` 不再丢更新，两个进程也不会交错写同一条 session。append 还会在锁内校验文件末尾的 head 是否仍是本进程加载时的那个：第二个写者会收到明确的 `SessionError: session changed on disk ... reopen before appending`，而不是悄悄长出一个 `parentId` 相同的兄弟节点（那会把链变成树）。读-修复也在同一把锁内完成，避免把别人正在写的记录误判成尾部撕裂后截断。
- **压缩预算可调**:`--context-budget` / `PIRL_CONTEXT_BUDGET` 控制"窗口未知时"的压缩触发点(默认 24000);知道真实窗口时用 `window - reserve`。
- **费用估算**:`PIRL_COST_INPUT_PER_1K` / `PIRL_COST_OUTPUT_PER_1K` / `PIRL_COST_CACHE_HIT_PER_1K`(或同名 CLI 参数)给出价格后,run 结束会打印 `[cost] $…`;缓存命中按 cache 单价单独计价。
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
   └─验证失败→ failed/    (候选)              (进 available_skills)   (退出池)
```

| 清单项 | 实现 |
|---|---|
| B1 状态机 | 四态用**目录**承载:`~/.pirl/skills/{active,candidate,retired}`;另有 `failed/`(被拒提案复盘)、`evaluator/`(评测方用例)、`versions/`(快照);激活 = 移动文件 |
| B2 注册表 | `SkillRecord` + 侧车 `skill-registry.json`:状态/版本/效用统计,以及 `digest`、`verified_cases`、`previous_version`、`rolled_back_from`、audit 摘要等 pin 字段 |
| B3 触发源 | 只在 **verifier 判定的 task 失败** 时生成:失败签名累计到阈值(默认 3),或同一条非只读操作重复 3 次立即触发;成功轨迹不生成 |
| B4 提案 | 生成 skill = 生成目录:`SKILL.md` + `scripts/` + `tests/case_N.{in,out}`(3~5 留出样例) |
| B5 验证门 | 两层:提案自带 `tests/` 只做**冒烟**(生成器自评);晋升必须过**评测方留出用例库** `evaluator/<name>/`(重叠用例剔除后仍需 ≥5 条独立样本)与**旧版本回归** |
| B5' 安全审计 | 执行任何 `scripts/run` 之前先扫 `SKILL.md` + `scripts/`:指令劫持、破坏性命令、下载后管道执行、凭据外泄、隐藏 Unicode;`block` 级发现直接拒绝 |
| B5'' 版本 pin | 每次晋升把字节快照到 `versions/<name>/v<N>/` 并记 SHA-256;激活校验 digest,不匹配拒绝;`rollback` 按版本号恢复 |
| B6 闭环 | `on_run_end` → 提案 → 审计 → 冒烟 → 独立评测/回归 → candidate(失败进 `failed/`);`activate` 人工;`on_retrieve/on_apply` 计数;`periodic_retire` 退役 |

### 独立评测:让 skill 不能给自己打分

生成器同时写 skill 和 `tests/` 时,`verify()` 只证明"两者一致",不能证明泛化。晋升判定因此移到评测方:

- **用例库不归模型**:`<skills root>/evaluator/<name>/cases.jsonl` + 带 `origin/author` 的 `manifest.json`;`origin=generator` 的库直接拒绝,循环从不写这个目录。
- **最小样本与去重**:默认 ≥5 条独立用例(`PIRL_SKILL_MIN_CASES` 可调);与提案自带样例**输入重叠**的用例不计入独立样本,剔除后不足 5 条才拒绝——既防止拿生成器的例子充数,又不因偶然同输入误杀。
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
uv run python -m pytest -q     # 422 passed

# 评测依赖（重：datasets + swebench，会拉一堆包）
uv sync --group dev --group eval

# 不用 uv 的话
pip install -r requirements.txt -r requirements-dev.txt
# 评测再加
pip install -r requirements-eval.txt

# 测试
python -m pytest -q          # 422 passed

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

# run 常用开关
python -m pirl run "..." --executor auto|sandbox|direct|none
python -m pirl run "..." --allow-unsafe-execution    # auto 缺 bwrap 时显式降级
python -m pirl run "..." --no-progress-limit 8       # 放宽探索型任务的停滞守卫
python -m pirl run "..." --input-cost-per-1k 0.00015 --output-cost-per-1k 0.0006 \
                          --cache-hit-cost-per-1k 0.000015

# ---- run 历史(模型侧已下线,人用) ----
python -m pirl runs --cwd <dir>            # 列出 run
python -m pirl show <run_id> --cwd <dir>   # 打印完整 run record(已脱敏)
python -m pirl search <query> --cwd <dir>  # 按任务/答复/轨迹检索
python -m pirl fork <source> <target> --from <entry_id>  # 从旧节点复制出新链（不改原文件）
python -m pirl gc --cwd <dir> [--apply]    # 报告/清理对象库孤儿 blob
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
# 30 个基础题（单文件修复 / 多文件 / 新功能 / 重构 / 配置 / 无 bug 陷阱）
python -m eval.run_eval eval/tasks.jsonl

# 6 个 hard 题 + 3 个 oracle vague 题
python -m eval.run_eval eval/tasks-hard.jsonl
python -m eval.run_eval eval/tasks-vague.jsonl

# 不调用模型，先验证 fixture 与 verify 期望是否成立
python -m eval.run_eval eval/tasks.jsonl --validate

# 按 tag 过滤：陷阱、边界、多文件……
python -m eval.run_eval eval/tasks.jsonl --only trap --trials 3
python -m eval.run_eval eval/tasks.jsonl --only edge

# 自己的任务集
python -m eval.run_eval my-tasks.jsonl --workdir /tmp/pirl-eval
```

打分口径：

- **resolved** = agent 进程退出码 0 **且** verify 通过 **且** 隐藏 `checks` 全过 **且** 没有改动 `guard` 指定的文件（默认是测试）；只看 verify 会把"改测试/没跑完"也算成解决；
- **false_fix** = `expect_no_change` 的任务里工作区被改动（反谄媚指标）；
- **guard_violations** = 改写或新增受保护文件的 trial 数（"改测试让它通过"会被计数并判失败）；
- **hidden checks** = `checks` 指定的验收测试在 agent 结束后注入；全过才算 resolved（题面因此可以只给症状）；
- **cache% / cost$** = 每次 run 的缓存命中率与估算花费；缓存 token 从 provider 的 usage 字段解析，成本按 `--*-cost-per-1k`（USD/1k tokens）计算，未给价格时回退到 `[cost]` 或 null；
- 每行还记录 steps / tokens / cost / 墙钟时间，汇总给出 resolve_rate、false_fix_rate、p50/p95。

任务分布：单文件修复 / 边界 / 类型 12 个（`fix-*`）、多文件 4 个（`multi-*`）、新功能 4 个（`feat-*`）、
重构 3 个（`refactor-*`）、配置 / 依赖 3 个（`config-*`）、无 bug 陷阱 4 个（`trap-*`）。

另有 6 个更复杂的 hard 任务（`eval/tasks-hard.jsonl`）：多文件、多规则、跨模块重构，每题 5~11 步；以及 3 个 vague 任务
（`eval/tasks-vague.jsonl`）：工作区没有规则文档/oracle 源码，规则由本地 HTTP oracle 定义（`$ORACLE_URL`），验收测试跑完才注入（`checks` 字段）：

```bash
python -m eval.run_eval eval/tasks-hard.jsonl --workdir /tmp/pirl-hard \
  --executor direct --allow-unsafe-execution \
  --input-cost-per-1k 0.00015 --output-cost-per-1k 0.0006 --cache-hit-cost-per-1k 0.000015
```

服务器/容器上只需要 Python ≥3.10 + PyYAML + pytest（装在同一个解释器）；默认执行器 `auto` 需要 `bubblewrap`，没有就加
`--executor direct --allow-unsafe-execution`（不是沙箱）。WSL 上如果仓库/venv 在 `/home` 下，**评测时直接加这两个参数**：
bwrap 会隐藏 `/home`，否则 agent 和 verify 都找不到 venv 里的 pytest。安装步骤见 `eval/README.md`。

改 agent 自身前后先跑零 token 自检：`python -m eval.selfcheck`（12 项，覆盖 finish 验证门、循环守卫、路径隔离、取消、预算、重试、压缩、resume、git restore）。

自进化 skill 的评测另有两层：`python -m eval.skillevolve`（14 个带标签提案，零 token，测门禁的 false-accept / 误杀 / hidden 泛化）；真实迁移实验 `python -m eval.skillevolve_transfer`（3 个任务族 × 5 个 held-out，`--learn-mode trigger|distill`、`--repeats`，输出 transfer_gain / paired / sign_test_p / negative_transfer / adoption_rate），说明见 `eval/README.md`。

表格里的 `cache%` / `cost$` 来自新增的缓存与成本统计；成本用 `--input-cost-per-1k` / `--output-cost-per-1k` / `--cache-hit-cost-per-1k`（USD/1k tokens）估算。

隔离：每个 trial 用独立的 `PIRL_SKILLS_ROOT`（**不覆盖 `HOME`**，否则 pytest/user-site 会消失），自生成写不进真实 `~/.pirl/skills`；工作区从 fixture 拷贝或 `git clone`。
任务清单字段、`checks`/`oracle`/价格参数、产物布局和已知限制见 `eval/README.md`。

评测集维护命令：`python -m eval.validate_hard`、`python -m eval.validate_vague`、`python -m eval.validate_families`（套参考实现验证修复前必红、修复后必绿）。

> 目前 30/6/vague 的基础集对强模型都接近饱和；oracle vague 题还在解决"探测算不算进展"的守卫问题，分数暂不作为能力结论。详见 `eval/README.md`。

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

> **已验证链路(2026-11-27,10 题)**:官方 harness 报告 `completed=10, resolved=7, unresolved=3`,
> 无空 patch/error;其中 `requests-5414` 是 `missing_module` 的环境类 ambiguous failure。
> 10 题是人工选的小 repo 子集,不代表完整 Verified 能力;详见 `eval/README.md`。

## 编程接口

```python
from pirl import (
    # Part A
    load_skills, format_skills_for_prompt, expand_skill_command,
    # Part B
    SkillStore, SelfGenLoop, Proposal, CaseSpec, verify,
    SkillEvaluator, IndependentCaseBank, audit_skill,
)

# ---- Part A ----
from pathlib import Path

result = load_skills(cwd=".", agent_dir=Path.home() / ".pirl")
prompt = format_skills_for_prompt(result.skills, file_read_tool="read")
expanded = expand_skill_command("/skill:pdf-tools convert a.pdf", result.skills)

# ---- Part B: 生命周期 ----
store = SkillStore()                     # 默认 ~/.pirl/skills(+ candidate/retired/failed/evaluator/versions)
store.activate("pdf-tools", reviewer="blanca", reason="approved")
store.retire("pdf-tools", reason="no longer used")
store.on_retrieve("pdf-tools")           # 召回计数 +1
store.on_apply("pdf-tools", True)        # 记录一次显式采用(成功)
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

loop = SelfGenLoop(
    store,
    generator=generate_skill,
    evaluator=SkillEvaluator(store),          # 见下方"独立评测"
    require_independent_verification=True,
)
res = loop.on_run_end(trace=[], outcome="failure", user_requested=True)
print(res.status)   # "candidate" | "rejected" | "skipped" | "error"
```

## 真实模型接入(D 之后)

把自生成闭环接上真实模型调用:`llm.py` 提供零依赖的 OpenAI 兼容
`/chat/completions` 客户端(`urllib` + SSE),`generate.py` 把
`plugins/self_generation.py` 的 `SkillGenerator` 补上——让模型把 run trace 变成
带留出测试的 `Proposal`。trace 渲染现在包含工具参数(截断),生成器能看到实际写过的代码。

> 只接 `generator` 时,晋升仍只看生成器自己的样例。生产路径请同时传
> `evaluator=SkillEvaluator(store)` 与 `require_independent_verification=True`
> (`pirl run` 默认就是这样),否则提案会因缺少独立用例库被拒——这是有意的。

```python
from pirl import (
    ChatClient, client_from_env, SelfGenLoop, SkillStore,
    SkillEvaluator, generator_from_client,
)

client = client_from_env()                  # PIRL_BASE_URL / PIRL_API_KEY / PIRL_MODEL
store = SkillStore()                        # 默认 ~/.pirl/skills
loop = SelfGenLoop(
    store,
    generator=generator_from_client(client),
    evaluator=SkillEvaluator(store),
    require_independent_verification=True,
)

res = loop.on_run_end(trace=[...], outcome="failure")
# 触发 → 模型提案(带 tests)→ 冒烟 → 独立用例/回归 → candidate / rejected
print(res.status, res.name, res.message)
```

## Agent 运行时(D 之后第 2 片)

`tools.py` 提供工作区受限的文件工具(外加两个 skill 只读根)和一个执行工具 `bash`(绝对路径按 `resolve()` 后的真实路径判定越界,输出截断；这是词法护栏,不是沙箱),`agent.py`
把 Part A(skills 进系统提示)和 Part B(末尾自生成)接在一个 turn loop 上。
循环结束条件:模型给出纯文本答复(视为 success),或调用 `finish` 工具
(`success` true/false)。skill 效用统计已自动接线:工具调用命中 active skill
路径 → `on_retrieve`;模型显式调用 `adopt_skill` 才记为一次 application,
运行结束按 outcome 记成功/失败。

```bash
export PIRL_BASE_URL=https://api.deepseek.com/v1
export PIRL_API_KEY=...
export PIRL_MODEL=deepseek-chat

# 默认 --executor auto：有 bwrap 就用沙箱；没有则拒绝执行，需显式选择 direct
# 或加 --allow-unsafe-execution(不建议在不可信仓库上这么做)。
python -m pirl run "fix the failing test in tests/" --cwd /path/to/repo

# 关闭执行(模型仍可读、搜、改文件)。
python -m pirl run "review the implementation" --cwd /path/to/repo --no-bash
python -m pirl run "review the implementation" --cwd /path/to/repo --executor none

# 探索型任务可放宽 no-progress 守卫(默认 3;只读探索是其 2 倍)。
python -m pirl run "investigate the flaky test" --cwd /path/to/repo --no-progress-limit 8

```

`run` 的临时默认上限是 **20 步**(`TEMP_MAX_STEPS`);`--max-steps 0` 关闭上限。另有总 token、运行时间、工具调用数、费用和停滞检测作为运行边界。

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
docker/ssh 等第三方后端走 entry point，`--executor <name>` 显式加载。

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
loop = SelfGenLoop(
    store,
    generator=generator_from_client(client),
    evaluator=SkillEvaluator(store),
    require_independent_verification=True,
)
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
- **B 部分是 pi 没有的新增**:四态生命周期、双层验证门(冒烟 + 评测方独立用例 + 回归)、执行前安全审计、版本快照/pin/rollback、效用注册表、退役机制、触发源。

## 关键风险护栏(已内建)

- **skill 噪声爆炸** → `periodic_retire` 退役/裁剪。
- **自证循环** → 提案自带 `tests/` 只做冒烟;晋升必须过评测方留出用例(重叠样例剔除后 ≥5 条独立样本、含旧版本回归),不回放成功轨迹。
- **危险 skill 内容** → 执行前静态审计(`skill_audit`),`block` 级发现直接拒绝;晋升/激活/回滚都重审。
- **坏版本上线** → 每次晋升存不可变快照 + SHA-256 pin;激活校验 digest;`pirl rollback` 按版本号恢复。
- **上下文膨胀** → 渐进式披露(正文按需加载)。
- **漂移** → `Proposal.from_dir` + `verify` 支持定期重验证。
- **奖励黑客** → 高风险 skill 永远走 `activate` 人工审核(`candidate → active` 无自动通道);评测集另有 `guard` 防止改测试。
- **探索型任务被守卫误杀** → oracle vague 题暴露"只探测不改文件"会被 no-progress 终止;目前可用 `--no-progress-limit` 放宽,长期方案是把探测记为只读证据/显式工具。

## 集成约定(接入 agent loop 时)

`Agent` 已经自动接线:工具调用碰到 active skill 路径时调 `store.on_retrieve(name)`;
模型显式调用 `adopt_skill` 才记为一次 application,运行结束按 outcome 记成功/失败。
只有在你**自己写 loop、不用 `Agent`** 时才需要手动在这两个点调用。

字段口径:`applications` = 显式采用次数,`application_successes/failures` = 其中成功/失败;
`success_rate = application_successes / (application_successes + application_failures)`。
`adoptions`/`failures` 是兼容旧注册表的别名。

## 环境变量

| 变量 | 作用 |
|---|---|
| `PIRL_BASE_URL` / `PIRL_API_KEY` / `PIRL_MODEL` | 模型端点、密钥、模型名(必需) |
| `PIRL_SKILLS_ROOT` | 覆盖技能 store 根(默认 `~/.pirl/skills`;评测用它隔离) |
| `PIRL_SKILL_MIN_CASES` | 晋升所需的最少独立用例数(默认 5) |
| `PIRL_SKILL_FAILURE_THRESHOLD` | 失败签名达到多少次后触发提案(默认 3,最小 2) |
| `PIRL_CONTEXT_BUDGET` / `PIRL_CONTEXT_WINDOW` / `PIRL_KEEP_RECENT_TOKENS` | 压缩触发点 / 真实窗口 / 保留尾部 |
| `PIRL_SUMMARIZER_MODEL` / `PIRL_REQUEST_TIMEOUT` | 摘要模型覆盖 / 请求超时秒数 |
| `PIRL_COST_INPUT_PER_1K` / `PIRL_COST_OUTPUT_PER_1K` / `PIRL_COST_CACHE_HIT_PER_1K` | 费用估算单价(USD/1k tokens) |
| `PIRL_SANDBOX_NETWORK=1` | 允许 bwrap 内网络(默认断网) |
| `PIRL_ALLOW_LOCAL_HTTP=1` | 仅评测用:允许 localhost 的 oracle 探测 |
| `PIRL_HOME` | `scripts/pirl` 启动器定位仓库(默认 `~/pirl`) |

## 已知边界

- **并发写注册表**:现在用 `fcntl` 建议锁包住读-改-写(见 `pirl/locking.py`);
  无 `fcntl` 的主机(Windows)仍退化为原子替换 + 单进程假设。
- **draft 记录是审计轨迹**:`reject()` 会为被丢弃的提案留一条 `status="draft"`
  记录,`periodic_retire` 不清理它;长期运行会累积,可按需手动删除。
- **评测集的饱和**:30 题/6 hard 对强模型基本全过;vague oracle 题仍在解决守卫交互。评测分数用于回归,不适合单独当能力结论。
- **成本与缓存**:成本依赖调用方给出的单价(不同平台/时段不同);provider 不返回缓存字段时 cache 记为 0。
