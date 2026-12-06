import generate_projects


def _deny_symlink(*args, **kwargs):
    _ = args, kwargs
    error = OSError("symlink privilege missing")
    error.winerror = 1314
    raise error


def test_file_copy_fallback_when_windows_symlink_is_denied(tmp_path, monkeypatch):
    source = tmp_path / "source.md"
    source.write_text("v1", encoding="utf-8")
    target = tmp_path / "generated" / "target.md"
    monkeypatch.setattr(generate_projects.os, "symlink", _deny_symlink)

    assert generate_projects.ensure_symlink(source, target) is True
    assert target.read_text(encoding="utf-8") == "v1"
    assert not target.is_symlink()

    source.write_text("v2", encoding="utf-8")
    assert generate_projects.ensure_symlink(source, target) is True
    assert target.read_text(encoding="utf-8") == "v2"


def test_directory_copy_fallback_replaces_previous_copy(tmp_path, monkeypatch):
    source = tmp_path / "skill"
    source.mkdir()
    (source / "SKILL.md").write_text("first", encoding="utf-8")
    target = tmp_path / "projects" / "skill"
    monkeypatch.setattr(generate_projects.os, "symlink", _deny_symlink)

    generate_projects.ensure_symlink(source, target)
    assert (target / "SKILL.md").read_text(encoding="utf-8") == "first"

    (source / "SKILL.md").write_text("second", encoding="utf-8")
    generate_projects.ensure_symlink(source, target)
    assert (target / "SKILL.md").read_text(encoding="utf-8") == "second"


def test_extra_prompt_merge_is_always_utf8(tmp_path, monkeypatch):
    project_meta = tmp_path / "project_sources"
    projects_root = tmp_path / "projects"
    claude = project_meta / "claude" / "conversation.md"
    claude.parent.mkdir(parents=True)
    claude.write_text("中文规则：保持清晰。\n", encoding="utf-8")
    monkeypatch.setattr(generate_projects.os, "symlink", _deny_symlink)

    generate_projects.generate_project(
        "utf8-demo",
        {
            "name": "UTF-8 演示",
            "claude": "claude/conversation.md",
            "skills": [],
            "extra_prompt": "补充规则：输出旅行建议。",
        },
        project_meta,
        projects_root,
    )

    merged = projects_root / "utf8-demo" / ".claude-merged.md"
    assert merged.read_text(encoding="utf-8") == (
        "中文规则：保持清晰。\n\n补充规则：输出旅行建议。\n"
    )
