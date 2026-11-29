# pirl 项目对话变更记录

本文记录本轮项目审查和后续实现中完成的架构与工程变更。

## 移除 Rust 执行器适配

- 删除 `pirl/rust_exec.py`、`RustExecutor`/`executor_from_env` 导出、`--executor rust` 的 CLI 注册分支，以及 README/eval 文档里对应的启用说明。
- `rust-exec/` crate 及 `.gitignore` 条目一并删除；旧的 changelog 条目保留为历史记录。
- 当前 Python 侧唯一的隔离执行后端是 `bwrap`（`pirl/sandbox.py`，不可用即 fail-closed）。

## 请求日志 P2:可重建、差量快照、工具事件

- **可重建的请求**:`runtime_identity` 增加 `systemPrompt`（脱敏全文 + `systemPromptRedacted`）、`requestParams`；`model_request` 增加 `params`。`ChatClient` 新增 `temperature` 参数与 `request_params()`，默认值保持 0.0。
- **差量快照**:`append_model_request()` 支持 `base_request_id` + `appended`。Agent 的 `_record_request()` 比较上一条请求（内存或从 journal 展开）与当前 wire，只有严格前缀相等时才写差量，否则退回全量（compaction 改变前缀时自然全量）。`storedHash`/`messageCount` 按完整请求计算，`replay()` 用 `request_messages()` 展开差量后校验，并检查 `base` 是否在链上。
- **工具派发事件**:每次工具执行追加 `tool_call` entry（`callId`/`name`/`ok`/`durationMs`/`messageId`）；`execute_one` 现在返回耗时。
- **实测**:21 步工具循环，请求日志 16.4 KB vs 全量 71.1 KB（4.33×），20/21 条为差量。
- **测试**:新增 `tests/test_replay_events.py`（5 例）覆盖差量写入、replay 展开、base 校验、resume 后继续差量、工具事件、参数/系统提示快照。

## 会话日志 P1:版本、摘要连续性、对象 GC、写入互斥

- **版本校验与迁移**:`SessionManager` 读 header `version`，未来版本直接 `SessionError`；旧版本走确定性内存迁移（v1 补 `id`/`parentId`，v2 仅升版本）并追加 `migration` entry。id 由内容+序号哈希得到，重复加载稳定、不重复 marker。
- **摘要跨 resume**:`latest_compaction()` + `prepare_view(previous_summary=...)`：Agent 从 journal 取上一条摘要喂给 `<previous-summary>`，新建的 `ContextManager` 不再丢上下文；`compaction` entry 增加 `summarizedEntryIds` 记录被蒸馏的条目。
- **对象库事件化与 GC**:新增 `offload` entry（`object`/`chars`/`source`），`ContextManager.set_offload_sink()` 由 Agent 绑到 `SessionManager.append_offload()`；新增 `pirl/objects.py` 与 `pirl gc [--apply]`，扫描所有 session（兼容旧日志里的 `[COMPRESSED ... sha256:...]`）报告/清理孤儿 blob。blob 写入改为临时文件 + `os.replace`。
- **记忆文件加固**:`.pirl/last-run.md` 写入前过 `redact_text`，改为临时文件 + `os.replace` 原子写，并用 `file_lock` 串行化；它会被注入下一轮 prompt，此前是脱敏的侧门。
- **写入互斥**:`SessionStore.append()` 持 `file_lock`（`<session>.lock`），两个进程不再交错写同一 journal；`append_checked()` 在锁内比对文件末尾 head 与内存 head，第二个写者得到显式 `SessionError` 而不是写出兄弟节点。`load_report(repair=True)` 把读与截断放进同一把锁，避免把并发写入误判成撕裂尾部。无 `fcntl` 的主机仍是单写者语义；迁移中的 v1 会话因磁盘上没有 id，暂时退回 raw append。
- **测试**:新增 `tests/test_maintenance.py`（8 例）覆盖版本迁移、摘要续接、记忆脱敏/原子写、offload 去重、GC 干跑/删除、Agent sink 绑定。

## 会话日志:线性链、崩溃修复与投影冻结

- **明确线性语义**:`SessionManager.branch()` 改为只读的 `ancestry(entry_id)`；未知 id 直接 `SessionError`，不再静默回退到最后一条。`_leaf_id` 改名 `_head_id`，文档写明“每个 session 文件是一条链，没有分支游标”。`branch_summary` 仍可读（兼容 pi 会话），但 pirl 不产生它。
- **文件 fork**:新增 `fork_session()` / `SessionManager.fork()` / `pirl fork`。它把 root→目标 entry 的路径复制进新 `.jsonl`，header 记 `parentSession`，entry id 与 `parentId` 保持不变，因此 `context_edit`/`firstKeptEntryId` 在新文件里仍然可解析；源文件不动，新文件继续单链追加。
- **崩溃修复**:`SessionStore.load_report()` 区分尾部撕裂与中间损坏。尾部半条（没有终止换行）截断到最后一条完整记录并追加 `interrupted` entry（`droppedBytes`）；中间坏行仍抛 `SessionError`。`open()` 走同一条加载路径，所以修复对所有入口一致。
- **持久化屏障**:新增 `SessionStore.sync()` / `SessionManager.sync()`；Agent 在每个 step 末尾、compaction 落盘后、以及最终答复后各调一次 fsync，避免每条 entry 都付同步成本。
- **投影参数冻结**:新增 `projection` entry（`ContextManager.projection_settings()`），会话首次运行时写入 `maxInlineChars`/`dedupe`/`keepRecent`/`keepRecentTokens`；之后的渲染一律使用记录值，换 CLI 参数不会改写已发送字节。`_reduce_observations()` 去掉“距尾部 keep_recent 条”这一位置条件：小写入正文不再因为变老而被追溯外置，只有超过阈值的正文才外置。
- **compaction 文案统一**:新增 `compaction_content()`，`ContextView` 和 `entry_messages()` 共用同一渲染。修复了发送当步写 `(kept tail follows)`、下次重建写 `(kept from entry X)` 导致的字节漂移；fallback 也走同一函数。
- **审计哈希**:`append_model_request()` 生成 `storedHash`（落盘脱敏副本）和 `redacted` 标记，保留 `requestHash`（原始请求）。`replay()` 校验 `storedHash`，并统计 `redactedRequests`；此前 `requestHash` 基于未脱敏字节、日志存脱敏副本，replay 无法自证。

## 评测任务集:3 → 30

- 新增 27 个 fixture,覆盖 9 类任务:单文件单元测试修复、真实 bug、多文件修改、新功能、重构、边界条件、类型错误、配置/依赖、以及"没有 bug 不要改"的陷阱。全部为小仓库 + pytest,`--validate` 可在不调用模型的情况下验证每题的期望行为。
- 驱动新增 `guard`:清单可指定不可修改的文件 glob(默认测试文件);改写/删除/新增受保护文件即判 `resolved=false` 并计入 `guard_violations`,堵住"改测试让它通过"。
- 驱动新增 `verify_before`(fail/pass/any) 与 `--validate`:逐题物化 fixture、跑 verify、比对期望,几秒内发现坏 fixture;新增 `run_verify_command` 统一打分命令执行。
- 27 个新 fixture 都做过双向检查:修复前 verify 必须失败,套用参考修复后 pytest 必须全绿。
- 驱动新增 `--executor` / `--allow-unsafe-execution` / `--no-bash` 透传给 `pirl run`,并把当前解释器目录放到子进程 `PATH` 首位:服务器/容器里没有 bubblewrap 或没激活 venv 时也能跑评测。
- 评测增加 agent 行为指标:从 session journal 统计 `tool_calls/tool_errors/finish_calls/finish_rejections/compactions`,summary 给出 `tool_error_rate` 与 `mean_tool_calls`。resolve 饱和时用这些指标比较 agent 版本,而不是继续加模型难度。
- 30 题全量实跑 30/30 后做的评分加固:默认保护 `conftest.py`/`sitecustomize.py`/`usercustomize.py`(防 pytest hook 注入),summary 增加 `by_tag` 分类通过率;文档明确这套题是已饱和的冒烟/回归集,不做模型比较。
- 试跑发现 WSL 上默认 bwrap 会隐藏 `/home`,仓库/venv 在 `/home` 下时 sandbox 里没有 `python`/`pytest`,finish 会被 verify 一直驳回;评测文档改为显式推荐 `--executor direct --allow-unsafe-execution`(fixture 受信任)。
- 修复复用 `--workdir` 时每个 trial 在 `materialize` 处报 `File exists`、summary 全零的问题:现在每个 trial 先重建自己的 slot;失败 trial 会打印可读原因(`harness error` / `pirl:` / provider 行),summary 增加 `harness_errors`。
- 修复真实试跑暴露的写盘崩溃:`results.jsonl` 的 `session` 字段之前存的是 `Path`,不是 JSON 可序列化类型,任何真实 trial 结束写结果时都会 `TypeError`;改为 `latest_session()` 返回字符串并补回归测试。

## Vague 任务集：oracle 黑盒版

- vague 三题从"规则写在 README"改为**黑盒 oracle**：`eval/oracles.py` 在 trial 内起本地 HTTP 服务，`GET /` 只给接口 schema，规则只体现在输入/输出；工作区没有 oracle 源码。
- 新增 `PIRL_ALLOW_LOCAL_HTTP` 策略开关：仅放行 localhost 的 `curl $ORACLE_URL`；`curl`/`python urllib` 探测归类为只读，不触发 no-progress；支持 `--no-progress-limit` 与 task 级 `agent_args` 放松探索型任务的守卫。
- 修复 oracle `capacity=0` 时 `popitem` 崩溃。
- 实测暴露出探索型任务与"无文件进展"守卫的冲突：pricing 多次在探测后、改文件前被守卫终止（config 曾通过）。结论：探测应作为显式只读证据/工具，而不是靠放宽阈值；当前不把 oracle 分数当作能力结论。

## Vague 任务集与 hidden checks

- `eval/run_eval.py` 新增 `checks` 字段:隐藏验收测试放在清单之外,agent 结束后才拷进工作区跑 pytest,任一失败即 `resolved=false`;`summary` 增加 `hidden_checks_passed/total`,`--validate` 也会跑隐藏测试(修复前必红)。
- 新增 `eval/tasks-vague.jsonl` + 3 个 fixture(`vague-pricing`/`vague-config`/`vague-cache`):工作区没有目标测试,prompt 只描述症状,精确规则放在仓库 README 里;`eval/validate_vague.py` 验证参考修复前后 hidden checks 的失败/通过。
- 实测 3/3 resolved(均值 8 步、cache 64%、约 $0.009),日志显示模型都先读 README。结论:"有界模糊 + 可发现文档"仍在强模型能力内;真正要压出失败,需要规则不可直接读到、需求冲突或交互式澄清。

## Hard 任务集与成本/缓存指标

- 新增 `eval/tasks-hard.jsonl` + 6 个 hard fixture(`hard-pricing`/`hard-inventory`/`hard-textpipe`/`hard-config`/`hard-cache`/`hard-refactor`):每题 3~5 个文件、多个规则联动或跨模块重构;`eval/validate_hard.py` 套参考实现校验"修复前全红、修复后全绿"。
- 驱动新增每 trial 的缓存与成本记录:解析 provider usage 的 `prompt_cache_hit_tokens`/`prompt_cache_miss_tokens`(兼容 OpenAI `prompt_tokens_details.cached_tokens`),记录 `cache_hit_rate` 与 `cost_usd`;`--input-cost-per-1k`/`--output-cost-per-1k`/`--cache-hit-cost-per-1k` 支持缓存命中单独计价,summary 增加 `cache_hit_rate`/`total_cost_usd`/`mean_cost_usd`,表格增加 `cache%`/`cost$` 列。
- `Usage` 增加缓存字段并贯通 agent/session/run record/`[usage]` 日志;`pirl run` 新增 `--cache-hit-cost-per-1k`。
- 实测(DeepSeek-V4.1-Flash):hard 集 6/6 resolved,均值 8.2 步、cache 命中 71%、总计约 $0.016;diff 均为 2~3 个源码文件,测试文件零改动。

## 自进化 skill 的真实迁移实验

- 修正学习触发链路两处真 bug:①循环守卫收尾(no new evidence / max steps exceeded)此前以 `verification_failed=False` 关闭,既让 run record 谎报 `verified: true`,也让 `SkillLearningPlugin` 直接跳过该失败;新增 `Agent._close_stuck`,收尾时跑一次 verifier(与 rejected finish 同语义)。②失败签名此前把整条 trace 也哈希进去,同一种卡死在真实 run 里尾部并不稳定(`bash,bash` / `write_file,bash,read_file` / `bash,bash,bash`),永远凑不满阈值;现在只按失败类签名(守卫统一为 `stuck`,`finish(success=false)` 为 `gave-up`),ledger 仍按 workspace 隔离。
- 迁移实验驱动侧修正:B 阶段此前只跑 1 次 seed,阈值 3 结构上不可能达到;现在同一 workspace 重放(`--learn-attempts`,默认 5,阈值固定为生产默认 3),命中 candidate/error 即停。空的 `[self-gen]` 记为 `not-triggered` 而不是 `error`;没产出 candidate 时默认非零退出(`--allow-no-candidate` 放宽),`transfer_gain` 在没有激活 skill 时显式标注不可归因,避免把单次波动当成正迁移。
- 生成器现在能看到工具**返回内容**:`ToolCall` 增加 `result`(截断到 400 字符并过 `redact_text`),`evidence_preview` 取结果头部(与进度显示用尾部一行的 `result_preview` 相反),run record 一并保存,`_render_trace` 渲染成 `←` 行。此前生成器只看得到工具名和参数,读到的源码和失败的断言都看不到,只能猜项目约定——这也解释了 `slug` 族候选为何把「丢弃非 ASCII」改成音译。
- 迁移实验新增 `--learn-mode distill`:只跑 1 次 seed 且用族里真实的 verify(不再伪造失败),把这次 trace 显式交给真实 generator,再走同一条 gate。原因是 `trigger` 模式的「失败」是 `--verify` 强制造出来的,C 阶段增益无法归因;要测收益必须用 `distill`。`trigger` 仍是默认,继续覆盖机制本身。
- 修 `_extract_json` 的围栏误判:`re.search(r"```(?:json)?...(.*?)```")` 会匹配到
  proposal **markdown body 内部**的代码块,把 JSON 截断,导致「模型输出其实是合法 JSON 却被判不可解析」。
  `distill` 首轮全量三族因此全部记 `error`(生成的 duration/money 提案重新解析均成功)。现在只在整段输出
  确实被围栏包住时才剥离围栏,并改用带字符串/转义感知的括号配平取第一个对象;未闭合的 JSON 会明确报
  `unterminated`。
- 评测题库扩容:每族 held-out 从 2 题加到 **5 题**(共 15),新题专挑易错的家族约定——路径分段
  后逐段 slug 化、非 ASCII 作分隔符、紧凑时长缺单位/零值非法、`Decimal + ROUND_HALF_UP` 的 half-up
  边界、余数分配顺序等;题目本身经 `eval.validate_families` 双向校验(改前必败、参考实现必过),参考实现
  移到 `eval/families/reference/` 以免再往校验脚本里塞转义字符串。
- 驱动支持 `--repeats R`(A/C 各重测 R 轮、每题每轮独立 workspace)、**配对统计**
  (`paired_improved/regressed/tied` + 双侧精确符号检验 `sign_test_p`)和 **skill digest**
  (`skill_digest`/`skill_version`,确认结果归因到哪一份被激活的字节)。配对统计是因为实测同配置两次
  跑出 +0.333 与 +0.167,单看 resolve 差等于在比基线运气。
- `distill` 扩容后实测(3 族 × 5 题 = 15 题,`--repeats 2` = 30 组配对):3/3 candidate、hidden
  全过、`gate_false_accept=0`、`adoption_rate=1.0`(30 次检索 / 26 次采纳);resolve 0.500→0.900
  (`transfer_gain=+0.400`,可归因),**配对 improved=12 / regressed=0 / tied=18,符号检验 p=0.0005**,
  steps -32.0%、tokens -39.2%。新加的硬题贡献了主要信号(slug 的 tags/paths/campaigns 基线 6/6 全败、
  带 skill 6/6 全过),money 仍有 2 题两边都不过——skill 不是万能,按族看比看加总更重要。
- `distill` 全量实测(3 族 / 6 held-out):3/3 candidate、hidden 全过、`gate_false_accept=0`、
  `adoption_rate=1.0`(6 次检索 / 5 次采纳);resolve 0.500→0.833(`transfer_gain=+0.333`,
  可归因),steps -31.3%、tokens -32.0%。单项看 slug 从 2/2 退到 1/2(skill 被过度套用),
  是负迁移的真实样本;每族仅 2 题,只能当方向性证据。同一批题在 `trigger` 模式下因为失败是伪造的,
  这些增益无法归因——这就是新增 `distill` 的原因。
- 生成器重试落地:文档一直写着「非法 JSON 自动重试一次」,但 `generator_from_client` 里并没有;现在 `attempts=2` 真正重试,并把最后一次未解析的原始输出写到 `<learn-slot>/generator-raw.txt`,`ValueError` 带上尝试次数。迁移实验的 `distill` 模式第一次跑就撞上模型返回非 JSON,没有重试时直接记 `error`——这也是为什么该路径必须共用同一条生成器。另补 `main()` 退出码回归测试(candidate 才 0,`--allow-no-candidate` 放宽)。
- 生成器契约补全:`scripts/run` 的评测协议(无参数运行、case 输入走 stdin、stdout 与 expected 比对)此前没写进提示词,模型自创 `--file/--source` CLI,导致独立用例 8/8 全挂;现写进 `PROPOSAL_CONTRACT` 并加回归测试。

- 新增 `eval/skillevolve_transfer.py`:A(基线)/B(学习)/C(迁移)+ control 四阶段真实模型实验。3 个族(`slug`/`duration`/`money`),每族 1 个 seed、2 个 held-out、1 个共享 control;held-out 测试放在工作区外、跑完才注入,agent 无法读题。
- 学习阶段把真实 seed trace 交给真实 generator;提案 name/description 固定为族配置保证路由;evaluator bank(8 条)决定 candidate,再用 gate 没见过的 hidden bank(4 条)测泛化,之后模拟人工 activate,再用同一 store 跑 held-out。
- 指标:`learn_rate`、`gate_false_accept`、`transfer_gain`、`efficiency_gain_steps/tokens`、`negative_transfer`、`adoption_rate`、`retrievals`/`applications`,写入 `transfer-summary.json`。
- `SkillEvaluator` 重叠语义调整:与生成样例重叠的 bank case 不再直接判死,而是从独立样本中剔除;剩余不足 `min_cases` 才拒绝。避免隐藏 bank 与模型自写样例偶然同输入造成误杀,同时保留"不能拿自写样例充数"的性质。
- 迁移实验的健壮性:生成器偶发非法/截断 JSON 时自动重试一次,仍失败则记 `generation_errors` 并非零退出;保留 `<learn-slot>/generator-raw.txt` 便于排查。首轮实测(单族)显示 baseline 已 2/2,skill 被采纳但只增加开销,`transfer_gain=0`——文档补充"这三族对强模型太简单,要看收益需给 baseline 留失败空间"。
- `generate._render_trace` 现在带上工具参数(截断):生成器能看到 `write_file`/`apply_patch` 写入的代码,而不是只有工具名,自生成 skill 的质量不再被提示词卡死。

## 自进化 skill 的门禁评测(零 token)

- 新增 `eval/skillevolve.py`:14 个带标签提案驱动真实 `SelfGenLoop + SkillEvaluator + SkillStore`。好提案必须进 candidate 并继续通过 **gate 没见过的 hidden 用例**;坏提案按失败模式逐一拒绝(自测过拟合、输出错误、prompt injection、`curl|sh`、缺用例库、`origin=generator`、仅 2 条、与生成样例输入重叠、破坏 pin 用例的 v2);同时验证篡改候选拒绝激活、`rollback` 回 v1、正确 revise 版本号 +1。
- 输出 `false_accept`(坏提案放行,必须 0)、`good_rejected`、`hidden` 通过率;`tests/test_skillevolve.py` 把它纳入 pytest。
- `eval/README.md` 补了第三层真实迁移实验协议:任务族 seed/held-out 划分、评测方 hidden bank、A/B/C 三阶段与 `learn_rate`/`transfer_gain`/`efficiency_gain`/`negative_transfer`/`adoption_rate` 指标。

## Agent harness 自检(零 token)

- 新增 `eval/selfcheck.py`:用脚本化 `ModelProvider` 驱动真实 `Agent`,不访问网络、不消耗 token,覆盖 12 项 agent 机制:finish 验证门(拒绝假成功/放行真成功)、重复工具调用守卫与步数上限、路径/`.pirl`/工作区外 shell 隔离、取消、runtime 预算、provider 429 重试、测试与 `conftest.py`/`sitecustomize.py` 篡改检测、上下文压缩落 journal、session 恢复、git snapshot/restore。
- 新增 `tests/test_selfcheck.py`:整套自检纳入 pytest,agent 行为变化会直接让 CI 失败。
- 自检抓到一个真实 bug:`git_safety.snapshot()` 用 `_git(...).strip()` 取 `git diff --binary`,尾部换行被剥掉,多行脏补丁在 `restore()` 时 `git apply` 报 `corrupt patch`;改为 patch 保留原始输出并加回归测试。

## 自生成 skill 的验证闭环(防自我欺骗)

- 新增 `pirl/skill_audit.py`:对 `SKILL.md` + `scripts/` 做**执行前**静态审计(指令劫持、破坏性命令、`curl|sh`、凭据读取/外泄、setuid、隐藏 Unicode),`block` 级发现直接拒绝;`skill_digest` 提供稳定的整树 SHA-256,作为版本 pin 的原语。
- 新增 `pirl/skill_eval.py`:`IndependentCaseBank` 把评测方用例放在 `<skills root>/evaluator/<name>/`(`cases.jsonl` + `origin/author` manifest),循环永不写入;`origin=generator` 的库直接拒绝。`SkillEvaluator` 依次检查安全审计 → 用例库 → 剔除与生成样例重叠的用例 → 剩余独立样本数(`PIRL_SKILL_MIN_CASES`,默认 5)→ 独立用例 → 当前 pin 版本用例回归。
- `Proposal.verify` 改为"先审计、再执行",并把 `run_case` 的 cwd 固定到 skill 目录、`HOME`/`TMPDIR` 指向该目录、剥掉 `*_API_KEY`/`*TOKEN*`/`PIRL_*` 等环境变量。
- `SkillStore` 增加 `versions/<name>/v<N>/` 不可变快照与 `v<N>.json` 证据(digest / cases / audit / evaluation)、`digest` pin、`verify_integrity`、`previous_version`、`rolled_back_from`、`rollback`、`baseline_cases`;`activate` 重审 + 校验 digest;被拒提案落在 `failed/<name>/`。
- `SelfGenLoop` 增加 `evaluator` 门(缺库/评测失败不会退化成只看自写 tests);`pirl run` 默认接 `SkillEvaluator(store)` 且要求独立验证。
- CLI:`pirl audit`、`pirl cases ls|add`、`pirl versions`、`pirl rollback`、`pirl verify --independent`。
- 测试:新增 `tests/test_skill_audit.py`、`tests/test_skill_eval.py`、`tests/test_skill_gate.py`(证明审计在执行前拦截),并给 lifecycle/loop 补版本 pin、篡改拒绝、回滚、无库拒绝、危险提案拒绝等用例;全量 `422 passed`。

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
