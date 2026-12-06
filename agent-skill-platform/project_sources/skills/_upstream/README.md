# `_upstream/` —— 外部 skill 原样快照（**永不手改**）

读到这里说明你（或 AI 工具）打开了 `_upstream/`。**先停一秒**，理解这个目录的契约再决定是否改文件。

## 这是什么

每个 `_upstream/<suite>/` 是外部交付的 skill 原样快照：

- **产品周期性重新交付**：`_upstream/datavibe/` / `_upstream/realestate/`（YS 自家产品，6 周-季度级重交付）
- **第三方 OSS vendored**：`_upstream/pptx/`（MIT 协议，定期重拉）

## 铁律

| ✅ 允许 | ❌ 禁止 |
|---|---|
| 整体覆盖 `_upstream/<suite>/` 接收新交付 | 手改任何 `SKILL.md` 内容来"修 bug" |
| 编辑 `ADAPTATIONS.md`（补新不变量） | 把 `_upstream/` 注册进 `metadata.toml` |
| 追加 `CHANGELOG.md` dated 条目 | 把适配应用在 `_upstream/`（要在 `workflow/`） |
| 删整个 suite（如果它不再用了） | 部分编辑/重命名 `_upstream/` 文件 |

`_` 前缀使本目录被 `metadata.toml` 注册、`projects/` 生成、测试扫描**全部排除**——所以原样存档（无 csip、错的工具名、persona 前缀）不会让 CI 红，也不会被运行时加载。

## 真源在哪

平台运行时只读 `project_sources/skills/workflow/<skill>/`。日常维护、bug 修复、协议适配——都在 `workflow/` 改，**不在这里**。

## 为什么这么设计

设计哲学完整版：[`docs/91.design-rationale.md §14 外部 skill 双树 vendoring`](../../../docs/91.design-rationale.md)
操作流程（重新交付的 7 步）：[`docs/04.skill-integration-guide.md §5.5`](../../../docs/04.skill-integration-guide.md)
全套件映射 + CSIP 分类：[`../index.md`](../index.md)

简版："产品反复交付错的工具名 / 漏 csip / 带 persona，原样跑不动；平台必须适配；如果适配直接改在交付文件上，下次重交付会覆盖掉适配——单树方案历史上真发生过。所以分两棵树：`_upstream/` 当 raw 基线，`workflow/` 当真源，`ADAPTATIONS.md` 当不变量清单逐条重应用。"

## 怎么判断我是不是该改 `_upstream/`

| 场景 | 应该改的位置 |
|---|---|
| 外部刚交付新版 | 覆盖 `_upstream/<suite>/`，然后按 `ADAPTATIONS.md` 重应用到 `workflow/` |
| 跑 skill 报错 | 改 `workflow/<skill>/` |
| 发现现有 skill 缺规范（如新 persona 模式） | 改 `workflow/<skill>/` 修；同时把它当成不变量补进 `_upstream/<suite>/ADAPTATIONS.md` 防下次重交付丢 |
| 觉得 `_upstream/` 文件本身写得不好 | **不要改**。它是 raw 快照，"写得不好"是产品的事；平台适配在 `workflow/` 做 |
| 套件不再用了 | 整个 `_upstream/<suite>/` 目录连同对应 `workflow/<skill>/` 一起删 |
