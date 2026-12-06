"""Skill Hub — 独立部署的 skill registry（Phase 0）。

设计文档：``docs/2026-11-09-skill-hub-phase0-registry-design.md``。

包内模块只依赖 stdlib + FastAPI；合规校验刻意复用 runtime 的
``api.csip_frontmatter`` 与 ``security.sanitize``，不复制规则。
（``main`` 会把 ``src/`` 放进 sys.path，包内统一用 ``hub.*`` 引用。）
"""
