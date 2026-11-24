# pirl 项目对话变更记录

本文记录本轮项目审查和后续实现中完成的架构与工程变更。

## 评测任务集:3 → 30

- 新增 27 个 fixture,覆盖 9 类任务:单文件单元测试修复、真实 bug、多文件修改、新功能、重构、边界条件、类型错误、配置/依赖、以及"没有 bug 不要改"的陷阱。全部为小仓库 + pytest,`--validate` 可在不调用模型的情况下验证每题的期望行为。
- 驱动新增 `guard`:清单可指定不可修改的文件 glob(默认测试文件);改写/删除/新增受保护文件即判 `resolved=false` 并计入 `guard_violations`,堵住"改测试让它通过"。
- 驱动新增 `verify_before`(fail/pass/any) 与 `--validate`:逐题物化 fixture、跑 verify、比对期望,几秒内发现坏 fixture;新增 `run_verify_command` 统一打分命令执行。
- 27 个新 fixture 都做过双向检查:修复前 verify 必须失败,套用参考修复后 pytest 必须全绿。
- 修复真实试跑暴露的写盘崩溃:`results.jsonl` 的 `session` 字段之前存的是 `Path`,不是 JSON 可序列化类型,任何真实 trial 结束写结果时都会 `TypeError`;改为 `latest_session()` 返回字符串并补回归测试。

## 自生成 skill 的验证闭环(防自我欺骗)

- 新增 `pirl/skill_audit.py`:对 `SKILL.md` + `scripts/` 做**执行前**静态审计(指令劫持、破坏性命令、`curl|sh`、凭据读取/外泄、setuid、隐藏 Unicode),`block` 级发现直接拒绝;`skill_digest` 提供稳定的整树 SHA-256,作为版本 pin 的原语。
- 新增 `pirl/skill_eval.py`:`IndependentCaseBank` 把评测方用例放在 `<skills root>/evaluator/<name>/`(`cases.jsonl` + `origin/author` manifest),循环永不写入;`origin=generator` 的库直接拒绝。`SkillEvaluator` 依次检查安全审计 → 用例库 → 与生成样例输入重叠 → 最小样本数(`PIRL_SKILL_MIN_CASES`,默认 5)→ 独立用例 → 当前 pin 版本用例回归。
- `Proposal.verify` 改为"先审计、再执行",并把 `run_case` 的 cwd 固定到 skill 目录、`HOME`/`TMPDIR` 指向该目录、剥掉 `*_API_KEY`/`*TOKEN*`/`PIRL_*` 等环境变量。
- `SkillStore` 增加 `versions/<name>/v<N>/` 不可变快照与 `v<N>.json` 证据(digest / cases / audit / evaluation)、`digest` pin、`verify_integrity`、`previous_version`、`rolled_back_from`、`rollback`、`baseline_cases`;`activate` 重审 + 校验 digest;被拒提案落在 `failed/<name>/`。
- `SelfGenLoop` 增加 `evaluator` 门(缺库/评测失败不会退化成只看自写 tests);`pirl run` 默认接 `SkillEvaluator(store)` 且要求独立验证。
- CLI:`pirl audit`、`pirl cases ls|add`、`pirl versions`、`pirl rollback`、`pirl verify --independent`。
- 测试:新增 `tests/test_skill_audit.py`、`tests/test_skill_eval.py`、`tests/test_skill_gate.py`(证明审计在执行前拦截),并给 lifecycle/loop 补版本 pin、篡改拒绝、回滚、无库拒绝、危险提案拒绝等用例;全量 `374 passed`。

## uv 依赖分组

- `pyproject.toml` 增加 `[dependency-groups]`：`dev`（pytest）与 `eval`（datasets、swebench）分开，避免为了跑测试就装一整套评测依赖。
- 新增 `requirements-dev.txt` / `requirements-eval.txt`，pip 用户等价可用。
- `uv sync --group dev` 在无 build-system 的仓库上验证通过（uv 0.13.9，虚拟项目不会尝试构建 pirl 本体）。

## 默认沙箱(bubblewrap)

- 新增 `pirl/sandbox.py`：`BwrapExecutor` 用 mount/PID namespace 跑命令，`/` 只读、workspace 可写、私有且持久的 `/tmp`（`.pirl/sandbox-tmp`），`--die-with-parent` 随超时清理。
- `--executor` 默认从 `direct` 改为 `auto`：bwrap 可用就用，否则退回 direct 并打印警告；新增 `--executor sandbox` 强制、`--no-network` / `PIRL_SANDBOX_NETWORK=0` 断网。
- 技能只读根通过 `ExecRequest.read_roots` 传入并 ro-bind，`bash cat <skill>` 仍可用；`--approval` 默认在沙箱内为 `auto`（沙箱不是逐条确认的场景）。
- `chat` 同样构建沙箱执行器，banner 新增 `sandbox:` 行。
- 测试覆盖：argv 形状、workspace 内可写/宿主 home 不可写、只读根、私有 `/tmp` 持久、沙箱内 `apply_patch`、registry 端到端。

## SWE-bench 驱动

- 新增 `eval/swebench.py`：按 `instance_id` clone + checkout `base_commit`，跑 pirl，再把 `git diff` 写成 `predictions.jsonl`（`instance_id/model_name_or_path/model_patch`）。
- 支持 `--limit`、`--instance-id`、`--jsonl`（离线数据集）、`--workdir`、`--max-steps`、`--timeout`；每条预测即时 flush，中断不丢已完成的题。
- 评测口径保持官方：`test_patch` 与 `FAIL_TO_PASS/PASS_TO_PASS` 由 `swebench.harness.run_evaluation` 处理。

## 终端渲染

- 新增 `pirl/render.py`：无依赖的轻量 markdown（标题 `▌`、列表 `•`、行内代码、代码块 `╭─/│/╰─`、引用、分隔线）。
- 角色区分：思考灰斜体 + `⋯` 前缀，工具动作青 `⏺`，工具结果 `⎿ ✓/✗`（错误红色），状态行 dim。
- `chat` 的 banner/prompt 也着色；`run` 的流式答复走同一渲染器，`ToolFinished` 事件在 `run` 里也渲染成结果行。
- 仅在 TTY 下着色：`NO_COLOR=1` 关闭，`FORCE_COLOR=1` 强制；管道/重定向保持纯文本（日志字节稳定）。
- 工具结果预览会剥离子进程自带的 ANSI 转义，避免嵌套颜色。

## `.env` 查找顺序

- `load_dotenv` 现在接受显式路径;`run` / `chat` 依次加载 **cwd → `--cwd` 工作区 → pirl 仓库根** 的 `.env`(已存在的变量不被覆盖)。
- 配置缺失的错误提示会列出查找过的 `.env` 路径。
- `.env` 支持 `export KEY=VALUE` 写法。

## 一行启动

- 新增 `scripts/pirl` 启动器：无参数进 `chat`，其余参数透传；用 `PYTHONPATH` 指向仓库，所以不依赖安装。
- `python -m pirl` 无子命令时默认走 `chat`（`_argv_with_default`）。
- `PIRL_HOME` 指定仓库位置，默认 `~/pirl`。

## 交互模式

- 新增 `pirl chat`：REPL 循环复用同一个 Agent 与 session，流式输出答复/思考，工具调用和结果各占一行（`→ tool args` / `✓ preview`）。
- 新增 `ToolFinished` 进度事件（name/ok/preview），`on_step` 消费者可以渲染工具结果。
- 命令集：`/help` `/skills` `/cwd` `/new` `/exit`；Ctrl-C 只取消当前轮；`--session` 续跑、`--max-steps`/`--no-bash` 与 `run` 同义。
- chat 不接自生成闭环：对话中不往 candidate 池写技能。

## 评测驱动

- 新增 `eval/` 包:`tasks.jsonl` 任务清单(支持 `fixture`/`repo` + `commit`、`setup`、`verify`、`timeout`、`expect_no_change`、`tags`)、`run_eval.py` 驱动、3 个内置 fixture(无 bug 陷阱 + add/multiply 注入 bug)。
- 驱动以子进程跑 `python -m pirl run`,**不 import Agent**;每 trial 独立 `HOME` 与 `PIRL_SKILLS_ROOT`,工作区从 fixture 拷贝或 `git clone`。
- 判定规则:agent 退出码 0 **且** 独立 verify 通过才算 resolved(无 bug fixture 在 agent 启动前就能过 verify,只看 verify 会把中断也算成功)。
- 指标:`resolve_rate`、`false_fix_rate`(无 bug 任务被改动)、steps/tokens/cost、p50/p95 墙钟时间;结果写 `results.jsonl` + `summary.json`。
- 为了评测接线:`PIRL_SKILLS_ROOT` 环境变量、`RunResult.steps/verified`、`RunRecord.finished_at/steps/verify_command/verified`。

## 并发、预算与费用(C 部分)

- 并发批次新增只读判定:批次里只要有会写的 `bash` 命令就整批串行,消除同一轮两个 shell 写同一文件的竞态。
- 新增 `pirl/locking.py`(`fcntl` 建议锁,无 `fcntl` 时退化为 no-op);`SkillStore._upsert` 的读-改-写在其保护下完成。
- 只读探索的停滞阈值与写操作解耦:默认 `2 × no_progress_limit`(6 轮),`Agent(read_only_limit=...)` 可覆盖。
- `Agent.context_budget` 默认 16000 → 24000,并新增 `--context-budget` / `PIRL_CONTEXT_BUDGET`;真实窗口仍优先(`window - reserve`)。
- 费用估算接线:`PIRL_COST_INPUT_PER_1K` / `PIRL_COST_OUTPUT_PER_1K` 作为 CLI 参数的环境回退,run 结束打印 `[cost] $…`。

## 路径、技能与历史(B 部分)

- 新增 `PathPolicy`:按 `resolve()` 后的真实路径分类(workspace / 只读根 / bookkeeping / 外部),文件工具与 bash 的路径 token 共用一套判定;`_ABSOLUTE_PATH`、`.pirl` 前缀正则这两套文本启发式退役(绝对路径形式的 bookkeeping 以前能绕过)。
- 技能目录成为只读根:全局 `~/.pirl/skills/active`、项目 `<cwd>/.pirl/skills` 可读不可写。此前默认 store 在 workspace 外,`read_file` 永远返回 "path escapes workspace"——渐进披露的正文加载从未成功过。
- 效用统计改为按工具调用实际碰到的路径判定 skill,`bash cat` 与 `read_file` 等价,`adopt_skill` 语义不变。
- `bash` 纳入 mutation 集合,工作区指纹改为"上次结果缓存 + 每轮最多一次遍历",并在只读命令前缀上跳过;shell 编辑终于算文件进展。
- `--verify` 需要执行能力:`--no-bash` 或 `--executor none` 时启动即报错;executor 为 `none` 时 `_verify` 显式返回不可用。
- `list_runs`/`read_run`/`search_history` 改为内部工具(模型不再看到),新增 `pirl runs|show|search` 供人使用。
- 新增 `pirl/redaction.py`:journal 与 run record 共用同一套凭据脱敏,journal 重放的是脱敏后的历史。

## 执行层与循环守卫

- 模型侧只保留一个执行工具 `bash`(与 pi/dsh 一致)；`exec` 退为宿主内部通道，不再出现在 `ToolRegistry.specs()`。
- `bash` 标记为 `parallel_safe`，同一轮多个 bash/只读工具并发执行；写工具仍串行。
- `ExecutionPolicy` 不再用路径前缀正则判边界；命令中的绝对路径 `resolve()` 后与工作区比较，工作区位于 `/home` 下也不会误伤自己。
- 选中非 host 执行器(`rust`/`none`)时，`bash` 以 `bash -c <command>` 进入执行器，沙箱/禁用对模型真实生效。
- 循环守卫(重复调用、无新证据、无文件进展)不再被 `--max-steps` 关闭；命中先给一次转向提示，再命中才终止。
- `.pirl/` 从模型文件视野中移除(读写拒绝、列举/搜索跳过,shell 里的 `.pirl` 路径同样拒绝)。
- `--no-bash` 时 `bash` 不再出现在模型工具表中。
- 执行器选择真实生效:只有 `direct` 由宿主直接跑 shell,其余后端(含第三方插件)收到 `bash -c` argv。
- 停滞判据的证据键按"程序 + 最多两个位置参数"归一,不同子命令算新证据。
- 删除 `[execution] ... approval=...` 启动横幅:宿主 `direct` 后端不经过审批中间件,横幅会让人误以为有闸门。审批/策略的适用范围改由 `--approval` 帮助文本、README 与 `ExecutionPolicy` docstring 明确说明。

## 初始架构审查

- 梳理了 `agent.py`、`tools.py`、`llm.py`、`compaction.py`、`lifecycle.py`、运行历史和 CLI 的职责边界。
- 识别出 coding agent 的主要风险：bash 并非真正 sandbox、完成判定可绕过验证、tool-call 压缩可能断链、状态与 runner 耦合、skill 成功率归因过粗。

## Agent loop 与验证

- `verify_command` 现在同时约束 `finish(success=true)` 和纯文本成功出口。
- Agent 实例复用时 token usage 按 run 重置。
- 新增可注入 `verifier`，并提供独立的 `CommandVerifier`。
- 新增取消检查：`cancel_event` 被设置后，run 以 `cancelled` 失败结果收尾。

## 上下文管理

- 修复 compaction 拆散 assistant `tool_calls` 与 `tool` result 的问题。
- 摘要估算和内容渲染现在包含 tool-call 字段。
- 新增可注入 `ContextManager`，runner 不再必须直接管理 compaction 策略。

## 上下文:journal / projection 重构

对齐 pi 的会话模型，把"在内存数组上压缩"换成"追加日志 + 派生视图":

- 新增 `pirl/session.py`:`SessionStore`(JSONL 追加写入) + `SessionManager`(entry 树、`parentId` 链、`projection()`/`build_context()`、`message_owners()`)。
- 压缩变成**追加一条 `compaction` entry**，携带 `summary` / `firstKeptEntryId` / `tokensBefore` / `details.readFiles|modifiedFiles` / `previousSummaryUsed`；原始 entry 全部保留，视图按边界重建。
- 重复压缩以 `previous-summary` 做增量更新，不再重蒸中段；边界指向旧 compaction 时自动收敛到它自己的边界，旧摘要不会叠加。
- 新增 `context_edit` entry(omit / replace)，作为不可恢复压缩的替代：只改模型视图，原始 entry 不变，历史可重新揭示。
- `ContextManager.prepare_view()` 返回 `ContextView`(messages + `CompactionRecord`)，Agent 把该决策落成 session entry，压缩因此可审计。
- **确定性**:`should_compact`(window - reserve)、`find_cut_point`(从新往旧累加、永不切在 tool result 上)、`estimate_context_tokens`(优先使用 provider 真实 usage，只估算尾部)全部是纯函数。
- **显式失败**:`SummarizationError` + `summarization_failure()` 拒绝 `finish_reason=length`、provider error、tool call、空摘要；`max_summary_failures` 熔断后走确定性有界尾部。
- **溢出恢复**:`stop_reason=length` 或 overflow 类错误触发一次 `compact_now` 重试，失败显式终止。
- `Completion` 增加 `stop_reason`；assistant entry 携带 `_usage`，仅在本地计数使用，发送前由 `strip_runtime_keys()` 剥离。
- `CheckpointStore` 增加 `identity` 与 `identity_mismatch()`：cwd/model/provider/tool_signature 不一致时不再静默 resume。
- CLI `run` 默认写 `.pirl/sessions/`，并新增 `--session <path>` 续跑同一 journal。

## 临时限制(待移除)

- **单次 run 最多 20 步模型调用**。在 `pirl/cli.py` 顶部:`TEMP_MAX_STEPS = 20`,`run --max-steps` 默认取该值，启动时向 stderr 打一行 `[limit] max 20 steps per run`，步数用尽时以 `max steps exceeded` 结束。
- 覆盖方式:`--max-steps N` 改上限；`--max-steps 0` 完全关闭。库层默认仍是无限(`agent.MAX_STEPS = None`)，不影响直接构造 `Agent` 的调用方与测试。
- 移除方式:删掉 `TEMP_MAX_STEPS`、把 `--max-steps` 的 `default` 改回 `None`,并删掉 `tests/test_cli.py`。

## 延迟:稳定前缀 / 少做重复劳动 / 流式

三项 P0 与三项 P1，目标是干掉"每轮重复劳动"而不是模型本身:

- **P0-1 进度指纹不再每轮全仓扫描**。`_workspace_fingerprint()` 一次 `rglob` 在 20k 文件仓库上 377ms，原先每轮调用两次。现在只在**本轮确实出现写类工具调用**时前后各算一次(read-only 轮零成本)；同时跳过 `node_modules/.venv/dist/target/build/vendor` 等目录。
- **P0-2 前缀字节稳定**。默认路径下**不再每轮重写更早的消息**：大输出外置的渲染只取决于该消息自身内容(含内容哈希)，因此旧消息永不漂移。重复观察折叠降级为 `ContextManager(dedupe=True)` 显式开关(默认关)——它必然重写一条更早的消息，从该位置起 prompt cache 全失效，省下的 token 不值一次重算。已带 `[COMPRESSED` 前缀的消息永不被二次处理。
- **P0-3 真实窗口**：`Agent(context_window=..., reserve_tokens=...)` 与 `keep_recent_tokens`；CLI 增加 `--context-window` / `--keep-recent-tokens`(env `PIRL_CONTEXT_WINDOW` / `PIRL_KEEP_RECENT_TOKENS`)，不再用 16000 硬编码。
- **P1-4 真 SSE 流式**：`ChatClient.stream()` 从"伪流式(complete 后一次性回吐)"改为解析 `text/event-stream`：文本增量 → `on_delta`，`reasoning_content/reasoning` 增量 → `on_reasoning`，tool_call 参数按 index 累加，`finish_reason` 与末包 `usage` 一并捕获。`Agent` 新增 `on_reasoning`；CLI 默认 `stream=True`，思考内容边生成边打印(stderr)；`--no-stream` 可关；结束后不再重复回放已流式输出的答案。
- **P1-5 摘要用独立模型**：`Agent(summarizer_client=...)`；CLI `--summarizer-model`(env `PIRL_SUMMARIZER_MODEL`)，摘要请求走更便宜/更快的模型，且天然不写 prompt cache。
- **P1-6 少绕一轮**：`BASE_SYSTEM` 明确要求"相互独立的读取/搜索请在同一个响应里一起发"，与已实现的并行工具执行对齐。

已知未覆盖:`is_split_turn`(单条 user span 超出 `keepRecentTokens` 时拆成两段摘要)暂未实现，`prepare_compaction` 目前只在消息边界切分。

## 工具系统

- `ToolResult` 增加 `ok` 和稳定的 JSON message envelope。
- 新增 workspace 内 `apply_patch` 工具，优先支持定向修改，减少整文件覆盖。
- `search` 优先使用 `rg`，无 `rg` 时回退纯 Python 实现。
- bash 增加 `ExecutionPolicy`，默认拦截常见破坏性、网络和明显工作区外命令。
- bash 超时会终止整个进程组，避免子进程残留。
- 明确记录：ExecutionPolicy 不是 OS 级 sandbox，宿主可注入真正隔离执行器。

## Skill 归因与 hooks

- `retrievals` 与 explicit application 分离。
- 新增 `adopt_skill` 工具，只有 skill 已召回且模型提供非空 reason 时才记录 application。
- application 支持 success、failure、unknown 统计，读取 skill 本身不再自动计为采用。
- 新增 `SkillUsageHook`，skill 持久化统计从 runner 主流程中抽离。
- 保留 `SkillStore.on_adopt` 作为兼容别名，内部转发到 explicit application。

## 并行、流式与可恢复执行

- 同一模型响应中的普通 tool calls 支持 `ThreadPoolExecutor` 并行执行，可通过 `parallel_tools` 和 `max_tool_workers` 控制。
- finish call 仍保持终止语义，不与普通工具并行提交。
- `ChatClient.stream` 提供 streaming-compatible 接口；当前兼容客户端回退为单个最终 delta，provider 可覆盖为 SSE/增量实现。
- Agent 支持 `on_text` 回调。
- 新增 `CheckpointStore`，使用临时文件 + `os.replace` 原子保存/读取 `.pirl/checkpoints/<run_id>.json`。
- Agent 支持 checkpoint callback，在每个 step 后持久化消息和 trace。

## 文件恢复与持久化安全

- git snapshot 保存 tracked dirty diff，restore 后恢复运行前的 tracked 修改。
- snapshot 存在 pre-existing untracked 文件时，restore 会拒绝执行，避免静默丢失内容。
- run history 写盘前脱敏常见 API key、token、password、secret 和 Bearer 凭据。

## 文档与验证

- README 测试数量同步更新。
- 回归测试从初始状态扩展到当前 `186 passed`。
- 未修改用户已有的未跟踪文件 `STATUS.md`。

## 尚需宿主配合的边界

- 真正的进程级文件、网络和权限隔离仍需由宿主提供容器、sandbox 或等价 executor。
- 当前 `ChatClient.stream` 是接口兼容层，不代表所有 provider 已启用真实 SSE 流式传输。

## 当前验证

- 最后一次全量验证：`189 passed`。

## 安全默认值补充

- CLI `pirl run` 现在默认关闭 bash；需要 shell 时必须显式传 `--allow-bash`。
- 原因是 `cwd=workspace` 只能改变当前目录，不能阻止 `../../`、symlink 或 shell 子命令访问 workspace 外部路径。

## Rust execution kernel

- 新增 `rust-exec/` crate：`WorkspaceGuard`、argv-only `Supervisor`、timeout/process-group cleanup、output caps、CPU/地址空间 rlimits、offline network namespace（创建失败则 fail-closed）、patch path validation、atomic checkpoint journal。
- Rust 通过 JSONL 支持 `exec`、`patch`、`journal` 操作。
- Python 新增 `RustExecutor` / `executor_from_env` adapter；设置 `PIRL_EXECUTOR` 后可由宿主切换到 Rust executor。
- 当前环境没有安装 `rustc/cargo`，因此 crate 尚未在本机编译；Python 测试仍已通过。

## Context / tools / memory priority pass

- verifier 在配置 Rust executor 时优先走 argv-only executor，拒绝 shell syntax。
- memory 和 tool result 注入增加 `trust="untrusted"` / source 标记，提醒模型其内容是数据而非系统指令。
- 并行 tool calls 只允许显式标记 `parallel_safe` 的只读工具；写入、bash、patch 默认串行。
- Agent 支持从 versioned checkpoint state 的 messages/trace 恢复继续运行。
- 新增对应回归测试；最后一次 Python 全量验证为 `191 passed`。
- Rust crate 已补充 5 个安全单元测试：workspace 越界、patch 越界、argv 执行、输出截断、超时；用户环境此前的 `cargo test` 之所以显示 0 tests，是因为之前尚未加入这些测试。
