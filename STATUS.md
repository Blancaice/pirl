# pirl 状态记录

> 最后更新:context journal/projection 重构(append-only session + 确定性切点 + 显式失败路径)。
> 参考:pi(`/home/blanca/pi-reference`)、dsh(`/home/blanca/deepseek-harness`)、
> ai-agent-book skills(`context-engineering` / `context-compression` /
> `loop-engineering` / `coding-agent-harness`)。

## 项目是什么

pirl 是一个本地 coding agent,核心是**可自生成的 skill 系统**:

- **A. skill 一等公民**(照抄 pi):发现 / 校验 / 渐进披露 / `/skill` 展开。
- **B. 自生成闭环**(自研):失败/重复 → 模型提案 → 安全审计 → 冒烟验证 → 评测方留出用例 + 旧版本回归 → candidate(带版本快照/digest pin)→ 人工激活 → 效用退役;坏版本可 `rollback`。
- 设计文档:`skill-system-selfgen-design.md`。

## 已确立的设计原则(来自参考,贯穿代码)

1. **静态前缀 + 追加**:system prompt 是有序 section(persona/rules/memory/skills),新内容**追加**、从不改写 persona(字节稳定,对 KV cache 友好)。
2. **journal 只追加,视图每次派生**:`.pirl/sessions/*.jsonl` 是唯一事实来源(`id`/`parentId` 线性链);compaction 只是在末尾追加一条带 `firstKeptEntryId` 的 entry,原始 entry 永不删除,模型输入由 `projection()` 重建。回退用文件 fork(`fork_session`),不移动写游标。渲染参数冻结在 `projection` entry 里,header `version` 会校验并确定性迁移,摘要链从 journal 续接;不确定性只允许出现在摘要文本一个点上。
3. **确定性走代码**:能用代码强制的约束(路径隔离、验证、回退)不写成 prompt——"约束 > 指导"。
4. **失败路径必须显式**:`stop_reason=length` 的摘要不落盘;overflow 只允许一次 compact-and-retry;压缩失败保留 journal 原样并带原因终止。
3. **模型能提出完成,但不能批准完成**:`finish(success=true)` 由框架跑验证命令 gate,失败驳回 + 结构化错误喂回。
4. **触发式/按需加载**:skill 正文、run 历史都是 name/摘要常驻、正文按需检索,不每次全量。
5. **结构化事件**:loop 只发 `StepStart`/`ToolCalled`/`FinishCalled`,渲染交给 CLI(`match` 分派)。
6. **压缩只压轨迹**:compaction 蒸馏旧 tool results,`messages[0]`(system 前缀)永不动;保留 decisions/failures/facts。

## 已完成(提交历史)

| commit | 内容 |
|---|---|
| `9eecd9e` | skill 系统(Part A 发现/校验/渐进披露/展开 + Part B 状态机/验证门/效用注册表) |
| `24cbab3` | agent 运行时:零依赖 LLM client(urllib)+ 5 工具 + turn loop + 真实 generate_skill |
| `48181c5` | finish 工具 + 效用统计自动接线(on_retrieve/on_adopt 自愈) |
| `a199658` | reasoning 显示 + 结构化进度事件 + 交互审核(reject/review)+ 系统提示 section 化 |
| `b2d1d41` | `ui.confirm/select`(TTY 感知) |
| `8a1c9d1` | 跨 run 记忆 + `.env` 加载 + 项目级 skill + LLM 重试 + `--verify` |
| `3f84d1a` | token 统计 + run 历史落盘(list_runs/read_run/search_history 按需检索) |
| `db38bda` | 循环内验证器(finish gate)+ git 快照回退(`restore`) |
| `a75899c` | compaction(阈值触发蒸馏旧 tool results) |
| `2fcb1a9` | 运行时 harness 抽取 + Agent 内核协议化(Protocols)+ rust-exec 沙箱 + 安全默认(bash 默认关/ExecutionPolicy/脱敏/adopt_skill 归因/checkpoint/并行工具) |

## 本轮修复(未提交,454 个用例)

- **执行层收敛到单一 bash**:`exec` 从工具表下线(仍保留内部 dispatch),`bash` 可并发、可传 `timeout_seconds`;`--allow-bash` 变成兼容用的 no-op,新增 `--no-bash`。选中 `rust`/`none` 后端时 `bash` 走执行器 argv 通道。
- **路径边界按 resolved path 判定**:删掉 `/etc|/home|...` 前缀正则,改为命令里绝对路径 `resolve()` 后与工作区比较,工作区自己的路径不再被误杀;补 `~`、`$HOME`、`..` 三类逃逸模式。
- **`.pirl/` 退出模型视野**:文件工具拒绝读写,`list_files`/`search` 跳过,bash 里出现 `.pirl` 路径也拒绝;`pirl-demo` 里旧的 journal/objects/runs/plan.json 已清理。
- **`--no-bash` 不再下发死工具**:policy 关掉执行时 `bash` 从 `specs()` 消失,模型不会对着一调用就报错的工具反复试探。
- **第三方执行器不再被静默绕过**:只有 `direct` 后端由宿主直接跑 shell;`rust`/`none`/插件后端(docker、ssh…)一律收到 `bash -c <command>` 的 argv。
- **证据键细化**:同程序不同子命令(`pytest` / `unittest` / `compileall`)算新证据,避免把正常的多轮验证误判成空转。
- **uv 一键环境**:`pyproject.toml` 增加 `[dependency-groups]`(`dev`=pytest,`eval`=datasets+swebench),`uv sync --group dev` / `uv run python -m pytest -q` 可直接工作;另补 `requirements-dev.txt` / `requirements-eval.txt` 给 pip 用户。
- **沙箱默认化**:新增 `pirl/sandbox.py`(bubblewrap:`/` 只读、workspace 可写、私有持久 `/tmp`、mount/PID namespace、可选 `--unshare-net`);`--executor` 默认 `auto`(bwrap 可用则用,否则 direct + 警告),`--executor sandbox` 强制;`--no-network` / `PIRL_SANDBOX_NETWORK=0` 断网;技能只读根 ro-bind;chat 也走沙箱并在 banner 显示。
- **SWE-bench 产 patch**:新增 `eval/swebench.py`(clone → checkout base_commit → pirl run → `git diff` → predictions.jsonl;支持 `--limit/--instance-id/--jsonl`,逐行落盘防中断丢失),打分仍交给官方 harness。
- **终端渲染**:新增 `pirl/render.py`(轻量 markdown:标题/列表/行内代码/代码块/引用;思考灰斜体 `⋯`、动作青 `⏺`、结果 `⎿ ✓/✗`、状态行 dim);TTY 下生效,`NO_COLOR` 或非 TTY 退化为纯文本;`run` 与 `chat` 共用。
- **`.env` 查找**:`pirl` 经常在目标仓库里启动,原先只读当前目录的 `.env`,导致 `~/pirl/.env` 失效;现在依次尝试 cwd → `--cwd` 工作区 → pirl 仓库根,配置失败时打印查找过的路径;`.env` 支持 `export KEY=VALUE`。
- **一行启动**:`scripts/pirl` 启动器(装到 `~/.local/bin` 后任何目录 `pirl` 直接进 REPL),`python -m pirl` 无参数等价于 `pirl chat`;`PIRL_HOME` 可覆盖仓库位置。
- **交互模式**:新增 `pirl chat` REPL(流式答复/思考、工具调用与结果单行渲染、`/help /skills /cwd /new /exit`、Ctrl-C 取消当前轮、`--session` 续跑);`ToolFinished` 事件让前端能显示每个工具的结果预览。
- **评测驱动**:新增 `eval/`(任务清单 `tasks.jsonl`、`run_eval.py`)。每 trial 独立工作区 + 独立 `HOME`/`PIRL_SKILLS_ROOT`,打分要求"进程成功 + verify 通过",并单独统计无 bug 任务的 `false_fix`;`RunRecord` 增加 `finished_at/steps/verify_command/verified`,`RunResult` 增加 `steps/verified`。
- **内置任务集扩到 30 个**:单文件修复(fix-add/fix-mul/fix-slug/fix-stats/fix-sort/fix-duration/fix-cache)、边界(fix-date-range/fix-money/fix-bsearch)、类型(fix-billing/fix-users)、多文件 4、新功能 4、重构 3、配置/依赖 3、无 bug 陷阱 4;新增 `guard`(测试文件不可改,否则判失败)、`verify_before` + `--validate`(不调模型验证 fixture 期望)、以及每个 fixture 的参考修复可验证性检查。
- **C 部分(工程性)**:并发批次只放行只读命令(含 shell 写检测),`bash` 写串行;`skill-registry.json` 读-改-写加 `fcntl` 建议锁;只读停滞阈值独立为 `2 × no_progress_limit`(默认 6);`--context-budget`/`PIRL_CONTEXT_BUDGET` 可调压缩触发点,默认 24000;`PIRL_COST_*` 或 CLI 参数给出单价后打印 `[cost]`。
- **B 部分(语义一致)**:路径判定统一到 `PathPolicy`(解析后分类为 workspace / 只读根 / bookkeeping / 外部);技能目录成为只读根,`read_file` 与 `bash cat` 都能真正打开 skill 正文,效用统计改按"碰到的路径"而不是工具名;`bash` 纳入 mutation 集合并缓存指纹(每轮最多走一次);`--verify` 与 `--no-bash`/`--executor none` 在启动时直接报错;历史三工具改为内部工具,人用 `pirl runs|show|search`;journal 落盘走统一 `redaction`。
- **A 部分(诚实性)**:删掉 `[execution] backend=... approval=...` 横幅——它宣称的审批对宿主 bash 并不生效;`--approval` 的帮助文本、README 与 `ExecutionPolicy` docstring 统一写成"只管后端托管执行"和"词法护栏,不是沙箱"。
- **循环守卫与 `--max-steps` 解耦**:重复调用、无新证据(只读轮)、无文件进展都会先提示再终止;read-only 轮不再被当成"没有停滞"。
- 断言更新:新增 exec 不下发、bash 并发、工作区绝对路径放行、`.pirl` 不可读、只读重复收尾、step cap 不禁用守卫 6 组用例。
- **自生成 skill 验证闭环重做(防自我欺骗)**:新增 `skill_audit.py`(执行前静态审计 + SHA-256 digest)与 `skill_eval.py`(评测方用例库、`origin=generator` 拒绝、重叠用例剔除后仍需 ≥5 条独立样本、旧版本回归);`proposal.verify` 先审计再跑脚本并清空凭据环境变量;`lifecycle` 增加 `versions/` 快照、`digest` pin、激活时 integrity 校验、`rollback`、`failed/` 留存被拒提案;CLI 新增 `audit` / `cases ls|add` / `versions` / `rollback` 与 `verify --independent`;`pirl run` 的自生成闭环默认接 `SkillEvaluator`。
- **Agent harness 自检套件(零 token)**:新增 `eval/selfcheck.py`,用脚本化模型验证 finish 验证门(假成功必须被驳回)、循环守卫 vs 步数上限、路径/`.pirl`/shell 隔离、取消、runtime 预算、provider 429 重试、测试与 pytest hook 篡改检测、压缩落 journal、session resume、git restore;`tests/test_selfcheck.py` 把它纳入 pytest。期间发现并修复 `git_safety` 的脏补丁被 `strip()` 掉尾部换行导致多行 `git apply` 报 `corrupt patch` 的真实 bug。
- **自进化 skill 门禁评测(零 token)**:新增 `eval/skillevolve.py`,用 14 个带标签提案驱动真实 `SelfGenLoop/SkillEvaluator/SkillStore`,断言 good 进 candidate 且在 hidden 用例上泛化、overfit/wrong/危险/缺库/伪 origin/样本不足/重叠/回归全部被拒、篡改候选拒绝激活、rollback 回 v1;输出 `false_accept`/`good_rejected`/`hidden` 指标,并纳入 pytest。真实迁移实验落到 `eval/skillevolve_transfer.py`:内置 `slug`/`duration`/`money` 三族,每族 1 seed + 2 held-out + 共享 control;held-out 测试只在跑完后注入,gate bank(8 条)与 post-gate hidden bank(4 条)分离;模拟人工 activate 后对比 `transfer_gain`/`efficiency_gain`/`negative_transfer`/`adoption_rate`。- **hard 任务集(6 题)+ 成本/缓存指标**:新增 `eval/tasks-hard.jsonl`(多文件/多规则/跨模块重构,每题 3~5 文件)与 `eval/validate_hard.py`(参考修复前后双向校验);驱动新增 `cache_hit_tokens/cache_miss_tokens/cache_hit_rate/cost_usd` 记录,支持按 USD/1k 的输入/输出/缓存命中单价计算每 trial 成本,summary 增加 `cache_hit_rate/total_cost_usd/mean_cost_usd`。实测 6/6 resolved,均值 8.2 步、cache 71%、约 $0.016。
- **vague 任务集(3)+ hidden checks**:新增 `eval/tasks-vague.jsonl` 与 `eval/checks/`(vague-pricing/config/cache),工作区无目标测试、prompt 只给症状、规则藏在仓库 README/docstring;`run_eval` 增加 `checks` 字段,trial 结束后注入隐藏 pytest 并纳入 resolved(同时用于 `--validate`)。实测 3/3 resolved(均值 8 步、cache 64%、约 $0.009):模型都会先读 README——"有界模糊+可发现文档"仍不够难。
- **oracle 黑盒版 vague**:把规则从 README 挪到 trial 内启动的本地 HTTP oracle(`eval/oracles.py`,地址 `$ORACLE_URL`),工作区无规则/源码;`GET /` 只给接口 schema;仅放行 localhost curl,curl/urllib 探测按只读处理;支持 `--no-progress-limit` 与 task 级 `agent_args`;修复 oracle `capacity=0` 崩溃。实测暴露"无文件进展"守卫与探索型任务的冲突(pricing 在探测后、改文件前被终止;config 通过),因此 oracle 分数暂不作为能力结论,下一步把探测做成显式只读证据/工具。
- 另把 `SkillEvaluator` 的重叠语义改为"重叠用例不计入独立样本,剩余不足 5 条才拒绝",避免隐藏 bank 与生成样例偶然撞车导致误杀。

- **SWE-bench Verified 10 题**:官方 Docker harness 跑通,报告 `completed=10, resolved=7, unresolved=3, empty_patch=0, error/infra=0`;未解决为 `requests-1921`、`requests-2317`、`requests-5414`(5414 被标 `ambiguous_failure: missing_module`,更像环境/依赖问题)。10 题是从小 repo 里挑的子集,不能当完整 Verified 能力结论;但说明 patch 生成→官方评分的闭环可用。`eval/swebench.py` 支持 `--executor` / `--allow-unsafe-execution` / `--no-progress-limit` 透传。

## 需要做的(按优先级)

### 高

- [ ] **流式输出(SSE)** —— 重排第 4 步:client 改 `stream: true`,loop 边收边渲染;顺带把 `reasoning` 升级成真 content block(pi 的 `ThinkingContent` / dsh 的 `ReasoningBlock`,含 delta 流 + 签名回放)。

### 中

- [ ] **专门 agent(preset/subagent)** —— "大方向二":preset = 模型 + 提示 + 工具子集 + skill 子集,派生子 agent(参考 pi 的 `examples/extensions/subagent/`)。
- [x] **bash 沙箱** —— 当前 Python 侧沙箱后端是 `bwrap`(`pirl/sandbox.py`,fail-closed)。Rust 执行器适配与 `rust-exec/` crate 已移除；ExecutionPolicy 是软约束,不是 OS 级隔离。
- [ ] **run 内 compaction 五层补齐** —— 已有第 1 层(工具结果截断)和第 4 层(归档摘要);第 2 层(噪声删除)、第 5 层(全量 LLM 压缩 + 失败熔断)未做。

### 低

- [ ] **cost 估算** —— 需要按模型的价格表(`PIRL_COST_*`),目前只有 token 统计。
- [ ] **文档同步** —— README/设计文档随新功能持续更新(部分已做)。

## 已明确"暂不做 / 已覆盖"

- ~~前提 pre-flight prompt~~ → 已由**循环内验证器**(代码)覆盖。
- ~~跨 run 记忆(prompt 版)~~ → 已按"追加 section"重做。
- ~~reasoning 全量 content block 重构~~ → 留到流式一起做。

## CLI 命令一览

```
scan / prompt / expand          # Part A:发现 / 渐进披露 / 展开
init / ls / activate / reject / review / retire / verify   # Part B:生命周期
verify --independent / audit / cases ls|add / versions / rollback   # 审计 + 独立评测 + 版本
chat [--cwd] [--max-steps] [--session PATH]              # 交互式 REPL
run [--cwd] [--max-steps] [--verify CMD] [--no-bash]      # 端到端(bash 默认开,exec 仅内部)
restore <run_id> [--cwd]        # git 回退
```

## 配置(PIRL_* 环境变量,支持 .env)

```
PIRL_BASE_URL  PIRL_API_KEY  PIRL_MODEL
PIRL_SKILL_MIN_CASES=5             # 晋升所需的最少独立用例数
```
