"""bin/orrery-credential-probe: verdicts, the store rules, the checker's self-checks, and that no value ever leaks.

A CANARY is placed in EVERY variable of a fake store. It must never appear in a report, in stdout or stderr, in an
error message, or in the environment of any process the store shell starts.
"""

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PROBE = Path(__file__).resolve().parent.parent / "bin" / "orrery-credential-probe"
CANARY = "Zq9CANARYsecretZq9CANARYsecretZq9CANARYsecret1234"
CANARY_HASH = hashlib.sha256(CANARY.encode()).hexdigest()
APP = "app0canary0id0x"


def load(monkeypatch, tmp_path):
    (tmp_path / "decl").mkdir(exist_ok=True)
    (tmp_path / "rep").mkdir(exist_ok=True)
    loader = importlib.machinery.SourceFileLoader("credprobe", str(PROBE))
    spec = importlib.util.spec_from_loader("credprobe", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    m.DECL_DIR, m.REPORT_DIR, m.HEARTBEAT = str(tmp_path / "decl"), str(tmp_path / "rep"), str(tmp_path / "fresh.json")
    return m


def write_store(tmp_path, body=None, name="store.env"):
    p = tmp_path / name
    p.write_text(body if body is not None else (
        f"COOLIFY_API_TOKEN='7|{CANARY}'\n"
        f"COOLIFY_APP_UUID='{APP}'  # the app\n"
        f"OTHER_SECRET='{CANARY}-other'\n"
        f"export THIRD=\"{CANARY}x\"\n"), encoding="utf-8")
    os.chmod(p, 0o600)
    return p


def decl(store, **over):
    d = {"schema": 1, "name": "test_api", "box": "box-a", "kind": "coolify", "env_file": str(store),
         "ref": "COOLIFY_API_TOKEN", "app_var": "COOLIFY_APP_UUID", "require_abilities": ["read", "write", "deploy"],
         "runbook": "docs/runbook.md", "discover": [], "verified_allowlist_sha256": "", "verified_scopes_sha256": "",
         "consumers": [{"path": "/usr/local/bin/consumer", "base": "http://127.0.0.1:8000"}]}
    d.update(over)
    return d


def record(stored=CANARY_HASH, **over):
    base = {"stored": stored, "abilities": ["deploy", "read", "write"], "scopes_sha256": "",
            "expires_at": "2030-01-01T00:00:00Z", "paused": False, "owned": True, "roles": ["owner"], "admin": True,
            "app_in_team": True, "api_on": True, "allowlist_sha256": ""}
    base.update(over)
    return lambda kind, i, app: dict(base)


def leaked(*texts):
    return any(CANARY in t or CANARY_HASH in t for t in texts)


@pytest.fixture
def m(monkeypatch, tmp_path):
    mod = load(monkeypatch, tmp_path)
    mod.store_problem = lambda path: None       # tmp dirs live under world-writable /tmp; the rule is tested below
    return mod


# ------------------------------------------------------------------ verdicts

@pytest.mark.parametrize("want, rec", [
    ("OK", record()),
    ("MISMATCH", record(stored="0" * 64)),
    ("REVOKED", lambda k, i, a: None),
    ("NO_OWNER", record(owned=False)),
    ("EXPIRED", record(expires_at="2020-01-01T00:00:00Z")),
    ("PAUSED", record(paused=True)),
    ("NOT_IN_TEAM", record(roles=[], admin=False)),
    ("NOT_IN_TEAM", record(app_in_team=False)),
    ("ROLE_LIMITED", record(roles=["member"], admin=False)),
    ("INSUFFICIENT", record(abilities=["read"])),
    ("OK", record(abilities=["root"])),
    ("OK", record(abilities=["*"])),
    ("SCOPE_UNVERIFIED", record(scopes_sha256="a" * 64)),
    ("API_DISABLED", record(api_on=False)),
    ("ALLOWLIST_UNVERIFIED", record(allowlist_sha256="b" * 64)),
])
def test_every_verdict_and_no_leak(m, tmp_path, want, rec):
    r = m.assess(decl(write_store(tmp_path)), record=rec)
    assert r["verdict"] == want
    assert not leaked(json.dumps(r))


def test_precedence_names_the_first_cause(m, tmp_path):
    r = m.assess(decl(write_store(tmp_path)), record=record(stored="0" * 64, paused=True, api_on=False))
    assert r["verdict"] == "MISMATCH"
    r = m.assess(decl(write_store(tmp_path)), record=record(paused=True, api_on=False, roles=["member"], admin=False))
    assert r["verdict"] == "PAUSED"


def test_kind_dispatch_uses_the_kinds_record(m, tmp_path):
    m.KINDS["coolify"]["record"] = record(paused=True)
    assert m.assess(decl(write_store(tmp_path)))["verdict"] == "PAUSED"


def test_metadata_unavailable_is_soft_and_unassessed(m, tmp_path):
    def boom(k, i, a):
        raise m.Refuse("METADATA_UNAVAILABLE", "query failed")
    r = m.assess(decl(write_store(tmp_path)), record=boom)
    assert r["verdict"] == "METADATA_UNAVAILABLE" and not r["record_read"]


def test_verified_pins_turn_scope_and_allowlist_ok(m, tmp_path):
    d = decl(write_store(tmp_path), verified_scopes_sha256="a" * 64, verified_allowlist_sha256="b" * 64)
    r = m.assess(d, record=record(scopes_sha256="a" * 64, allowlist_sha256="b" * 64))
    assert r["verdict"] == "OK" and r["scoped"] and r["allowlist_set"]


def test_assess_really_applies_the_store_rule(monkeypatch, tmp_path):
    mod = load(monkeypatch, tmp_path)
    seen = []
    mod.store_problem = lambda path: seen.append(path) or "store is not root-owned"
    r = mod.assess(decl(write_store(tmp_path)), record=record())
    assert seen and r["verdict"] == "BAD_DECLARATION"


# ------------------------------------------------------------------ the store, read by real bash

def test_store_read_gives_id_and_hash_only(m, tmp_path):
    fields, facts = m.read_store(str(write_store(tmp_path)), "COOLIFY_API_TOKEN", "COOLIFY_APP_UUID",
                                 m.KINDS["coolify"]["token_re"])
    assert fields == {"state": "ok", "id": "7", "sha256": CANARY_HASH, "app_state": "ok", "app": APP}
    assert facts == {"store_exit": 0, "store_stdout_bytes": 0, "store_stderr_bytes": 0}


@pytest.mark.parametrize("value, state", [
    ("", "empty"),
    (CANARY, "badshape"),                      # no id: the WHOLE value must not leave the shell as an "id"
    ("x|" + CANARY, "badshape"),
    ("7|short", "badshape"),
])
def test_bad_shapes_never_leave_the_shell(m, tmp_path, value, state):
    s = write_store(tmp_path, f"COOLIFY_API_TOKEN='{value}'\nCOOLIFY_APP_UUID='{APP}'\n")
    fields, _ = m.read_store(str(s), "COOLIFY_API_TOKEN", "COOLIFY_APP_UUID", m.KINDS["coolify"]["token_re"])
    assert fields["state"] == state and fields["id"] in ("", "7") and not leaked(json.dumps(fields))
    if state != "ok":
        assert fields["sha256"] == ""


def test_secret_shaped_app_value_never_leaves_the_shell(m, tmp_path):
    s = write_store(tmp_path, f"COOLIFY_API_TOKEN='7|{CANARY}'\nCOOLIFY_APP_UUID='{CANARY}|x'\n")
    fields, _ = m.read_store(str(s), "COOLIFY_API_TOKEN", "COOLIFY_APP_UUID", m.KINDS["coolify"]["token_re"])
    assert fields["app_state"] == "badshape" and fields["app"] == ""


def test_hasher_and_children_never_see_a_store_value(m, tmp_path, monkeypatch):
    dump = tmp_path / "child-env.txt"
    hasher = tmp_path / "hasher.sh"
    hasher.write_text(f"#!/bin/bash\n/usr/bin/env > {dump}\nexec /usr/bin/sha256sum\n")
    os.chmod(hasher, 0o755)
    monkeypatch.setattr(m, "HASHER", str(hasher))
    fields, _ = m.read_store(str(write_store(tmp_path)), "COOLIFY_API_TOKEN", "COOLIFY_APP_UUID",
                             m.KINDS["coolify"]["token_re"])
    assert fields["sha256"] == CANARY_HASH
    assert dump.exists() and CANARY not in dump.read_text()


def test_hung_store_is_killed(m, tmp_path, monkeypatch):
    s = tmp_path / "hang.env"
    s.write_text("sleep 30\n")                     # not a plain store: the read itself must still be bounded
    monkeypatch.setattr(m, "STORE_TIMEOUT_S", 1)
    t0 = time.monotonic()
    fields, facts = m.read_store(str(s), "X", "Y", m.KINDS["coolify"]["token_re"])
    assert facts["store_exit"] == "timeout" and fields == {} and time.monotonic() - t0 < 6


def test_missing_and_bad_values(m, tmp_path):
    assert m.assess(decl(write_store(tmp_path, f"COOLIFY_APP_UUID='{APP}'\n")), record=record())["verdict"] \
        == "MISSING_VALUE"
    assert m.assess(decl(write_store(tmp_path, f"COOLIFY_API_TOKEN='{CANARY}'\nCOOLIFY_APP_UUID='{APP}'\n")),
                    record=record())["verdict"] == "BAD_VALUE"
    assert m.assess(decl(write_store(tmp_path, f"COOLIFY_API_TOKEN='7|{CANARY}'\n")),
                    record=record())["verdict"] == "MISSING_VALUE"


def test_store_broken_and_channel_tampering(m, tmp_path):
    broken = lambda f, r, a, t: ({}, {"store_exit": 1, "store_stdout_bytes": 0, "store_stderr_bytes": 40})
    assert m.assess(decl(write_store(tmp_path)), store=broken, record=record())["verdict"] == "STORE_BROKEN"
    assert "STORE_BROKEN" in m.SOFT and "STORE_BROKEN" in m.UNASSESSED
    tampered = lambda f, r, a, t: ({}, {"store_exit": 0, "store_stdout_bytes": 0, "store_stderr_bytes": 0})
    assert m.assess(decl(write_store(tmp_path)), store=tampered, record=record())["verdict"] == "BAD_VALUE"


@pytest.mark.parametrize("line, ok", [
    ("A='x y'", True), ('A="x y"', True), ("A=plain-value_1.2:3@4/5", True), ("export A='x'", True),
    ("A='x'  # note", True), ("# comment", True), ("", True),
    ("A=$B", False), ('A="$B"', False), ("A=`id`", False), ("A=$(id)", False), (". /etc/x", False),
    ("source /etc/x", False), ("eval x", False), ("A=abc#def", False), ("A='x'\r", False), ("echo hi", False),
    ("PATH='/tmp'", False), ("LD_PRELOAD='/tmp/x.so'", False), ("BASH_ENV='/tmp/x'", False), ("UID=5", False),
    ("EUID=5", False), ("POSIXLY_CORRECT=1", False), ("BASH_COMPAT=31", False), ("LC_ALL=C", False),
    ("COMPOSE_PROJECT_NAME='x'", True), ("LDAP_URL='x'", True), ("COMPANY_NAME='x'", True),
    ("HISTORY_DAYS=30", True), ("HOSTNAME='x'", True), ("PYTHONPATH='/x'", False), ("HISTFILE='/x'", False),
    ("HOME='/tmp'", False), ("LANG=C", False), ("SHELL='/bin/sh'", False),
])
def test_plain_assignment_rule(m, line, ok):
    assert (m.store_text_problem(line + "\n") is None) == ok


def test_ownership_and_symlink_rules(monkeypatch, tmp_path):
    mod = load(monkeypatch, tmp_path)
    s = write_store(tmp_path)
    real_lstat, real_stat = os.lstat, os.stat

    def fake(st, uid=0, mode=None):
        vals = list(st)
        vals[stat.ST_UID] = uid
        if mode is not None:
            vals[stat.ST_MODE] = mode
        return os.stat_result(vals)
    monkeypatch.setattr(mod.os, "stat", lambda p: fake(real_stat(p), 0, stat.S_IFDIR | 0o755))
    monkeypatch.setattr(mod.os, "lstat", lambda p: fake(real_lstat(p), 0, stat.S_IFREG | 0o600))
    assert mod.store_problem(str(s)) is None
    monkeypatch.setattr(mod.os, "lstat", lambda p: fake(real_lstat(p), 1000, stat.S_IFREG | 0o600))
    assert "root-owned" in mod.store_problem(str(s))
    monkeypatch.setattr(mod.os, "lstat", lambda p: fake(real_lstat(p), 0, stat.S_IFREG | 0o666))
    assert "writable" in mod.store_problem(str(s))
    monkeypatch.setattr(mod.os, "lstat", lambda p: fake(real_lstat(p), 0, stat.S_IFREG | 0o600))
    monkeypatch.setattr(mod.os, "stat", lambda p: fake(real_stat(p), 0, stat.S_IFDIR | 0o777))
    assert "parent" in mod.store_problem(str(s))


def test_symlinked_parent_is_resolved(monkeypatch, tmp_path):
    mod = load(monkeypatch, tmp_path)
    real = tmp_path / "userdir"
    real.mkdir()
    store = write_store(real)
    link = tmp_path / "linkdir"
    link.symlink_to(real)
    walked = []
    real_stat = os.stat

    def spy(p):
        walked.append(str(p))
        return real_stat(p)
    monkeypatch.setattr(mod.os, "stat", spy)
    mod.store_problem(str(link / store.name))
    assert str(real) in walked                       # the resolved parent is the one judged


# ------------------------------------------------------------------ the service's record

class _P:
    def __init__(self, rc, out):
        self.returncode, self.stdout = rc, out


def _row(**over):
    f = {"stored": "c" * 64, "abil": '["deploy","read","write"]', "scopes": "", "exp": "2030-01-01T00:00:00Z",
         "paused": "f", "owned": "t", "roles": "owner", "app": "t", "api": "t", "allow": ""}
    f.update(over)
    return "\x1f".join(f.values()).encode() + b"\n"


def test_record_query_travels_on_stdin_not_argv(m):
    seen = {}

    def run(argv, **kw):
        seen["argv"], seen["input"] = argv, kw.get("input", b"")
        return _P(0, _row())
    rec = m.coolify_record(m.KINDS["coolify"], "5", APP, run=run)
    assert APP not in " ".join(seen["argv"]) and APP.encode() in seen["input"]
    pgopts = [a for a in seen["argv"] if a.startswith("PGOPTIONS=")]
    assert pgopts and "default_transaction_read_only=on" in pgopts[0] and "statement_timeout" in pgopts[0]
    assert rec["roles"] == ["owner"] and rec["admin"] and rec["api_on"] and not rec["paused"]


@pytest.mark.parametrize("rc, out, want", [
    (0, b"", None),
    (1, b"", "METADATA_UNAVAILABLE"),
    (0, _row(stored="nothex"), "METADATA_UNAVAILABLE"),
    (0, _row(abil="not json"), "METADATA_UNAVAILABLE"),
    (0, _row(exp="soon"), "METADATA_UNAVAILABLE"),
    (0, _row(exp="2027-02-30T00:00:00Z"), "METADATA_UNAVAILABLE"),
    (0, _row() + _row(), "METADATA_UNAVAILABLE"),
    (0, b"a\x1fb\n", "METADATA_UNAVAILABLE"),
])
def test_record_parsing_never_guesses(m, rc, out, want):
    run = lambda argv, **kw: _P(rc, out)
    if want is None:
        assert m.coolify_record(m.KINDS["coolify"], "5", APP, run=run) is None
    else:
        with pytest.raises(m.Refuse) as e:
            m.coolify_record(m.KINDS["coolify"], "5", APP, run=run)
        assert e.value.verdict == want


def test_record_refuses_unsafe_ids(m):
    with pytest.raises(m.Refuse):
        m.coolify_record(m.KINDS["coolify"], "5; drop", APP, run=lambda *a, **k: _P(0, b""))
    with pytest.raises(m.Refuse):
        m.coolify_record(m.KINDS["coolify"], "5", "x' or '1'='1", run=lambda *a, **k: _P(0, b""))


# ------------------------------------------------------------------ a full run: report, journal, exit code

def _declare(tmp_path, d):
    body = "\n".join([
        "schema = 1", f'name = "{d["name"]}"', f'box = "{d["box"]}"', f'kind = "{d["kind"]}"',
        f'env_file = "{d["env_file"]}"', f'ref = "{d["ref"]}"', f'app_var = "{d["app_var"]}"',
        'require_abilities = ["read", "write", "deploy"]', f'runbook = "{d["runbook"]}"',
        f'discover = {json.dumps(d["discover"])}', 'verified_allowlist_sha256 = ""', 'verified_scopes_sha256 = ""',
        "[[consumers]]", f'path = "{d["consumers"][0]["path"]}"', 'base = "http://127.0.0.1:8000"', ""])
    (tmp_path / "decl" / f'{d["name"]}.toml').write_text(body, encoding="utf-8")


ALL_RECORDS = [record(), record(stored="0" * 64), lambda k, i, a: None, record(paused=True),
               record(roles=["member"], admin=False), record(api_on=False), record(abilities=["read"])]


@pytest.mark.parametrize("rec", ALL_RECORDS)
def test_full_run_never_leaks_in_report_or_journal(m, tmp_path, capsys, rec):
    _declare(tmp_path, decl(write_store(tmp_path)))
    m.KINDS["coolify"]["record"] = rec
    m.run_probe("test_api")
    rep_text = (tmp_path / "rep" / "test_api.json").read_text()
    out = capsys.readouterr()
    assert not leaked(rep_text, out.out, out.err)


def test_full_run_ok(m, tmp_path, capsys):
    _declare(tmp_path, decl(write_store(tmp_path)))
    m.KINDS["coolify"]["record"] = record()
    assert m.run_probe("test_api") == 0
    rep = json.loads((tmp_path / "rep" / "test_api.json").read_text())
    assert rep["verdict"] == "OK" and rep["probe_ok"] and rep["expiry_state"] == "checked"
    assert rep["expiry_checked_at"] == rep["checked_at"]


def test_revoked_has_no_expiry_and_reads_as_read(m, tmp_path):
    _declare(tmp_path, decl(write_store(tmp_path)))
    m.KINDS["coolify"]["record"] = lambda k, i, a: None
    assert m.run_probe("test_api") == 1
    rep = json.loads((tmp_path / "rep" / "test_api.json").read_text())
    assert rep["verdict"] == "REVOKED" and rep["expiry_state"] == "gone" and rep["expiry_checked_at"]


def test_soft_failure_fails_only_after_five_runs_and_keeps_expiry(m, tmp_path):
    _declare(tmp_path, decl(write_store(tmp_path)))
    m.KINDS["coolify"]["record"] = record()
    assert m.run_probe("test_api") == 0
    first = json.loads((tmp_path / "rep" / "test_api.json").read_text())

    def boom(k, i, a):
        raise m.Refuse("METADATA_UNAVAILABLE", "query failed")
    m.KINDS["coolify"]["record"] = boom
    codes = [m.run_probe("test_api") for _ in range(5)]
    assert codes == [0, 0, 0, 0, 1]
    last = json.loads((tmp_path / "rep" / "test_api.json").read_text())
    assert last["expires_at"] == first["expires_at"]
    assert last["expiry_checked_at"] == first["expiry_checked_at"] and last["probe_ok"] is False


def test_bad_declaration_still_writes_a_report(m, tmp_path):
    (tmp_path / "decl" / "test_api.toml").write_text("not = [valid")
    assert m.run_probe("test_api") == 1
    rep = json.loads((tmp_path / "rep" / "test_api.json").read_text())
    assert rep["verdict"] == "BAD_DECLARATION"


def test_internal_error_carrying_the_secret_prints_only_its_class(m, tmp_path, capsys):
    _declare(tmp_path, decl(write_store(tmp_path)))

    def explode(k, i, a):
        raise ValueError("boom " + CANARY)
    m.KINDS["coolify"]["record"] = explode
    assert m.main(["--name=test_api"]) == 1
    out = capsys.readouterr()
    assert "ValueError" in out.err and not leaked(out.out, out.err)
    assert sys.excepthook is not sys.__excepthook__              # the quiet hooks were installed
    sys.excepthook = sys.__excepthook__


def test_bad_names_and_usage(m, capsys):
    assert m.run_probe("--fresh") == 1
    assert m.run_probe("Bad-Name") == 1
    assert m.run_probe("probe") == 1                              # reserved
    assert m.main([]) == 2 and m.main(["--name=x", "--fresh"]) == 2


def test_declaration_validation(m, tmp_path):
    good = decl(write_store(tmp_path))
    _declare(tmp_path, good)
    assert m.load_declaration("test_api")["kind"] == "coolify"
    p = tmp_path / "decl" / "test_api.toml"
    for bad in ['surprise = "x"\n']:
        p.write_text(p.read_text() + bad)
        with pytest.raises(m.Refuse):
            m.load_declaration("test_api")
    _declare(tmp_path, decl(write_store(tmp_path), app_var="COOLIFY_API_TOKEN"))
    with pytest.raises(m.Refuse):
        m.load_declaration("test_api")                            # app_var may not be the token itself
    _declare(tmp_path, decl(write_store(tmp_path), app_var="DB_PASSWORD"))
    with pytest.raises(m.Refuse):
        m.load_declaration("test_api")                            # nor a secret-named variable


def test_parse_stamp_survives_impossible_dates(m):
    assert m.parse_stamp("2027-02-30T00:00:00Z") is None


# ------------------------------------------------------------------ the checker checks itself

def _healthy(m, tmp_path, d=None):
    _declare(tmp_path, d or decl(write_store(tmp_path)))
    m.KINDS["coolify"]["record"] = record()
    m.run_probe("test_api")
    (tmp_path / "decl" / "probe.sha256").write_text(m.self_sha256() + "\n")


def _fresh(m, **kw):
    args = dict(check_timer=lambda u: True, check_failed=lambda u: False, uptime=lambda: 600)
    args.update(kw)
    return m.run_fresh(**args)


def test_fresh_healthy_writes_heartbeat(m, tmp_path, capsys):
    _healthy(m, tmp_path)
    assert _fresh(m) == 0
    hb = json.loads((tmp_path / "fresh.json").read_text())
    assert hb["healthy"] and hb["tracked"] == 1
    assert not leaked(capsys.readouterr().out)


def test_fresh_zero_declarations(m, tmp_path):
    (tmp_path / "decl" / "probe.sha256").write_text(m.self_sha256())
    assert _fresh(m) == 1


@pytest.mark.parametrize("breakit", ["stale", "future", "orphan", "pin", "nopin", "timer", "hygiene", "noreport"])
def test_fresh_catches_each_problem(m, tmp_path, breakit):
    _healthy(m, tmp_path)
    rp = tmp_path / "rep" / "test_api.json"
    rep = json.loads(rp.read_text())
    now = datetime.now(timezone.utc)
    timer_ok = True
    if breakit == "stale":
        rep["checked_at"] = (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif breakit == "future":
        rep["checked_at"] = (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    elif breakit == "orphan":
        (tmp_path / "rep" / "ghost.json").write_text("{}")
    elif breakit == "pin":
        (tmp_path / "decl" / "probe.sha256").write_text("0" * 64)
    elif breakit == "nopin":
        (tmp_path / "decl" / "probe.sha256").unlink()
    elif breakit == "timer":
        timer_ok = False
    elif breakit == "hygiene":
        rep["store_stderr_bytes"] = 12
    if breakit == "noreport":
        rp.unlink()
    else:
        rp.write_text(json.dumps(rep))
    assert _fresh(m, check_timer=lambda u: timer_ok) == 1
    assert json.loads((tmp_path / "fresh.json").read_text())["healthy"] is False


def test_fresh_does_not_double_a_failing_probe(m, tmp_path):
    _healthy(m, tmp_path)
    rp = tmp_path / "rep" / "test_api.json"
    rep = json.loads(rp.read_text())
    rep.update(verdict="STORE_BROKEN", store_exit=1, store_stderr_bytes=40,
               checked_at=(datetime.now(timezone.utc) - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    rp.write_text(json.dumps(rep))
    assert _fresh(m, check_failed=lambda u: True) == 0            # the probe unit is alerting; fresh stays quiet
    (tmp_path / "decl" / "test_api.toml").write_text("broken = [")
    assert _fresh(m, check_failed=lambda u: True) == 0            # BAD_DECLARATION is the probe unit's to report


def test_fresh_boot_grace(m, tmp_path):
    _healthy(m, tmp_path)
    rp = tmp_path / "rep" / "test_api.json"
    rep = json.loads(rp.read_text())
    rep["checked_at"] = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rp.write_text(json.dumps(rep))
    assert _fresh(m, uptime=lambda: 5) == 0
    assert _fresh(m, uptime=lambda: 60) == 1


def test_fresh_finds_an_undeclared_consumer(m, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    newone = bindir / "newone"
    newone.write_text("COOLIFY_API_TOKEN")
    os.chmod(newone, 0o755)
    _healthy(m, tmp_path, decl(write_store(tmp_path), discover=[str(bindir)]))
    assert _fresh(m) == 1


def test_discovery_counts_only_programs(m, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, mode, body in [("declared.sh", 0o755, "COOLIFY_API_TOKEN"), ("newone.sh", 0o755, "COOLIFY_API_TOKEN"),
                             ("notes.txt", 0o644, "COOLIFY_API_TOKEN"), (".bash_history", 0o600, "COOLIFY_API_TOKEN"),
                             ("old.sh.bak-1", 0o755, "COOLIFY_API_TOKEN"), ("other.sh", 0o755, "nothing")]:
        p = bindir / name
        p.write_text(body)
        os.chmod(p, mode)
    d = decl(write_store(tmp_path), discover=[str(bindir)],
             consumers=[{"path": str(bindir / "declared.sh"), "base": "x"}])
    assert m.undeclared_consumers(d) == [str(bindir / "newone.sh")]


def test_timer_check(m, monkeypatch):
    class R:
        def __init__(self, out):
            self.stdout = out
    cases = [("ActiveState=active\nNextElapseUSecRealtime=Wed 2026-12-16 13:25:00 EST\nNextElapseUSecMonotonic=0\n", True),
             ("ActiveState=active\nNextElapseUSecRealtime=\nNextElapseUSecMonotonic=1d 2h\n", True),
             ("ActiveState=active\nNextElapseUSecRealtime=\nNextElapseUSecMonotonic=infinity\n", False),
             ("ActiveState=inactive\nNextElapseUSecRealtime=\nNextElapseUSecMonotonic=\n", False)]
    for out, want in cases:
        monkeypatch.setattr(m.subprocess, "run", lambda *a, _o=out, **k: R(_o))
        assert m.timer_scheduled("x.timer") == want


def test_stale_constants_agree_with_the_reconciler():
    from orrery.reconciler.checks import credential_liveness as cl
    loader = importlib.machinery.SourceFileLoader("credprobe_c", str(PROBE))
    spec = importlib.util.spec_from_loader("credprobe_c", loader)
    p = importlib.util.module_from_spec(spec)
    loader.exec_module(p)
    assert p.STALE_MIN == cl._STALE_MIN


# ------------------------------------------------------------------ the SQL, against a real Postgres

SCHEMA_SQL = r"""
CREATE TABLE personal_access_tokens (id bigserial PRIMARY KEY, tokenable_type varchar, tokenable_id bigint,
  name varchar, token varchar(64), abilities text, scopes json, expires_at timestamp, paused_at timestamp,
  team_id varchar, last_used_at timestamp);
CREATE TABLE team_user (id bigserial PRIMARY KEY, team_id bigint, user_id bigint, role varchar);
CREATE TABLE projects (id bigserial PRIMARY KEY, team_id bigint);
CREATE TABLE environments (id bigserial PRIMARY KEY, project_id bigint);
CREATE TABLE applications (id bigserial PRIMARY KEY, uuid varchar, environment_id bigint, deleted_at timestamp);
CREATE TABLE instance_settings (id bigserial PRIMARY KEY, is_api_enabled boolean, allowed_ips text);
INSERT INTO projects (id, team_id) VALUES (1, 0), (2, 9);
INSERT INTO environments (id, project_id) VALUES (1, 1), (2, 2);
INSERT INTO applications (uuid, environment_id, deleted_at) VALUES ('appok', 1, NULL), ('appgone', 1, now()),
  ('appother', 2, NULL);
INSERT INTO team_user (team_id, user_id, role) VALUES (0, 1, 'owner'), (0, 2, 'member'), (0, 3, 'admin');
INSERT INTO instance_settings (is_api_enabled, allowed_ips) VALUES (true, '');
"""


def _token_sql(i, **over):
    f = {"type": r"App\Models\User", "uid": 1, "hash": "c" * 64, "abil": '["deploy","read","write"]',
         "scopes": "NULL", "exp": "NULL", "paused": "NULL", "team": "'0'"}
    f.update(over)
    return (f"INSERT INTO personal_access_tokens (id, tokenable_type, tokenable_id, name, token, abilities, scopes, "
            f"expires_at, paused_at, team_id) VALUES ({i}, '{f['type']}', {f['uid']}, 't', '{f['hash']}', "
            f"'{f['abil']}', {f['scopes']}, {f['exp']}, {f['paused']}, {f['team']});")


@pytest.fixture(scope="module")
def pg():
    if not shutil.which("docker"):
        pytest.skip("docker not available")
    name = "orrery-credtest-" + uuid.uuid4().hex[:8]
    r = subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_USER=coolify",
                        "-e", "POSTGRES_DB=coolify", "-e", "POSTGRES_PASSWORD=test", "postgres:16-alpine"],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("postgres:16-alpine could not start")
    try:
        for _ in range(60):
            if subprocess.run(["docker", "exec", name, "pg_isready", "-U", "coolify"],
                              capture_output=True).returncode == 0:
                break
            time.sleep(1)
        rows = [_token_sql(1), _token_sql(2, paused="now()"), _token_sql(3, uid=2),
                _token_sql(4, type="App\\Models\\Server"), _token_sql(5, team="NULL"),
                _token_sql(6, exp="'2020-01-01 00:00:00'"), _token_sql(7, scopes="'[\"x\"]'"),
                _token_sql(8, exp="'2031-06-01 12:34:56'"), _token_sql(9, uid=3)]
        sql = SCHEMA_SQL + "\n".join(rows) + "\n"
        subprocess.run(["docker", "exec", "-i", name, "psql", "-U", "coolify", "-d", "coolify", "-q",
                        "-v", "ON_ERROR_STOP=1", "-f", "-"], input=sql.encode(), check=True, capture_output=True)
        time.sleep(1)
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _rec(m, pg, token_id, app="appok"):
    kind = dict(m.KINDS["coolify"], db_container=pg)
    return m.coolify_record(kind, str(token_id), app)


def test_sql_against_real_postgres(m, pg):
    ok = _rec(m, pg, 1)
    assert ok["owned"] and ok["roles"] == ["owner"] and ok["admin"] and ok["app_in_team"] and ok["api_on"]
    assert ok["stored"] == "c" * 64 and ok["abilities"] == ["deploy", "read", "write"] and ok["expires_at"] == "never"
    assert _rec(m, pg, 2)["paused"]
    assert _rec(m, pg, 3)["roles"] == ["member"] and not _rec(m, pg, 3)["admin"]
    assert not _rec(m, pg, 4)["owned"]                            # not a user's token (backslashes reach SQL intact)
    assert not _rec(m, pg, 5)["owned"]                            # no team
    assert _rec(m, pg, 6)["expires_at"] == "2020-01-01T00:00:00Z"
    assert _rec(m, pg, 7)["scopes_sha256"]
    assert _rec(m, pg, 8)["expires_at"] == "2031-06-01T12:34:56Z"  # no time-zone shift
    assert not _rec(m, pg, 1, app="appgone")["app_in_team"]       # a deleted app is not in the team
    assert not _rec(m, pg, 1, app="appother")["app_in_team"]
    assert _rec(m, pg, 9)["roles"] == ["admin"] and _rec(m, pg, 9)["admin"]   # admin counts, not only owner
    assert _rec(m, pg, 99) is None                                # no such token: the only way to REVOKED


def test_sql_is_read_only(m, pg):
    p = subprocess.run(["docker", "exec", "-i", "-e", "PGOPTIONS=-c default_transaction_read_only=on", pg, "psql",
                        "-U", "coolify", "-d", "coolify", "-AtX", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                       input=b"DELETE FROM personal_access_tokens;\n", capture_output=True)
    assert p.returncode != 0


# ------------------------------------------------------------------ the small helpers the self-check relies on

def test_unit_failed_reads_systemctl(m, monkeypatch):
    class R:
        def __init__(self, out):
            self.stdout = out
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: R("ActiveState=failed\n"))
    assert m.unit_failed("x.service")
    monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: R("ActiveState=inactive\n"))
    assert not m.unit_failed("x.service")


def test_uptime_minutes_reads_proc(m, tmp_path):
    f = tmp_path / "uptime"
    f.write_text("600.5 1200.0\n")
    m.UPTIME_FILE = str(f)
    assert 10.0 <= m.uptime_minutes() < 10.1


def test_names_and_listing(m, tmp_path):
    assert not m.valid_name("probe") and m.valid_name("test_api")
    (tmp_path / "decl" / "adir.toml").mkdir()
    assert "adir" not in m.list_declarations()
    _declare(tmp_path, decl(write_store(tmp_path), ref="APP_ID_VALUE", app_var="APP_ID_VALUE"))
    with pytest.raises(m.Refuse):
        m.load_declaration("test_api")                            # the app variable may not be the token's


def test_store_broken_through_real_bash(m, tmp_path, monkeypatch):
    s = tmp_path / "hang.env"
    s.write_text("sleep 30\n")
    monkeypatch.setattr(m, "STORE_TIMEOUT_S", 1)
    r = m.assess(decl(s), record=record())
    assert r["verdict"] == "STORE_BROKEN" and r["store_exit"] == "timeout"


def test_probe_and_expiry_watch_agree_on_paths_and_windows():
    loader = importlib.machinery.SourceFileLoader("credprobe_t", str(PROBE))
    spec = importlib.util.spec_from_loader("credprobe_t", loader)
    p = importlib.util.module_from_spec(spec)
    loader.exec_module(p)
    wpath = PROBE.parent / "credential-expiry-watch"
    wl = importlib.machinery.SourceFileLoader("cew_t", str(wpath))
    ws = importlib.util.spec_from_loader("cew_t", wl)
    w = importlib.util.module_from_spec(ws)
    wl.exec_module(w)
    assert (w.REPORT_DIR, w.HEARTBEAT) == (p.REPORT_DIR, p.HEARTBEAT) == ("/var/lib/orrery/credentials",
                                                                         "/var/lib/orrery/credentials-fresh.json")
    assert p.HASHER == "/usr/bin/sha256sum"


def test_the_probe_runs_as_a_program(tmp_path):
    # Entry point end to end: usage errors exit 2, never an internal error.
    import subprocess as sp
    p = sp.run(["/usr/bin/python3", "-I", str(PROBE)], capture_output=True, text=True, timeout=60)
    assert p.returncode == 2 and "usage" in p.stderr and "internal error" not in p.stderr
