"""最小合规硬门：结构已由 ``artifacts.inspect_archive`` 保证，这里校验内容。

复用 runtime 的 schema 与解析器（``api.csip_frontmatter``），不复制规则：
- frontmatter 可解析且是 mapping；
- ``SkillFrontmatter`` schema 通过；
- ``name`` 与 artifact/skill 名一致；
- ``csip.stages`` 结构合法（id 非空唯一），``csip.outputs`` 可解析。

报告只回固定文案（不含 YAML 原文/字段值），再统一过 ``sanitize_text``——
外部投稿者不能借错误信息枚举内部字段或黑名单。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:  # pragma: no cover - import bootstrap
    sys.path.insert(0, str(_SRC))

from api.csip_frontmatter import (  # noqa: E402
    FrontmatterInvalidError,
    OutputSpec,
    SkillFrontmatter,
    parse_frontmatter_strict,
)
from security.sanitize import sanitize_text  # noqa: E402

_MAX_SKILL_MD_BYTES = 512 * 1024


@dataclass(frozen=True, slots=True)
class Check:
    id: str
    ok: bool
    message: str = ""

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"id": self.id, "ok": self.ok}
        if self.message:
            payload["message"] = self.message
        return payload


@dataclass(frozen=True, slots=True)
class GateResult:
    checks: tuple[Check, ...]

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.checks)

    def as_dict(self) -> dict[str, object]:
        return {"passed": self.passed, "checks": [c.as_dict() for c in self.checks]}


def _fail(check_id: str, message: str) -> Check:
    return Check(check_id, False, sanitize_text(message))


def run_gate(skill_name: str, extracted: Path) -> GateResult:
    checks: list[Check] = []
    skill_md = Path(extracted) / "SKILL.md"

    if not skill_md.is_file():
        checks.append(_fail("skill_md.present", "SKILL.md is missing at archive root"))
        return GateResult(tuple(checks))
    checks.append(Check("skill_md.present", True))

    raw = skill_md.read_bytes()
    if len(raw) > _MAX_SKILL_MD_BYTES:
        checks.append(_fail("skill_md.size", "SKILL.md is too large"))
        return GateResult(tuple(checks))
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        checks.append(_fail("skill_md.utf8", "SKILL.md is not valid UTF-8"))
        return GateResult(tuple(checks))
    # Windows 侧的 SKILL.md 通常是 CRLF，而 runtime 以文本模式读取（universal
    # newlines 会把 CRLF 归一到 LF）。这里按同样语义归一，否则 frontmatter
    # 正则（``^---\n``）会误判"没有 frontmatter"。
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    checks.append(Check("skill_md.utf8", True))

    try:
        frontmatter = parse_frontmatter_strict(text, skill_name)
    except FrontmatterInvalidError:
        checks.append(_fail("frontmatter.parse", "frontmatter is not valid YAML mapping"))
        return GateResult(tuple(checks))
    if frontmatter is None:
        checks.append(_fail("frontmatter.parse", "frontmatter block is missing"))
        return GateResult(tuple(checks))
    checks.append(Check("frontmatter.parse", True))

    try:
        model = SkillFrontmatter.model_validate(frontmatter)
    except Exception:  # pydantic.ValidationError, 不回显字段值
        checks.append(_fail("frontmatter.schema", "frontmatter schema validation failed"))
        return GateResult(tuple(checks))
    checks.append(Check("frontmatter.schema", True))

    if model.name != skill_name:
        checks.append(
            _fail("skill.name_matches", "frontmatter name does not match skill id")
        )
    else:
        checks.append(Check("skill.name_matches", True))

    csip = frontmatter.get("csip")
    if csip is not None and model.csip is not None:
        # 用已通过 schema 的模型判断，而不是 lenient 的 parse_skill_stages
        # （后者返回 [] 表示"解析不出"，会让坏包看起来像"没有 stages"）。
        ids = [stage.id for stage in model.csip.stages]
        if not ids:
            checks.append(_fail("csip.stages", "csip.stages is empty"))
        elif len(set(ids)) != len(ids):
            checks.append(_fail("csip.stages", "csip.stages has duplicate ids"))
        else:
            checks.append(Check("csip.stages", True))
        # 第二道保险：schema 已校验过 outputs；这里再逐项验证一次，防止
        # 未来 schema 放松后静默放过非法 basename。
        try:
            for output in model.csip.outputs:
                OutputSpec.model_validate(output.model_dump(by_alias=True))
        except Exception:
            checks.append(_fail("csip.outputs", "csip.outputs is malformed"))
        else:
            checks.append(Check("csip.outputs", True))
    else:
        checks.append(Check("csip.stages", True))
        checks.append(Check("csip.outputs", True))

    return GateResult(tuple(checks))
