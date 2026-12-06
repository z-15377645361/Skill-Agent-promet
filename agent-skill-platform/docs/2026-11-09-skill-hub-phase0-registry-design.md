# Skill Hub Phase 0 —— Registry 落地设计

> 状态：可实现设计稿（本文件只设计，不含实现）
> 日期：2026-11-09
> 上游：`docs/2026-06-10-skill-hub-management-platform-design.md`（总设计，Phase 0 定义见其 §10）
> 关联：`docs/2026-06-19-skill-version-evolution-for-existing-sessions-design.md`（会话级 pin 属 Phase 1）
> 基线：`main` @ `87ef28f`，工作树有 10 处未提交改动（`metadata.toml`、`generate_projects.py`、`audit.py`、`travel-planner` 等），本设计以运行中的代码为准。

---

## 0. 阅读指南

| 章节 | 内容 | 读者 |
|---|---|---|
| 1 | 现状与契约事实：runtime 已经实现的 pull 协议，以及设计稿与代码之间的三处硬缺口 | 决定范围的人 |
| 2 | 方案设计：服务形态、数据模型、artifact 格式、发布与硬门、存储取舍、分发契约、runtime 改动、安全 | 架构评审 |
| 3 | 详细设计：DDL、状态机、目录树、逐端点接口、配置、部署、迁移、验收 | 实现者 |
| 4 | 开发任务：15 个任务、7 个批次、关键路径与可执行验收 | 排期 |
| 5 | 风险与开放问题（每条都指向它阻塞的任务） | 决策者 |
| 附录 A | Phase 0 检查项 → 任务覆盖矩阵 | 全员 |
| 附录 B | runtime 客户端行为 → Hub 实现 → 验收用例 逐条对照 | 实现者、测试 |

一句话结论：**runtime 侧的 pull 契约已经存在且可验收，Phase 0 的全部工作量在 Hub 服务本身；但直接照总设计实现会在“拉下来却不生效”和“覆盖手写 skill”两个点上失败，本设计把这两处显式补上。**

---

## 1. 现状与契约事实

### 1.1 技术栈（实测，非 lockfile 断言）

| 组件 | 实测版本 | 说明 |
|---|---|---|
| Python | 3.14.9 | `.venv` 实际解释器；`pyproject.toml` 声明 `>=3.12` |
| FastAPI | 0.136.1 | Hub 与 runtime 同栈，可直接复用 pydantic 校验模块 |
| uvicorn | 0.44.0 | 两个进程各自监听（runtime 8000，Hub 8100） |
| claude-agent-sdk | 0.1.80 | 仅 runtime 使用；Hub 不依赖 SDK |
| Node.js | v22.14.0 | CLI 子进程运行时，与 Hub 无关 |
| SQLite | stdlib `sqlite3` | runtime 已用其存 session/resource（WAL），Hub 复用同一模式 |

### 1.2 runtime 已实现的 pull 契约（Hub 必须逐条满足）

下表全部来自 `src/skill_hub_pull.py` 与 `src/api/app.py` 的实际代码，不是设计意图。

| 约束 | 代码位置 | 对 Hub 的硬要求 |
|---|---|---|
| 触发时机 | `src/api/app.py:427-437`（lifespan，`regenerate_all` 之前） | 必须在启动窗口内可服务，否则本次启动不拉 |
| 轮询 | `src/api/app.py:351-388`，默认 300s | 端点需幂等、可高频调用 |
| 解析地址 | `base_url=SKILL_HUB_URL`，`GET /registry/resolve/{channel}` | 路径固定；不得依赖查询参数 |
| 鉴权 | `Authorization: Bearer <SKILL_HUB_TOKEN>`，token 为空则不发头 | 未配 token 的部署必须可用（dev） |
| HTTP 行为 | `timeout=30`、`follow_redirects=False` | 不得 301/308；尾斜杠要能直接命中 |
| 响应形状 | `data.get("skills", {})`，逐项读 `content_hash` / `artifact_url` / `semver` | 少字段即该项被跳过或抛异常 |
| skill 命名 | `skill_id.split("/")[-1]` 作为落地目录名 | `skill_id` 必须是 `<namespace>/<name>`，末段即目录名 |
| artifact 同源 | `_assert_safe_url()`：绝对 URL、http/https、host+port 与 hub 完全一致、黑名单 | artifact 必须由 Hub 自己按 runtime 访问它的同一个 host:port 提供 |
| 完整性 | 对响应 body 做 `sha256` 与 `content_hash` 严格比对，不等则丢弃 | hash 定义必须是“压缩后字节的 sha256” |
| 解包 | `tarfile.open(mode="r:gz")` + `filter="data"` | artifact 必须是 tar.gz，且不含 symlink/hardlink/device |
| 增量 | 目标目录内 `.content_hash` 与解析值相同则跳过 | marker 文件名与内容格式固定 |
| 落地位置 | `_SKILLS_DEST = project_sources/skills/workflow`（`src/skill_hub_pull.py:34`） | Phase 0 不改路径，Hub 侧不能自定义子目录 |
| 失败语义 | 任意异常只 warning，返回 `{}`，不阻断启动 | Hub 停机不能让 runtime 起不来 |

### 1.3 设计稿与代码的三处硬缺口

| 设计稿声称 | 代码现状 | 对范围的影响 |
|---|---|---|
| “registry 成为 skill 的 source of truth，runtime 侧由 channel/pin 决定注册”（总设计 §1） | `generate_projects` 只遍历 `metadata.toml` 的 `project.<p>.skills`（`src/generate_projects.py:168-199`）；pull 只落文件，不写注册 | 拉下来的 skill 不会出现在任何 `projects/<p>/.claude/skills/` 里，等于**拉了个寂寞**。必须补绑定桥（T-011），否则 Phase 0 无法验收 |
| “pull 在启动前落地，后续机制无感知”（总设计 §5.2） | pull 对同名目录**无条件替换**：旧目录改名 `.old-<name>` 后删除（`src/skill_hub_pull.py:213-247`），没有“本地是否受管”的判断 | 仓库里手写的 `datavibe`、`travel-planner` 等同名 skill 会被静默抹掉。必须补覆盖守卫（T-010） |
| Phase 0 = 解耦，合规硬门属 Phase 1（总设计 §10） | Hub 服务本体一行代码都不存在 | 工作量全部在 Hub；但**完全无校验的上传端**会把坏 SKILL.md 分发给所有 runtime，故本设计把硬门的 4 项 code-graded 检查提前到 Phase 0（§2.4），其余仍在 Phase 1 |

| “runtime 侧由 channel/pin 决定注册”（总设计 §1） | 路由层还有第二道白名单：`project_declares_skill()` 只认 `metadata.toml`（`src/api/routes/skills.py:56-62`、`src/config.py:342-365`） | 即使 `generate_projects` 生成了项目 skill 目录，HTTP 请求仍会 400「未声明 skill」。绑定必须同时接到路由白名单（T-011 实际范围比原计划大） |

第三处的取舍需要明确记录：这是对总设计排期的**有意调整**，不是遗漏。理由是失败代价不对称——坏包一旦进 `stable`，所有拉取的 runtime 在会话启动时才炸，且没有回滚入口之外的止血手段；而提前的成本约 120 行、全部复用现成模块。

### 1.4 其它会影响设计的代码事实

| 事实 | 位置 | 影响 |
|---|---|---|
| 拉取先于项目生成 | `src/api/app.py:427-437` | Hub 返回的 skill 必须先落地，绑定信息也必须在同一窗口内可见 |
| 后台轮询仅在 hash 变化时 `regenerate_all(clean=False)` | `src/api/app.py:371-388` | 只改绑定、不改内容时不会重新生成项目 → 绑定的变更需重启才生效，需在文档中写明 |
| frontmatter 模型与严格解析器 | `src/api/csip_frontmatter.py:97-216` | Hub 直接 import 复用，不复制逻辑 |
| 严格解析器在 YAML 非 mapping 时抛 `FrontmatterInvalidError`；schema 校验失败返回 `None` 且只写日志 | `src/api/csip_frontmatter.py:190-216` | 硬门不能直接用 `validate_skill_frontmatter()`（拿不到原因），要直接调 `SkillFrontmatter.model_validate` 捕获 `ValidationError` |
| `sanitize_text` 的依赖链只有 stdlib（`audit`/`canary`/`constants`/`skill_registry`） | `src/security/sanitize.py:37-45` | Hub 可以 import `security.sanitize` 复用脱敏，不必复制正则 |
| 无符号链接权限时项目生成退化为复制 | 本机启动日志 `[symlink-fallback]` | 迁移后清空 `projects/` 重建是安全操作，但会丢失软链语义 → 迁移验收要按“复制”形态断言 |

---

## 2. 方案设计

### 2.1 服务形态与放置

**目标**：一个独立部署的 Registry 服务，runtime 只是它的消费者；两者松耦合、可分别发版。

| 能力 | 选择 | 为什么不是别的 |
|---|---|---|
| 代码位置 | 本仓新增 `src/hub/`（monorepo 模块化单体） | 合规硬门要 `import api.csip_frontmatter`，跨仓就要复制 schema 或发版对齐；而单测/CI 共用一套依赖。独立**部署**不等于独立仓库 |
| 进程 | 独立 uvicorn，端口 8100（`src/hub/main.py`） | 与 runtime 同进程会让 Hub 的写接口进入 runtime 的攻击面，也让“Hub 挂了不阻断 runtime”这条契约失效 |
| 存储 | SQLite（WAL）+ 内容寻址文件目录 | 单机、单写者、元数据量小；Postgres 在出现多实例写入前没有收益 |
| artifact | `var/hub/artifacts/<sha256>.tar.gz` | 见 §2.5 |
| 前端 | Phase 0 无 UI，只提供 REST + OpenAPI | 门户是总设计 Phase 3，先有契约再谈界面 |

### 2.2 数据模型

与总设计 §3 的领域模型一致，Phase 0 只落其中五个实体，砍掉 `review_thread`、`eval`、`target_manifests` 三块：

| 实体 | Phase 0 语义 | 与总设计差异 |
|---|---|---|
| `Skill` | 身份 `<namespace>/<name>`，owner 为自由文本 | 无协作者/visibility（无账号体系） |
| `SkillVersion` | 不可变 artifact + semver + 硬门结果 + 状态 | 无 eval 分数、无 provenance/adapted 双树（导入时装成一份） |
| `Channel` | `channel × skill → semver` 指针 + `projects` 绑定 | 增加 `projects`（总设计没有，是实现缺口 1 的补丁） |
| `Submission` | 每次上传一行，含 rejected 的记录 | 只做审计，不承载 review 状态 |
| `AuditEvent` | 写操作的追加日志 | 总设计放在门户审计，Phase 0 先落库 |

**不可变性**：`skill_versions` 行写入后不再修改 `content_hash`；改内容 = 新 semver。回滚 = 把 channel 指针指回旧 semver，历史留 `channel_history`。

### 2.3 artifact 格式（决定性契约）

runtime 解包后**直接**把目标目录当成 skill 目录使用，因此归档布局必须是“内容摊平在根”，不能有外层包裹目录：

```
SKILL.md                 # 必须存在，frontmatter 承载 name/description/csip
references/…             # 可选
scripts/…                # 可选，执行权限归一为 0755
assets/…                 # 可选
```

确定性打包规则（缺一不可，否则同内容会产出不同 hash，导致 runtime 反复重下）：

| 规则 | 取值 | 理由 |
|---|---|---|
| 条目顺序 | 按路径字节序排序 | tar 是流式格式，顺序参与 hash |
| `mtime` | 固定 0 | 检出时间不可参与身份 |
| `uid`/`gid`/`uname`/`gname` | 0 / 空 | 打包机身份不可参与身份 |
| 文件 mode | 0644（脚本 0755） | umask 不可参与身份 |
| gzip 头 | `filename=""`、`mtime=0` | gzip 默认写入时间 |
| 归档格式 | `tar.gz`（`w:gz` 等价的显式 `GzipFile` 包装） | runtime 用 `r:gz` 打开 |
| 排除项 | `.content_hash`、`.old-*`、`__pycache__`、`.git` | 防止反向打包 |

**hash 定义**：`sha256(最终 .tar.gz 字节)`，小写 hex。runtime 对 HTTP body 直接算同一个值（`src/skill_hub_pull.py:179-186`），所以 Hub 必须**逐字节**返回存下来的文件，不能在线重新压缩。

限额（默认值，可配）：压缩后 ≤ 2 MiB、解包后 ≤ 32 MiB、条目 ≤ 500、单路径 ≤ 200 字符。

### 2.4 发布与最小硬门

**目标**：任何进入 channel 的版本都必须是“runtime 能启动会话”的版本。

| 检查 | 实现 | 失败后果 |
|---|---|---|
| 归档结构（根有 `SKILL.md`、无越界路径、无链接/设备、限额） | Hub 自己校验，解包到临时目录 | `rejected` |
| frontmatter 严格解析 | `parse_frontmatter_strict()` | `rejected` |
| frontmatter schema | `SkillFrontmatter.model_validate()` 捕获 `ValidationError` | `rejected` |
| `csip.stages` 结构（id 非空且唯一、gate.kind 合法、outputs 为 basename） | `parse_skill_stages()` / `parse_outputs` 复用 | `rejected` |
| `name` 与 artifact 末段名一致 | Hub 比对 | `rejected`（避免运行期 skill 名与目录名不一致） |

**明确不在 Phase 0**：注入检测、密钥/路径扫描、eval 编排、人工 review、门户。它们对应总设计 Phase 1/2/3，Phase 0 只保证“结构合法”。

**报告脱敏**：reject 响应只回 `check id + 稳定文案`，文案过 `sanitize_text`，不回显 YAML 原文、字段值、内部路径。与 runtime `INJECTION_REJECTED` 不回显关键词的纪律一致（`docs/92.security.md`）。

### 2.5 存储：内容寻址 FS vs git object

总设计选 git object（“白嫖版本化/溯源/回滚”）。本设计**改选内容寻址文件系统**，这是对总设计的第二处有意偏离：

| 维度 | git object | 内容寻址 FS | 结论 |
|---|---|---|---|
| 不可变性 | 是 | 是（文件名即 hash，只写不改） | 平手 |
| 回滚 | channel 指针 | channel 指针 | 平手（回滚不依赖 git） |
| 依赖 | git 二进制/库 + 对象库布局 | 仅 `hashlib` + 目录 | FS 胜 |
| 溯源（谁改了什么） | git log 免费 | `submissions` + `audit_events` | git 略胜，Phase 0 用不上 diff |
| 迁移/备份 | 需 `git gc`/bundle | `cp -r` 即可 | FS 胜 |
| 未来多 target / 双树 | 更适合存树 | 需再加一层 | 推迟 |

结论：Phase 0 用 FS 存储，抽象成 `ArtifactStore` 接口（`put/get/exists/gc`），git 实现留给真正需要双树 provenance 的 Phase 1。**这不是永久决定**，但把依赖降到零。

### 2.6 分发契约

`GET /registry/resolve/{channel}` 在 runtime 期望的三个字段之外，**只增加** `projects` 与 `size_bytes`（runtime 忽略未知字段，已由其 `info["content_hash"]` 取值方式确认）：

```json
{
  "channel": "stable",
  "resolved_at": "2026-11-09T12:34:56Z",
  "skills": {
    "ysinsight/travel-planner": {
      "semver": "1.2.0",
      "content_hash": "c1d6413251a529a5deaa7504da8a5fc897a1304cc13650df6fe49de3c4424c3f",
      "artifact_url": "http://127.0.0.1:8100/artifacts/c1d6413251a529a5deaa7504da8a5fc897a1304cc13650df6fe49de3c4424c3f",
      "size_bytes": 18342,
      "projects": ["smart-voyage"]
    }
  }
}
```

两个必须写进运维手册的点：

1. **同源**：`artifact_url` 的 host+port 必须与 runtime 配置的 `SKILL_HUB_URL` 完全一致，否则 `_assert_safe_url` 直接丢弃该项。Hub 用 `HUB_PUBLIC_URL` 生成绝对地址；未配置时回落到请求的 `Host` 头。反代/容器网络下两者不一致是最常见的“拉取静默为空”。
2. **不重定向**：`follow_redirects=False`，`/artifacts/{hash}` 不能 302 到对象存储，也不能靠补尾斜杠。

### 2.7 runtime 侧的两处最小改动

不改 runtime 也能跑通“下载 + 覆盖”，但那样 Phase 0 的语义是错的（覆盖手写 skill、拉下来不生效）。因此设计两处小补丁，均带单测：

| 补丁 | 位置 | 行为 |
|---|---|---|
| 覆盖守卫 | `src/skill_hub_pull.py`（替换前判断） | 目标目录存在且**没有** `.content_hash` → 跳过并 warning：`skip unmanaged local skill=<name> (set SKILL_HUB_TAKEOVER=1 to adopt)`；`SKILL_HUB_TAKEOVER=1` 时维持现行为 |
| 绑定桥 | `src/skill_hub_pull.py` + `src/hub_bindings.py` + `src/generate_projects.py` + `src/config.py` | pull 成功后原子写 `project_sources/hub_bindings.json`（`{skill_name: [project, …]}`，来源为 resolve 的 `projects`）；`hub_bindings` 是唯一读取方，`generate_projects` 用它把 skill 并入项目 `skills`（与 `metadata.toml` **取并集**），`config.project_declares_skill` 用它放行 HTTP 请求——两处缺一，拉取都不会真正可用 |

绑定桥的失败语义：文件损坏或不存在 → 视为无绑定，行为与今天一致（不阻断）。该文件由 pull 生成，需加入 `.gitignore`（与 `projects/`、`results/` 同列）。轮询中绑定变化不触发 regenerate（只比 hash），需在文档写明“改绑定要重启”，或后续在 `changed` 检测里并入绑定 hash（Phase 1）。

### 2.8 安全模型

| 面 | 措施 |
|---|---|
| 读鉴权 | `HUB_READ_TOKEN`；未设置时仅允许 localhost 访问并打 WARNING（对齐 runtime 的 `API_AUTH_TOKEN` 语义） |
| 写鉴权 | `HUB_WRITE_TOKEN`；独立于读 token，publish/unpublish 必须用写 token |
| 上传面 | 流式写临时文件 + 硬上限（压缩 2 MiB），超限 413；文件名不参与落盘路径 |
| 解包面 | 先自检成员（绝对路径、`..`、链接类型、条目数、单文件大小），再用 `filter="data"` 解包（双保险）；解包在临时目录，校验通过才进 artifacts |
| 出口 | Hub 不发起任何外部请求，无 SSRF 面 |
| 报告 | 一律 `sanitize_text` 后返回/落库 |
| 审计 | 每次写操作追加 `audit_events`（actor 取 token 标签，不落 token 原文） |

---

## 3. 详细设计

### 3.1 DDL

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS skills (
  id          TEXT PRIMARY KEY,             -- '<namespace>/<name>'
  namespace   TEXT NOT NULL,
  name        TEXT NOT NULL,
  owner       TEXT,
  created_at  TEXT NOT NULL,                -- ISO-8601 UTC
  UNIQUE (namespace, name)
);

CREATE TABLE IF NOT EXISTS artifacts (
  content_hash TEXT PRIMARY KEY,            -- sha256 hex of the .tar.gz bytes
  size_bytes   INTEGER NOT NULL,
  media_type   TEXT NOT NULL DEFAULT 'application/gzip',
  created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skill_versions (
  skill_id     TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
  semver       TEXT NOT NULL,
  content_hash TEXT NOT NULL REFERENCES artifacts(content_hash),
  state        TEXT NOT NULL CHECK (state IN ('validated','rejected','published','deprecated')),
  gate_report  TEXT NOT NULL,               -- 已脱敏 JSON
  changelog    TEXT,
  created_by   TEXT,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (skill_id, semver)
);
CREATE INDEX IF NOT EXISTS idx_versions_hash ON skill_versions(content_hash);

CREATE TABLE IF NOT EXISTS channels (
  channel    TEXT NOT NULL,                 -- stable / staging / <custom>
  skill_id   TEXT NOT NULL,
  semver     TEXT NOT NULL,
  projects   TEXT NOT NULL DEFAULT '[]',    -- JSON array，供 runtime 绑定
  updated_at TEXT NOT NULL,
  PRIMARY KEY (channel, skill_id),
  FOREIGN KEY (skill_id, semver) REFERENCES skill_versions(skill_id, semver)
);

CREATE TABLE IF NOT EXISTS channel_history (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  channel     TEXT NOT NULL,
  skill_id    TEXT NOT NULL,
  from_semver TEXT,
  to_semver   TEXT,
  projects    TEXT NOT NULL DEFAULT '[]',
  actor       TEXT,
  reason      TEXT,
  at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
  id           TEXT PRIMARY KEY,            -- uuid4 hex
  skill_id     TEXT NOT NULL,
  semver       TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  state        TEXT NOT NULL,
  gate_report  TEXT NOT NULL,
  actor        TEXT,
  created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
  id     INTEGER PRIMARY KEY AUTOINCREMENT,
  at     TEXT NOT NULL,
  actor  TEXT,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT
);
```

写入顺序（关键）：`artifacts` → `skill_versions` → 提交事务；artifact 文件先落盘（`tmp` + `os.replace`），再写库。任何一步失败都不产生“库里有点、盘上没文件”的状态；反向的孤儿文件由 GC 处理。

### 3.2 状态机（Phase 0 子集）

```
上传 ──▶ gate pass ──▶ validated ──channel 指向──▶ published ──显式弃用──▶ deprecated
   └── gate fail ──▶ rejected（artifact 仍存档，供审计；不可被 channel 指向）
```

约束：`channels` 的 FK 指向 `skill_versions`，由应用层额外校验 `state IN ('validated','published')`；指向 `rejected` 返回 409。`PUT` 成功后把该版本状态置 `published`；被移出全部 channel 或调用 `deprecate` 的版本置 `deprecated`（仅当没有 channel 指向它，否则 409）。

### 3.3 目录树

```
agent-skill-platform/
├── src/hub/
│   ├── main.py            # uvicorn 入口（uvicorn src.hub.main:app --port 8100）
│   ├── app.py             # FastAPI 工厂：auth 中间件、路由、错误处理
│   ├── config.py          # 环境变量解析（含 PUBLIC_URL 校验）
│   ├── db.py              # 连接/事务/DDL 应用（PRAGMA）
│   ├── models.py          # 请求/响应 pydantic 模型
│   ├── store.py           # 领域操作：create_version / set_channel / resolve
│   ├── artifacts.py       # 打包器（确定性）、ArtifactStore、成员自检、GC
│   ├── gate.py            # 硬门：复用 api.csip_frontmatter + security.sanitize
│   └── routes/
│       ├── skills.py      # 版本上传/查询/弃用
│       ├── channels.py    # 指针与历史
│       └── registry.py    # /registry/resolve/{channel}、/artifacts/{hash}、/health
├── src/hub_bindings.py      # 绑定清单读取（generate_projects + config 共用）
├── scripts/hub_import_skills.py
├── scripts/hub_acceptance.sh
├── tests/hub/             # 单测：打包确定性、硬门、端点、鉴权、负例
├── var/hub/               # 运行期数据（gitignore）
│   ├── hub.db
│   └── artifacts/<sha256>.tar.gz
└── Dockerfile.hub
```

### 3.4 接口

鉴权列：`R`=读 token，`W`=写 token，`—`=开放。

| 方法 | 路径 | 鉴权 | 用途 |
|---|---|---|---|
| GET | `/health` | — | 存活探针（含 db 可读） |
| POST | `/api/v1/skills/{namespace}/{name}/versions` | W | 上传 artifact，跑硬门，登记 semver |
| GET | `/api/v1/skills` | R | 列 skill 与各 channel 当前版本 |
| GET | `/api/v1/skills/{namespace}/{name}/versions` | R | 版本列表（含 state 与 gate 摘要） |
| GET | `/api/v1/skills/{namespace}/{name}/versions/{semver}` | R | 单版本详情 |
| POST | `/api/v1/skills/{namespace}/{name}/versions/{semver}/deprecate` | W | 弃用（channel 仍指向则该 channel 拒绝，需先改指针） |
| PUT | `/api/v1/channels/{channel}/entries/{namespace}/{name}` | W | 设置指针 + projects 绑定 |
| DELETE | `/api/v1/channels/{channel}/entries/{namespace}/{name}` | W | 下线该 skill |
| GET | `/api/v1/channels/{channel}` | R | 通道当前内容 |
| GET | `/api/v1/channels/{channel}/history` | R | 指针变更历史（回滚审计） |
| GET | `/registry/resolve/{channel}` | R | **runtime 契约端点** |
| GET | `/artifacts/{content_hash}` | R | artifact 字节流（同源、不重定向） |

**上传**

```
POST /api/v1/skills/ysinsight/travel-planner/versions
Content-Type: multipart/form-data
  file:     travel-planner-1.2.0.tar.gz
  semver:   1.2.0
  changelog: 支持节奏选择
```

201：

```json
{
  "skill_id": "ysinsight/travel-planner",
  "semver": "1.2.0",
  "content_hash": "c1d6413251a529a5deaa7504da8a5fc897a1304cc13650df6fe49de3c4424c3f",
  "state": "validated",
  "gate": {"passed": true, "checks": [{"id": "archive.structure", "ok": true}]}
}
```

422（硬门拒绝，报告已脱敏）：

```json
{
  "skill_id": "ysinsight/travel-planner",
  "semver": "1.3.0",
  "state": "rejected",
  "gate": {"passed": false, "checks": [
    {"id": "frontmatter.schema", "ok": false, "message": "[REDACTED] frontmatter validation failed"}
  ]}
}
```

幂等：同 `skill_id + semver + content_hash` 重复上传返回 200 与既有记录；同 `semver` 不同内容返回 409（不可变版本）。

**设置指针**

```
PUT /api/v1/channels/stable/entries/ysinsight/travel-planner
{"semver": "1.2.0", "projects": ["smart-voyage"], "reason": "initial release"}
```

200 返回 `{"channel":"stable","skill_id":"…","semver":"…","projects":["smart-voyage"],"previous":"1.1.0"}`；`projects` 为空合法（只分发不绑定，靠 `metadata.toml` 注册）。

**artifact**

```
GET /artifacts/c1d6413251a529a5deaa7504da8a5fc897a1304cc13650df6fe49de3c4424c3f
200 OK
Content-Type: application/gzip
Content-Length: 18342
ETag: "c1d6413251a529a5deaa7504da8a5fc897a1304cc13650df6fe49de3c4424c3f"
Cache-Control: public, max-age=31536000, immutable
Content-Disposition: attachment; filename="c1d6413251a529a5deaa7504da8a5fc897a1304cc13650df6fe49de3c4424c3f.tar.gz"
X-Content-Type-Options: nosniff
```

不存在 → 404 `{"error":"artifact_not_found"}`。

### 3.5 配置

```yaml
# src/hub/config.py 读取，均为环境变量
HUB_DB_PATH: var/hub/hub.db            # 相对仓库根
HUB_ARTIFACT_DIR: var/hub/artifacts
HUB_PUBLIC_URL: ""                     # 空 = 用请求 Host 头；必须与 runtime 的 SKILL_HUB_URL 同源
HUB_READ_TOKEN: ""                     # 空 = 仅允许 localhost 访问并 WARNING
HUB_WRITE_TOKEN: ""                    # 空 = 写接口禁用（503），避免误开
HUB_MAX_ARTIFACT_BYTES: 2097152        # 2 MiB 压缩后
HUB_MAX_UNPACKED_BYTES: 33554432       # 32 MiB 解包后
HUB_MAX_ENTRIES: 500
HUB_ALLOWED_CHANNELS: stable,staging   # 白名单；其它 channel 404
```

每个 `*_TOKEN` 都接受 `*_TOKEN_FILE` 变体（文件优先），用于容器 secret 挂载；两者都空时按上表语义处理。

`HUB_WRITE_TOKEN` 的空值语义与读 token 故意不同：读默认可开发，写默认关闭——避免一个空配置把发布面开到局域网上。

### 3.6 部署

```yaml
# docker-compose 片段
services:
  skill-hub:
    build: { context: ., dockerfile: Dockerfile.hub }
    ports: ["8100:8100"]
    environment:
      HUB_PUBLIC_URL: http://skill-hub:8100
      HUB_DB_PATH: /data/hub.db
      HUB_ARTIFACT_DIR: /data/artifacts
      HUB_READ_TOKEN_FILE: /run/secrets/hub_read
      HUB_WRITE_TOKEN_FILE: /run/secrets/hub_write
    volumes: ["hub-data:/data"] 
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8100/health"]
      interval: 30s
volumes: { hub-data: {} }
```

runtime 侧：

```bash
SKILL_HUB_URL=http://skill-hub:8100
SKILL_HUB_TOKEN=<HUB_READ_TOKEN>
SKILL_HUB_CHANNEL=stable
SKILL_HUB_POLL_INTERVAL=300
```

本机联调（Windows）用 `http://127.0.0.1:8100`，`HUB_PUBLIC_URL` 必须同步改成同一个值，否则 artifact 同源校验必然失败。

### 3.7 存量迁移

`scripts/hub_import_skills.py`：

1. 遍历 `project_sources/skills/workflow/*`（跳过 `_` 前缀与无 `SKILL.md` 的目录）；
2. 排除 `.content_hash`/`.old-*`/`__pycache__`/`.git`，按 §2.3 规则确定性打包；
3. `POST` 为 `1.0.0`，changelog 记 `imported from <git sha>`；
4. 反查 `metadata.toml`，把列出该 skill 的项目作为 `projects`，`PUT` 到 `stable`；
5. 打印 `skill → hash → 绑定项目` 表，并把本地重算 hash 与 Hub 返回值比对，不一致即失败退出。

迁移后**不删**仓库内副本：本阶段是双源共存，靠覆盖守卫保证一致；`stable` 指向的内容与仓库内容 hash 相等时，runtime 拉取即“up-to-date”，不会产生副本。

### 3.8 验收

| 编号 | 检查 | 判定 |
|---|---|---|
| A1 | 同一目录重复打包两次 | `content_hash` 相同 |
| A2 | 上传合法 fixture | 201，state=validated，`GET /api/v1/skills/.../versions` 可见 |
| A3 | 上传 YAML 坏 frontmatter | 422，报告不含原始 YAML 文本与字段值 |
| A4 | 上线 `stable` 后 `GET /registry/resolve/stable` | 字段齐全，`artifact_url` 与 `HUB_PUBLIC_URL` 同源 |
| A5 | runtime 配 `SKILL_HUB_URL` 启动 | 日志 `[skill-hub-pull] installed skill=…`，`.content_hash` 与解析值一致，`projects/<p>/.claude/skills/<name>` 存在 |
| A6 | 拉取后跑一次真实 skill turn | `total_tokens.total > 0`，非 `Not logged in` |
| A7 | 新内容发布后等一个轮询周期 | 日志 `updated … regenerating`，项目内副本更新 |
| A8 | 伪造 hash（Hub 返回错值） | 客户端 `hash mismatch … discarding`，本地目录不变 |
| A9 | 恶意 tar（`../evil`、绝对路径、symlink） | 上传 422，`var/hub/artifacts` 无新增 |
| A10 | 仓库手写同名 skill + `SKILL_HUB_TAKEOVER` 未设 | 拉取跳过并 warning，本地文件未变 |
| A11 | Hub 停机时启动 runtime | runtime 正常启动，仅 warning，既有 skill 可用 |
| A12 | 无 token 调写接口 / 带错 token | 503 或 401，且不产生版本行 |
| A13 | `PUT` 回旧 semver | resolve 立即返回旧 hash，runtime 一个周期内回滚 |

---

## 4. 开发任务

工时只含代码与测试，不含门户/UI、eval 标注、运维值守。

| ID | 任务 | 优先级 | 依赖 | 交付物 | 工时（人日） |
|---|---|---|---|---|---|
| **T-001** | Hub 服务骨架：`main.py`/`app.py`/`config.py`、结构化日志、`/health` | P0-X | — | 可启动的空服务，健康探针 200 | 2 |
| **T-002** | DDL + `db.py` + `store.py` 基础操作（事务、PRAGMA、迁移执行） | P0-X | T-001 | `var/hub/hub.db` 可建表，单测覆盖事务回滚 | 2 |
| **T-003** | 确定性打包器：排序、mtime/uid/gid 归零、mode 归一、排除项、hash | P0 | T-002 | `artifacts.build_artifact()`，同输入同 hash 单测 | 2 |
| **T-004** | `ArtifactStore`：`put/get/exists/gc`、临时目录 + `os.replace`、完整性复算 | P0 | T-003 | 原子落盘，GC 清理无引用文件 | 2 |
| **T-005** | 版本上传 API：multipart、semver 校验与单调性、幂等、409 冲突 | P0 | T-004 | `POST …/versions`，覆盖 A2 幂等用例 | 3 |
| **T-006** | 硬门 `gate.py`：结构自检 + frontmatter/CISP 校验 + 报告脱敏 | P0 | T-005 | A3 通过，复用 `api.csip_frontmatter` 与 `security.sanitize` | 3 |
| **T-007** | channel API + `resolve` 端点（严格按 §1.2 契约） | P0 | T-006 | A4 通过，OpenAPI 可见 | 2 |
| **T-008** | `/artifacts/{hash}` 分发：同源绝对地址、无重定向、ETag/缓存头 | P0 | T-007 | A4/A13 的下载侧通过 | 1 |
| **T-009** | 鉴权中间件 + 审计事件：read/write token、compare_digest、localhost 兜底 | P0 | T-007 | A12 通过，审计表有行 | 2 |
| **T-010** | runtime 覆盖守卫：未受管目录跳过 + `SKILL_HUB_TAKEOVER` 逃生阀 | P0 | T-004 | A10 通过，`skill_hub_pull` 单测 | 2 |
| **T-011** | 绑定桥：pull 写 `hub_bindings.json`、`generate_projects` 取并集、`config.project_declares_skill` 放行 | P0 | T-007 | A5 通过，绑定变化单测 | 3 |
| **T-012** | 存量迁移脚本 `hub_import_skills.py` + 双源一致性核对 | P0 | T-011 | 全量 workflow skill 进入 `stable`，hash 对齐 | 2 |
| **T-013** | 验收脚本与负例：`tests/hub/` + `scripts/hub_acceptance.sh`（A1–A13） | P0 | T-012 | 一条命令跑完 13 项 | 3 |
| **T-014** | 部署：`Dockerfile.hub`、compose 片段、体积/端口/健康检查 | P0 | T-008 | 容器起得来，`/health` 通 | 2 |
| **T-015** | 文档：Hub 运维手册（发布/回滚/同源配置/故障排查）+ README 增补 | P1 | T-013, T-014 | `docs/hub-operations.md` | 2 |

### 4.1 排期

| 批次 | 任务 | 本批工时（人日） | 里程碑 |
|---|---|---|---|
| **S0 基座** | T-001, T-002 | 4 | 空服务 + 库表可跑 |
| **S1 打包与存储** | T-003, T-004 | 4 | 同内容同 hash、artifact 可原子落盘 |
| **小计 A** | S0–S1 基座与存储 |  | 8 |
| **S2 发布链路** | T-005, T-006 | 6 | 合法包进库、坏包被拒且报告脱敏 |
| **S3 分发链路** | T-007, T-008, T-009 | 5 | `resolve`/下载/鉴权按契约可用 |
| **小计 B** | S2–S3 发布与分发 |  | 11 |
| **S4 runtime 接入** | T-010, T-011 | 5 | 拉取不覆盖手写 skill、绑定生效 |
| **小计 C** | S4 runtime 接入 |  | 5 |
| **S5 迁移与验收** | T-012, T-013 | 5 | 存量 skill 全量上线，13 项验收可跑 |
| **S6 上线准备** | T-014, T-015 | 4 | 容器化 + 运维手册 |
| **小计 D** | S5–S6 迁移与上线 |  | 9 |

总工时：33 人日。

最长链：T-001 → T-002 → T-003 → T-004 → T-005 → T-007 → T-011 → T-012 → T-013，共 9 个任务，21 人日。

可并行压缩点：T-006（硬门）与 T-007（channel）在 T-005 之后互不依赖，可双人并行；T-009 与 T-008 可并行；T-014/T-015 在 T-013 前即可开始，不占关键路径。

### 4.2 验收标准（可执行）

1. `pytest tests/hub -q` 全绿，包含打包确定性、硬门拒绝、鉴权、负例四组。
2. `bash scripts/hub_acceptance.sh` 输出 A1–A13 全 PASS（脚本起临时 Hub 实例与临时 SQLite，不污染 `var/hub`）。
3. 在真实 runtime 上设置 `SKILL_HUB_URL`/`TOKEN` 后重启：日志出现 `[skill-hub-pull] installed skill=…`，`projects/smart-voyage/.claude/skills/travel-planner` 存在，且一次真实 skill 调用 `total_tokens.total > 0`。
4. Hub 停机时重启 runtime：服务正常起，日志仅 `[startup] skill-hub pull failed` 警告，既有 skill 仍可调用。

---

## 5. 风险与开放问题

| ID | 问题 | 阻塞 | 谁来定 | 期限 |
|---|---|---|---|---|
| Q1 | namespace 归属规则：谁能发布到 `ysinsight/*` 或 `datavibe/*`？Phase 0 是否只用一个写 token 足够？ | 写接口鉴权模型（T-009 的 actor 语义） | 项目负责人 | S3 前 |
| Q2 | 拉取落地根目录固定为 `workflow/`（客户端硬编码）；是否要在 Phase 1 引入 `_hub/` 子目录隔离？ | 迁移后双源共存策略（T-012） | 架构 | S5 前 |
| Q3 | `metadata.toml` 与 `hub_bindings.json` 冲突时的优先级：本设计取并集，是否接受“仓库可额外绑定 Hub skill，但不能解绑”？ | 绑定桥语义（T-011） | 项目负责人 | S4 前 |
| Q4 | 是否需要会话级 semver pin（`2026-06-19` 文档的诉求）？Phase 0 只有 channel 级指针 | 版本演进（Phase 1 输入） | 产品 | 不阻塞 Phase 0 |
| Q5 | 反向代理场景下 `HUB_PUBLIC_URL` 由谁维护、如何校验与 runtime 一致？ | 部署（T-014）、A4 | 运维 | S6 前 |
| Q6 | 硬门是否要包含注入/密钥扫描（Phase 1）——提前到 Phase 0 的边界是否已足够？ | 门禁范围（T-006 的检查项） | 安全 | S2 前 |

| 风险 | 影响 | 缓解 |
|---|---|---|
| 同源配置错误 | 拉取静默为空，表现为“Hub 正常但 skill 不更新” | 启动时校验 `HUB_PUBLIC_URL` 为绝对 URL；验收 A4 强制断言；运维手册置顶 |
| 双源漂移（仓库手写 vs Hub 发布） | 同名 skill 两份内容不一致 | 覆盖守卫 + hash 对比；迁移脚本把现状钉成 1.0.0，之后只从 Hub 发版 |
| 绑定变更不触发 regenerate | 改了 projects 但项目目录没变 | 文档写明需重启；Phase 1 把绑定 hash 并入轮询变更检测 |
| SQLite 单写者 | 并发发布 500 | Phase 0 串行发布（写接口加进程内锁）；多实例前不扩 |

上线后跟踪：`resolve` QPS、`pull` 平均耗时、硬门拒绝率、artifact 存储增长、runtime `[skill-hub-pull]` 警告数。

---

## 附录 A　检查项 → 任务覆盖

| 检查项 | 任务 |
|---|---|
| 0.1 领域模型与存储（Skill/SkillVersion/Channel/Submission/Audit） | T-002 |
| 0.2 artifact 格式与确定性打包 | T-003 |
| 0.3 内容寻址不可变存储与 GC | T-004 |
| 0.4 投稿/版本上传 API（语义化版本、幂等、不可变） | T-005 |
| 0.5 最小合规硬门（frontmatter + CSIP + 结构） | T-006 |
| 0.6 channel 指针、绑定与回滚历史 | T-007 |
| 0.7 `registry/resolve` 严格匹配 runtime 契约 | T-007 |
| 0.8 artifact 分发（同源、不重定向、缓存头） | T-008 |
| 0.9 读写鉴权与审计事件 | T-009 |
| 0.10 runtime 侧覆盖守卫与绑定桥 | T-010, T-011 |
| 0.11 存量 skill 迁移与双源核对 | T-012 |
| 0.12 验收脚本与负例（A1–A13） | T-013 |
| 0.13 容器化部署与健康检查 | T-014 |
| 0.14 运维文档（发布/回滚/排障） | T-015 |
| 0.15 服务骨架与配置解析 | T-001 |

## 附录 B　runtime 行为 → Hub 实现 → 验收用例

| runtime 行为（代码位置） | Hub 实现 | 验收 |
|---|---|---|
| `GET /registry/resolve/{channel}`（`skill_hub_pull.py:144`） | 同路径，未配 channel 白名单则 404 | A4 |
| 读 `content_hash`/`artifact_url`/`semver`（`:155-157`） | 三字段必有；`projects`/`size_bytes` 为增量 | A4 |
| `skill_id.split("/")[-1]` 作为目录名（`:157`） | `skill_id` 固定两段 `<namespace>/<name>` | A5 |
| 同源校验（`:78-123`） | `HUB_PUBLIC_URL` 生成绝对地址，不重定向 | A4 |
| `sha256` 比对（`:179-186`） | 返回存档原始字节，`ETag` 即 hash | A8 |
| `filter="data"` 解包（`:227`） | 上传侧自检 + 解包自检，拒绝链接与越界 | A9 |
| `.content_hash` 跳过逻辑（`:207-212`） | 版本不可变，同 hash 永远同一文件 | A7 |
| 原子替换与回滚（`:213-247`） | 与 Hub 无关；配套覆盖守卫避免误删本地 | A10 |
| fail-soft（`:202-204`） | `/health` 独立于 resolve；停机不阻断 runtime | A11 |
| 轮询只比 hash（`app.py:371-388`） | 绑定变化不触发 regenerate，文档写明 | A7 |

---

## 6. 实现记录（2026-11-09）

代码落在分支 `feature/skill-hub-phase0`，与本文档的差异只有下面四处，均为实现期发现的真实约束，已修在代码里：

| 发现 | 证据 | 处理 |
|---|---|---|
| 路由层还有第二道 skill 白名单 | `src/api/routes/skills.py:56-62` → `config.project_declares_skill()` | 新增 `src/hub_bindings.py`；`project_declares_skill` 在 metadata 未声明时再查绑定，否则「拉下来但调用 400」 |
| Windows 的 SKILL.md 是 CRLF，frontmatter 正则要求 LF | 本机 12 个 workflow skill 全部 `---\r\n` | 硬门读文件后先做换行归一（与 runtime 文本模式读取同语义） |
| `parse_skill_outputs` 对坏条目是「跳过 + warning」 | `src/api/csip_frontmatter.py:240-250` | 硬门不复用它，改用 `OutputSpec.model_validate` 严格校验 |
| Hub 重打包与旧 marker 不一致 | 仓库内 11 个 `.content_hash` 为上一版工具产物 | 每次拉取按 Hub 规则重算并重写 marker；`.content_hash` 属运行期状态（建议后续从版本库移除） |

补充：Phase 0 额外提供了 `GET /ui` 单文件管理台（列表/版本/发布/回滚/下线/上传），不引入前端构建链；它只是 11 个端点的薄壳，不改变本设计的任何契约。

验收：`scripts/hub_acceptance.py` 13/13（A6 在真实 runtime 上单独跑通：`hub-e2e` skill 经 Hub → pull → 绑定 → 会话，`total_tokens.total=37421`）。
