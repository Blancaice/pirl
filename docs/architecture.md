# pirl 内部设计

本文记录 pirl 的实现细节与设计取舍。入口、安装和用法见 [README](../README.md)。

## 设计目标

- **只用 PyYAML**：不引入框架，gitignore 匹配器、LLM 客户端、渲染层都自己实现。
- **skill 是一等公民**：磁盘格式、发现规则、校验、渐进式披露都有明确契约。
- **自生成必须有独立裁判**：生成器不能给自己打分，晋升看评测方的留出用例。
- **运行时可恢复、可审计**：会话是 append-only 日志，请求、工具调用、版本变更都留痕。
- **默认安全**：执行默认走 bubblewrap 沙箱；没有沙箱就拒绝执行，而不是静默降级。

## 一、Skill 系统（Part A）

| 清单项 | 实现 |
|---|---|
| A1 磁盘格式 | `SKILL.md` frontmatter 契约（`name` / `description` / `disable-model-invocation`） |
| A2 数据模型 | `Skill` frozen dataclass：`name/description/path/base_dir/source/disable_model_invocation` |
| A3 发现规则 | 含 `SKILL.md` 的目录即 skill 根，不再下钻；尊重 `.gitignore/.ignore/.fdignore`；跳过点目录与 `__pycache__/.venv/.git/node_modules`；symlink 用 realpath 去重；名字冲突先到先得，后者仅 warning |
| A4 校验 | name 匹配 `[a-z0-9-]+`、≤64 字符、无头尾 `-`、无连续 `--`；description 必填且 ≤1024；校验失败只 warning，不 fatal；缺 description 直接跳过；frontmatter 解析失败 warning |
| A5 渐进披露 | system prompt 只放 `name + description + location`；`disable-model-invocation=true` 不进 prompt；`/skill:name args` 展开成 `<skill>` 块 |

发现结果是排序后的稳定列表，同一份目录在多次运行中产生相同的 prompt 前缀——这是
prompt cache 能命中的前提之一。

## 二、自生成闭环（Part B）

```
draft ──验证通过──▶ candidate ──人工激活──▶ active ──退化/闲置──▶ retired
   └─验证失败→ failed/    (候选)              (进 available_skills)   (退出池)
```

| 清单项 | 实现 |
|---|---|
| B1 状态机 | 四态用**目录**承载：`~/.pirl/skills/{active,candidate,retired}`；另有 `failed/`（被拒提案复盘）、`evaluator/`（评测方用例）、`versions/`（快照）；激活 = 移动文件 |
| B2 注册表 | `SkillRecord` + 侧车 `skill-registry.json`：状态/版本/效用统计，以及 `digest`、`verified_cases`、`previous_version`、`rolled_back_from`、audit 摘要等 pin 字段 |
| B3 触发源 | 只在 **verifier 判定的 task 失败** 时生成：失败签名累计到阈值（默认 3），或同一条非只读操作重复 3 次立即触发；成功轨迹不生成 |
| B4 提案 | 生成 skill = 生成目录：`SKILL.md` + `scripts/` + `tests/case_N.{in,out}`（3~5 条留出样例） |
| B5 验证门 | 两层：提案自带 `tests/` 只做**冒烟**（生成器自评）；晋升必须过**评测方留出用例库** `evaluator/<name>/`（重叠用例剔除后仍需 ≥5 条独立样本）与**旧版本回归** |
| B5' 安全审计 | 执行任何 `scripts/run` 之前先扫 `SKILL.md` + `scripts/`：指令劫持、破坏性命令、下载后管道执行、凭据外泄、隐藏 Unicode；`block` 级发现直接拒绝 |
| B5'' 版本 pin | 每次晋升把字节快照到 `versions/<name>/v<N>/` 并记 SHA-256；激活校验 digest，不匹配拒绝；`rollback` 按版本号恢复 |
| B6 闭环 | `on_run_end` → 提案 → 审计 → 冒烟 → 独立评测/回归 → candidate（失败进 `failed/`）；`activate` 人工；`on_retrieve/on_apply` 计数；`periodic_retire` 退役 |

### 独立评测：让 skill 不能给自己打分

生成器同时写 skill 和 `tests/` 时，`verify()` 只证明"两者一致"，不能证明泛化。晋升判定因此移到评测方：

- **用例库不归模型**：`<skills root>/evaluator/<name>/cases.jsonl` + 带 `origin/author` 的 `manifest.json`；`origin=generator` 的库直接拒绝，循环从不写这个目录。
- **最小样本与去重**：默认 ≥5 条独立用例（`PIRL_SKILL_MIN_CASES` 可调）；与提案自带样例**输入重叠**的用例不计入独立样本，剔除后不足 5 条才拒绝——既防止拿生成器的例子充数，又不因偶然同输入误杀。
- **回归比较**：新版本必须继续通过当前 pin 版本当初通过的用例（存在版本快照里），即使评测库后来被改写。
- **执行前审计**：危险内容在跑任何生成脚本之前拦截；晋升、激活、回滚都会重审。
- **可回滚**：`versions/` 保留每一版，激活前后都可用 `pirl rollback` 回到上一版。

## 三、Agent 运行时

`Agent` 负责模型—工具循环、完成协议、取消、压缩和 checkpoint 回调：

- **工具集**：`read_file` / `write_file` / `apply_patch` / `list_files` / `search`，以及唯一的执行工具 `bash({"command": ...})`。模型只看到一套执行原语，`exec(argv)` 仅作为宿主内部通道保留（验证器、插件）。
- **完成协议**：模型给出纯文本答复视为 success，或调用 `finish`（`success` true/false）；`--verify` 会用退出码给 `finish(success=true)` 加一道门。
- **并发**：同一轮里的多个只读工具或 `bash` 并发执行（`max_tool_workers`，默认 4）；`write_file`/`apply_patch` 仍串行，混入写调用的批次整体串行。
- **循环守卫常开**：重复调用、无新证据、无文件进展都会先给一次转向提示，再犯即终止；`--max-steps` 只是外层上限。
- **预算**：总 token、运行时间、工具调用数、费用和停滞检测共同构成运行边界。
- **路径边界**：所有路径先 `resolve()` 再判断是否在工作区内（绝对路径、`~`/`$HOME`、`..` 一致处理），bash 命令里的路径 token 走同一套规则。
- **只读根**：文件工具在工作区外额外承认全局 `~/.pirl/skills/active` 与项目 `<cwd>/.pirl/skills` 两个只读根，`bash cat` 同样可读；写入仍走生命周期命令。
- **`.pirl/` 对模型不可见**：文件工具拒绝读写 `.pirl/`，`list_files`/`search` 跳过它，避免模型把历史日志当成任务线索。

## 四、会话、上下文与压缩

- **Append-only journal**：`.pirl/sessions/<ts>_<id>.jsonl` 是唯一事实来源——消息、compaction 边界、context edit、模型切换、usage 全部追加写入，永不重写。一次会话是一条时间线，写入永远接到当前 head。
- **文件级 fork**：从旧消息重新开始用 `pirl fork`（复制 root→entry 路径到新文件，header 记 `parentSession`）；只让某条消息从模型视图消失用 `context_edit`。两者都不破坏“每个 session 文件是一条链”。
- **三层压缩**：
  - L1：大输出与大写入正文按哈希外置到 `.pirl/objects/`，可重新取回；
  - L2：重复观察折叠为 `dedupe=True` 显式开关（**默认关**，因为重写更早消息会让 prompt cache 失效）；
  - L3：仅在 `window - reserveTokens` 高水位后用 LLM 蒸馏旧轨迹。
  切点、token 计数、边界全部确定，只有摘要文本来自模型；摘要失败一律拒绝落盘并退回确定性有界尾部。
- **前缀字节稳定**：已发送过的消息在后续请求中渲染为相同字节，除非一次 compaction 整段替换。渲染参数在会话第一次运行时冻结成 `projection` entry，之后即使 CLI 换参数也沿用旧值。
- **崩溃可恢复**：崩在写盘中间只会留下一个没有换行的半条记录；`SessionStore.load_report()` 区分**尾部撕裂**与真正的中间损坏——尾部半条丢弃并追加 `interrupted` 审计 entry，中间损坏仍然报 `SessionError`。
- **版本可迁移**：header 版本比当前新则拒绝；比当前旧则在内存中做确定性迁移并追加 `migration` entry，迁移 id 由内容+序号哈希得到，重复加载不会漂移。
- **请求可重建**：`runtime_identity` 保存脱敏后的 system prompt 全文、toolSchema、requestParams；每条 `model_request` 记录 `base + appended` 差量，`replay()` 展开并校验哈希。
- **对象库可 GC**：`pirl gc --cwd <dir>` 报告孤儿 blob，`--apply` 才删除；blob 写入用临时文件 + `os.replace`。
- **锁**：注册表读-改-写与 session append 都包在 `fcntl` 建议锁里；append 在锁内校验 head，第二个写者会收到明确的 `SessionError`。

## 五、执行与沙箱

模型只调用一个执行工具 `bash`；执行后端由 `--executor` 选择：

| 后端 | 行为 |
|---|---|
| `auto`（默认） | 有 bubblewrap 就用 bwrap 沙箱；没有则拒绝执行 |
| `sandbox` | 强制要求 bwrap，缺了直接退出 |
| `direct` | 宿主权限执行（旧行为，显式选择才启用） |
| `none` | 禁止执行 |
| 插件名 | 通过 entry point 加载第三方执行器 |

bwrap 后端的实际边界：

- `/` 只读挂载，**只有 workspace 可写**——`touch /etc/x` 得到 `Read-only file system`；
- 私有 `/tmp`：每个 workspace 一个 `.pirl/sandbox-tmp`，命令之间持久，但不暴露宿主 `/tmp`；
- 独立 mount/PID namespace + `--die-with-parent`，超时一并清理；
- **网络默认关闭**，`PIRL_SANDBOX_NETWORK=1` 才显式开启；
- 技能只读根按需 ro-bind，`bash cat <skill>` 仍可读。

`ExecutionPolicy` 只是命令文本上的词法护栏（防手滑，`python -c "shutil.rmtree(...)"` 能绕），真正的写入边界来自 bwrap 的内核挂载。`--approval` 只作用于后端托管执行：沙箱里默认 `auto`，宿主 `direct` 下默认 `on-request`。

第三方包可通过 entry point 注册执行器：

```toml
[project.entry-points."pirl.executors"]
docker = "my_pirl_plugin:create_executor"
```

factory 接收已解析的 workspace `Path`，返回实现 `Executor` 协议的对象；只有用户显式 `--executor docker` 时才加载。

## 六、Harness 与协议

`pirl.harness.TaskHarness` 负责任务生命周期：workspace snapshot、run memory 和 `RunRecord` 产物。`TaskSpec` 是 CLI、benchmark runner 和 replay driver 共用的任务边界。

`pirl.protocols` 提供 `ModelProvider`、`ToolProvider`、`Verifier`、`EventSink`、`CheckpointWriter` 等结构化接口；skill、self-generation、memory、git safety 和 eval 都是可注入的外围能力，不参与 Agent kernel 的完成判定。

## 七、与参考实现的差异

设计参考了 pi（TypeScript coding agent）的 skill 机制，Python 实现上有意做了这些取舍：

- 依赖只用 PyYAML；gitignore 匹配器自实现（注释/取反/锚定/目录限定/`*`/`?`/`**`/字符类）。
- 额外跳过 `__pycache__`/`.venv`/`.git`/`.pytest_cache`。
- 配置目录用 `.pirl`。
- **不支持单文件 Markdown skill**：只认目录 + `SKILL.md`（目录形式本身就是可移植形式）。
- 自生成闭环是新增部分：四态生命周期、双层验证门（冒烟 + 独立用例 + 回归）、执行前安全审计、版本快照/pin/rollback、效用注册表、退役机制、触发源。

## 八、风险护栏

- **skill 噪声爆炸** → `periodic_retire` 退役/裁剪。
- **自证循环** → 提案自带 `tests/` 只做冒烟；晋升必须过评测方留出用例，不回放成功轨迹。
- **危险 skill 内容** → 执行前静态审计，`block` 级发现直接拒绝；晋升/激活/回滚都重审。
- **坏版本上线** → 每次晋升存不可变快照 + SHA-256 pin；激活校验 digest；`pirl rollback` 按版本号恢复。
- **上下文膨胀** → 渐进式披露 + 三层压缩。
- **漂移** → `Proposal.from_dir` + `verify` 支持定期重验证。
- **奖励黑客** → 高风险 skill 永远走 `activate` 人工审核；评测集用 `guard` 防止改测试。
- **探索型任务被守卫误杀** → `--no-progress-limit` 放宽；长期方案是把探测记为只读证据。

## 九、已知边界

- **并发写注册表**：`fcntl` 建议锁在无 `fcntl` 的主机（Windows）退化为原子替换 + 单进程假设。
- **draft 记录是审计轨迹**：`reject()` 会为被丢弃的提案留一条 `status="draft"` 记录，`periodic_retire` 不清理，长期运行会累积。
- **评测集的饱和**：30 题/6 hard 对强模型基本全过；vague oracle 题仍在解决守卫交互。评测分数用于回归，不适合单独当能力结论。
- **成本与缓存**：成本依赖调用方给出的单价；provider 不返回缓存字段时 cache 记为 0。
- **沙箱依赖内核支持**：无 user namespace 的环境（部分容器）无法使用 bwrap，只能显式降级到 `direct`。
