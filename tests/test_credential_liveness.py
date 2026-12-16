import hashlib
import json
from datetime import datetime, timedelta, timezone

from orrery.reconciler.box import LocalBox
from orrery.reconciler.checks.credential_liveness import CredentialLivenessCheck
from orrery.reconciler.model import Severity

DECL = 'schema = 1\nname = "coolify_api"\n'


def _ts(delta_min=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=delta_min)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _setup(tmp_path, report=None, decl=DECL, probe_pin="a" * 64):
    d, r = tmp_path / "decl", tmp_path / "rep"
    d.mkdir(parents=True)
    r.mkdir(parents=True)
    if decl is not None:
        (d / "coolify_api.toml").write_text(decl)
    (d / "probe.sha256").write_text(probe_pin + "\n")
    if report is not None:
        (r / "coolify_api.json").write_text(json.dumps(report))
    pins = {"coolify_api": hashlib.sha256(DECL.encode()).hexdigest(), "probe": "a" * 64}
    return {"dir": str(d), "report_dir": str(r), "pins": pins}


def _report(**over):
    rep = {"schema": 1, "name": "coolify_api", "checked_at": _ts(-2), "probe_ok": True, "verdict": "OK",
           "extra_abilities": [], "allowlist_set": False, "store_exit": 0, "store_stdout_bytes": 0,
           "store_stderr_bytes": 0, "probe_sha256": "a" * 64}
    rep.update(over)
    return rep


def _run(opts):
    return CredentialLivenessCheck().run(opts, LocalBox())


def _worst(fs):
    return max(f.severity for f in fs)


def test_ok(tmp_path):
    fs = _run(_setup(tmp_path, _report()))
    assert _worst(fs) == Severity.OK


def test_no_declarations_fail(tmp_path):
    fs = _run(_setup(tmp_path, _report(), decl=None))
    assert _worst(fs) == Severity.FAIL


def test_no_report_fail(tmp_path):
    fs = _run(_setup(tmp_path, None))
    assert any(f.severity == Severity.FAIL and "no report" in f.message for f in fs)


def test_stale_is_drift_before_verdict(tmp_path):
    fs = _run(_setup(tmp_path, _report(checked_at=_ts(-60))))
    assert any(f.severity == Severity.DRIFT and "stale" in f.message for f in fs)
    assert not any(f.severity == Severity.OK for f in fs)


def test_future_is_warn(tmp_path):
    fs = _run(_setup(tmp_path, _report(checked_at=_ts(+30))))
    assert any(f.severity == Severity.WARN and "future" in f.message for f in fs)


def test_unassessed_is_warn_not_fail(tmp_path):
    fs = _run(_setup(tmp_path, _report(verdict="METADATA_UNAVAILABLE", probe_ok=False)))
    assert _worst(fs) == Severity.WARN


def test_dead_token_is_fail(tmp_path):
    for v in ("REVOKED", "MISMATCH", "EXPIRED", "ROLE_LIMITED", "BAD_DECLARATION"):
        assert _worst(_run(_setup(tmp_path / v, _report(verdict=v)))) == Severity.FAIL


def test_least_privilege_and_hygiene_are_drift(tmp_path):
    for i, over in enumerate([{"extra_abilities": ["root"]}, {"store_stderr_bytes": 5}]):
        fs = _run(_setup(tmp_path / str(i), _report(**over)))
        assert _worst(fs) == Severity.DRIFT


def test_pins(tmp_path):
    opts = _setup(tmp_path, _report())
    opts["pins"]["coolify_api"] = "0" * 64
    assert any(f.severity == Severity.DRIFT and "pinned" in f.message for f in _run(opts))
    opts = _setup(tmp_path / "b", _report(), probe_pin="b" * 64)
    assert any(f.severity == Severity.DRIFT and "program pin" in f.message for f in _run(opts))
    opts = _setup(tmp_path / "c", _report())
    del opts["pins"]["coolify_api"]
    assert any(f.severity == Severity.WARN and "not pinned" in f.message for f in _run(opts))


def test_garbage_report_is_warn(tmp_path):
    opts = _setup(tmp_path, None)
    (tmp_path / "rep" / "coolify_api.json").write_text("not json")
    assert _worst(_run(opts)) == Severity.WARN


def test_check_knows_every_probe_verdict():
    """The probe and this check must never disagree on the vocabulary: a new verdict would read as 'unknown'."""
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    from orrery.reconciler.checks import credential_liveness as cl
    path = Path(__file__).resolve().parent.parent / "bin" / "orrery-credential-probe"
    loader = importlib.machinery.SourceFileLoader("credprobe_vocab", str(path))
    spec = importlib.util.spec_from_loader("credprobe_vocab", loader)
    probe = importlib.util.module_from_spec(spec)
    loader.exec_module(probe)
    assert set(probe.CAUSE) == set(cl._FAIL) | set(cl._UNASSESSED) | {"OK"}


def test_subdirectory_declarations_are_not_live(tmp_path):
    opts = _setup(tmp_path, _report())
    sub = tmp_path / "decl" / "backups"
    sub.mkdir()
    (sub / "old_api.toml").write_text(DECL)
    fs = _run(opts)
    assert not any("old_api" in f.subject for f in fs) and _worst(fs) == Severity.OK


def test_report_from_an_unpinned_program_is_drift(tmp_path):
    fs = _run(_setup(tmp_path, _report(probe_sha256="b" * 64)))
    assert any(f.severity == Severity.DRIFT and "unpinned" in f.message for f in fs)


def test_bad_declaration_fails_unassessed_warns(tmp_path):
    assert _worst(_run(_setup(tmp_path / "a", _report(verdict="STORE_BROKEN", probe_ok=False)))) == Severity.WARN
    assert _worst(_run(_setup(tmp_path / "b", _report(verdict="BAD_DECLARATION", probe_ok=False)))) == Severity.FAIL
    assert _worst(_run(_setup(tmp_path / "c", _report(verdict="METADATA_UNAVAILABLE", probe_ok=False)))) \
        == Severity.WARN


def test_verified_allowlist_is_not_drift(tmp_path):
    assert _worst(_run(_setup(tmp_path, _report(allowlist_set=True)))) == Severity.OK
