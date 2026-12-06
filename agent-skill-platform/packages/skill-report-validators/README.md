# skill-report-validators

报告产出校验核(html 装配检查 / pptx 版式检查)。平台运行时与 skill 作者侧本地
studio MCP 共享同一份逻辑。作者侧用法见 agent-skill-authoring 的 GUIDE.md。

## 两类消费方(改了这个包后要做什么)

- **平台运行时**:uv workspace **editable** 依赖(见仓根 `pyproject.toml` 的 `[tool.uv.sources]`),
  import 即用,改完无需额外动作(下次 deploy 自带)。
- **作者侧 studio**:`agent-skill-authoring` 仓 vendor 了本包构建的 **wheel**。**改了本包后,
  必须去 authoring 跑 `scripts/refresh_studio.sh` 重建并提交 `vendor/*.whl`**,作者才能拿到新逻辑
  (详见 agent-skill-authoring `GUIDE.md` 的「维护:更新本地 studio 的 vendored wheel」)。

设计取舍(为何不对称分发)见 [`docs/91 §17.4`](../../docs/91.design-rationale.md)。
