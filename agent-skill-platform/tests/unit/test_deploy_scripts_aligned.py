"""Mechanically pin that the two deploy entry scripts stay aligned.

``scripts/server_load_and_run.sh`` (local-build path: ``podman load`` a tar) and
``scripts/server_deploy.sh`` (GHCR-pull path: ``podman pull``) share
``scripts/_deploy_common.sh`` for ALL container orchestration (squid + litellm +
app run + the health / egress self-checks). They previously drifted — the
litellm gateway block, the ``VERSION`` write, and ``NO_PROXY``+litellm existed
only on the local path, so a switch to the GHCR path would have shipped without
the gateway (litellm never started, ``cat VERSION`` stale). This test locks the
two paths to the SAME deploy flow so that class of drift surfaces as a red test
in pre-commit, not as a broken production deploy.

Three rules:

1. Both entry scripts ``source`` ``_deploy_common.sh``.
2. Both call the IDENTICAL ordered sequence of ``dc_*`` functions. The only
   allowed per-path difference is the image-acquisition line (``podman load``
   vs ``podman pull``) and the image reference passed to ``dc_write_version`` /
   ``dc_run_app`` — the function-name sequence itself must match.
3. Neither entry script contains a ``podman run`` — every container start
   (app / squid / litellm) lives in ``_deploy_common.sh``. Catches the exact
   drift that bit before: a duplicated ``podman run`` block added to one path.

Failure messages say how to fix so the test result is itself the patch hint.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_SCRIPTS = _REPO / "scripts"
_COMMON = _SCRIPTS / "_deploy_common.sh"
_ENTRIES = (
    _SCRIPTS / "server_load_and_run.sh",
    _SCRIPTS / "server_deploy.sh",
)


def _dc_call_sequence(path: Path) -> list[str]:
    """Ordered ``dc_*`` function names invoked at statement start in ``path``."""
    seq: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*(dc_[a-zA-Z0-9_]+)\b", line)
        if m:
            seq.append(m.group(1))
    return seq


def test_common_helper_exists():
    assert _COMMON.exists(), f"{_COMMON} missing — the shared deploy logic file"


def test_entry_scripts_source_common():
    for entry in _ENTRIES:
        assert entry.exists(), f"{entry} missing"
        assert "_deploy_common.sh" in entry.read_text(encoding="utf-8"), (
            f"{entry.name} must `source _deploy_common.sh` — the shared squid/"
            "litellm/app-run/verify logic lives there, not duplicated per path."
        )


def test_entry_scripts_run_identical_dc_flow():
    seqs = {entry.name: _dc_call_sequence(entry) for entry in _ENTRIES}
    a, b = (entry.name for entry in _ENTRIES)
    assert seqs[a], (
        f"{a} calls no dc_* functions — is it still using the shared flow?"
    )
    assert seqs[a] == seqs[b], (
        "Deploy paths diverged — both entry scripts must call the SAME dc_* "
        "sequence (only the image-acquisition line / image ref may differ):\n"
        f"  {a}: {seqs[a]}\n"
        f"  {b}: {seqs[b]}\n"
        "Fix: put any new deploy step in scripts/_deploy_common.sh as a dc_* "
        "function and call it from BOTH entry scripts."
    )


def test_container_starts_only_in_common():
    for entry in _ENTRIES:
        offenders = [
            i + 1
            for i, line in enumerate(entry.read_text(encoding="utf-8").splitlines())
            if re.search(r"\bpodman\s+run\b", line) and not line.lstrip().startswith("#")
        ]
        assert not offenders, (
            f"{entry.name} has `podman run` at line(s) {offenders} — container "
            "starts (app/squid/litellm) belong in scripts/_deploy_common.sh so "
            "BOTH deploy paths share them. Move the block into a dc_* function."
        )
