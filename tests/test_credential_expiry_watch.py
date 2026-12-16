"""bin/credential-expiry-watch: who speaks for each event, one email per event, recorded only when sent."""

import importlib.machinery
import importlib.util
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

WATCH = Path(__file__).resolve().parent.parent / "bin" / "credential-expiry-watch"
T0 = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def ts(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def w(monkeypatch, tmp_path):
    monkeypatch.setenv("CEW_MANIFEST", str(tmp_path / "manifest.json"))
    monkeypatch.setenv("CEW_STATE", str(tmp_path / "state.json"))
    monkeypatch.setenv("CEW_DECL_ROOT", str(tmp_path / "decl"))
    monkeypatch.setenv("CEW_ALERT", "/bin/true")
    (tmp_path / "decl" / "box-a").mkdir(parents=True)
    (tmp_path / "decl" / "box-a" / "test_api.toml").write_text(
        'name = "test_api"\nbox = "box-a"\nrunbook = "docs/runbook.md"\n')
    loader = importlib.machinery.SourceFileLoader("cew", str(WATCH))
    spec = importlib.util.spec_from_loader("cew", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def report(expires_at, t, state="checked", verdict="OK", age_min=2):
    return json.dumps({"name": "test_api", "verdict": verdict, "expiry_state": state,
                       "expires_at": ts(expires_at) if expires_at else None,
                       "checked_at": ts(t - timedelta(minutes=age_min))})


class Outbox:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    def __call__(self, subject, body):
        self.sent.append(subject)
        return self.ok


def run(w, rep, t, box=None, hb_age_min=3, reachable=True):
    box = box or Outbox()

    def read(b, path, attempts=1):
        if not reachable:
            return "unreadable", "the network (no answer)"
        if path.endswith("credentials-fresh.json"):
            if hb_age_min is None:
                return "missing", None
            return "ok", json.dumps({"checked_at": ts(t - timedelta(minutes=hb_age_min))})
        return ("ok", rep) if rep is not None else ("missing", None)
    code = w.main(read=read, sender=box, t=t)
    return code, box.sent


def test_far_from_expiry_is_quiet(w):
    assert run(w, report(T0 + timedelta(days=200), T0), T0) == (0, [])


def test_each_threshold_once_every_six_hours_and_expiry_day_is_the_probes(w):
    exp = T0 + timedelta(days=40)
    subjects = []
    for step in range(0, 4 * 42):
        t = T0 + timedelta(hours=6 * step)
        verdict = "EXPIRED" if t >= exp else "OK"
        subjects += run(w, report(exp, t, verdict=verdict), t)[1]
    bands = [s.split("in ")[1].split(" ")[0] for s in subjects if "EXPIRES in" in s]
    assert bands == ["30", "14", "7", "3", "1"]
    assert len(subjects) == 5                                      # nothing else: expiry day is the probe's email


def test_a_credential_failing_for_another_reason_still_gets_thresholds(w):
    exp = T0 + timedelta(days=31)
    subjects = []
    for day in range(0, 31):
        t = T0 + timedelta(days=day)
        subjects += run(w, report(exp, t, verdict="ALLOWLIST_UNVERIFIED"), t)[1]
    assert [s for s in subjects if "EXPIRES in" in s] and len(subjects) == 5


def test_revoked_and_expired_belong_to_the_probe(w):
    for v, state in (("REVOKED", "gone"), ("EXPIRED", "checked")):
        assert run(w, report(T0 - timedelta(days=1), T0, state=state, verdict=v), T0)[1] == []


def test_stopped_probe_with_running_checker_is_the_checkers(w):
    # The report is a day old but the heartbeat is fresh: the checker's unit is failing and emailing. Silence here.
    for h in range(0, 8):
        t = T0 + timedelta(hours=6 * h)
        assert run(w, report(T0 + timedelta(days=200), T0, age_min=60 * 24), t)[1] == []


def test_stopped_checker_one_email_per_box_then_one_recovery(w):
    sent = []
    for h in range(0, 8):                                          # two days of runs every 6 h, everything stopped
        t = T0 + timedelta(hours=6 * h)
        sent += run(w, report(T0 + timedelta(days=200), T0, age_min=60 * 24), t, hb_age_min=60 * 30)[1]
    assert len(sent) == 1 and "CHECK NOT RUNNING" in sent[0] and "(checker)" in sent[0]
    t = T0 + timedelta(days=3)
    back = run(w, report(T0 + timedelta(days=200), t), t)[1]       # everything running again
    assert len(back) == 1 and "OK again" in back[0] and "(checker)" in back[0]
    t2 = t + timedelta(hours=6)
    assert run(w, report(T0 + timedelta(days=200), t2), t2)[1] == []


def test_stopped_checker_recovery_is_sent_once(w):
    t1 = T0
    run(w, None, t1, hb_age_min=None)                              # heartbeat missing: one email
    t2 = T0 + timedelta(hours=6)
    sent = run(w, report(T0 + timedelta(days=200), t2), t2)[1]
    assert len(sent) == 1 and "OK again" in sent[0] and "(checker)" in sent[0]


def test_unreadable_box_is_the_fleet_alerters_first_then_this_units(w):
    codes = []
    for h in range(0, 9):                                          # 48 h, every 6 h
        t = T0 + timedelta(hours=6 * h)
        code, sent = run(w, None, t, reachable=False)
        assert sent == []                                          # never an email from this watch about it
        codes.append(code)
    assert codes[:4] == [0, 0, 0, 0] and all(c == 1 for c in codes[4:])   # blind 24 h: the unit fails, naming the box
    t = T0 + timedelta(hours=60)
    assert run(w, report(T0 + timedelta(days=200), t), t)[0] == 0         # readable again: green


def test_unreachable_box_keeps_its_state(w, tmp_path):
    run(w, report(T0 + timedelta(days=10), T0), T0)                # 14-day email sent and recorded
    run(w, None, T0 + timedelta(hours=6), reachable=False)
    t = T0 + timedelta(hours=12)
    assert run(w, report(T0 + timedelta(days=10), t), t)[1] == []  # not re-sent after the box comes back


def test_replacement_after_a_silent_state_is_judged_afresh(w):
    run(w, report(None, T0, state="gone", verdict="REVOKED"), T0)
    t = T0 + timedelta(hours=6)
    assert any("EXPIRES in 14" in s for s in run(w, report(t + timedelta(days=10), t), t)[1])


def test_renewal_sends_one_ok_again(w):
    run(w, report(T0 + timedelta(days=10), T0), T0)
    t = T0 + timedelta(hours=6)
    sent = run(w, report(T0 + timedelta(days=400), t), t)[1]
    assert len(sent) == 1 and "OK again" in sent[0]


def test_failed_send_is_not_recorded_and_fails_the_unit(w):
    code, sent = run(w, report(T0 + timedelta(days=10), T0), T0, Outbox(ok=False))
    assert code == 1 and len(sent) == 1
    t = T0 + timedelta(hours=1)
    code, sent = run(w, report(T0 + timedelta(days=10), t), t)     # retried on the next run, then recorded
    assert code == 0 and len(sent) == 1


def test_manifest_entries(w, tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps({"credentials": [
        {"name": "hand-recorded", "expires_at": ts(T0 - timedelta(days=1)), "renew": "x"},
        {"name": "hand-bad-date", "expires_at": "2027-02-30T00:00:00Z"}]}))
    s1 = run(w, report(T0 + timedelta(days=200), T0), T0)[1]
    s2 = run(w, report(T0 + timedelta(days=200), T0 + timedelta(hours=6)), T0 + timedelta(hours=6))[1]
    assert sum("EXPIRED: hand-recorded" in s for s in s1 + s2) == 1
    assert sum("UNKNOWN: hand-bad-date" in s for s in s1 + s2) == 1


def test_nothing_tracked_fails(w, tmp_path):
    (tmp_path / "decl" / "box-a" / "test_api.toml").unlink()
    assert run(w, None, T0)[0] == 1


def test_unset_decl_root_fails(w, monkeypatch):
    monkeypatch.setattr(w, "DECL_ROOT", "")
    assert run(w, None, T0)[0] == 1


def test_garbage_manifest_fails(w, tmp_path):
    (tmp_path / "manifest.json").write_text("not json")
    assert run(w, report(T0 + timedelta(days=200), T0), T0)[0] == 1


def test_untrusted_report_fields_are_silent_not_crashing(w):
    bad = json.dumps({"name": "other", "expiry_state": "checked", "expires_at": "soon"})
    assert run(w, bad, T0) == (0, [])


class _P:
    def __init__(self, rc, out=b""):
        self.returncode, self.stdout, self.stderr = rc, out, b""


def test_ssh_read_statuses_and_retries(w, monkeypatch):
    monkeypatch.setattr(w, "READ_PAUSE_S", 0)
    calls = []
    assert w.ssh_read("b", "/x", 3, run=lambda *a, **k: calls.append(1) or _P(255))[0] == "unreadable"
    assert len(calls) == 3
    calls.clear()
    assert w.ssh_read("b", "/x", 3, run=lambda *a, **k: calls.append(1) or _P(1)) == ("missing", None)
    assert len(calls) == 1                                         # the box answered: no retry
    assert w.ssh_read("b", "/x", 3, run=lambda *a, **k: _P(0, b'{"a": 1}')) == ("ok", '{"a": 1}')
    for err, cause in ((b"Host key verification failed.\r\n", "host key"), (b"root@x: Permission denied (publickey).",
                       "refused the key"), (b"", "unknown"), (b"ssh: Could not resolve hostname x", "no such host")):
        r = _P(255)
        r.stderr = err
        status, why = w.ssh_read("b", "/x", 1, run=lambda *a, **k: r)
        assert status == "unreadable" and cause in why

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("ssh", 1)
    assert w.ssh_read("b", "/x", 2, run=timeout)[0] == "unreadable"


def test_stale_report_still_warns_once_and_outages_never_resend(w):
    exp = T0 + timedelta(days=5)
    sent = run(w, report(exp, T0, verdict="MISMATCH", age_min=60 * 30), T0)[1]   # failing AND stale: still warned
    assert sent == [s for s in sent if "EXPIRES in 7" in s] and len(sent) == 1
    for h, age in ((6, 60 * 36), (12, 2), (18, 60 * 40), (24, 2)):                # outages come and go
        t = T0 + timedelta(hours=h)
        assert run(w, report(exp, t, age_min=age), t)[1] == []


def test_checker_window_is_sixty_minutes(w):
    assert run(w, report(T0 + timedelta(days=200), T0), T0, hb_age_min=30)[1] == []
    sent = run(w, report(T0 + timedelta(days=200), T0), T0 + timedelta(minutes=1), hb_age_min=90)[1]
    assert len(sent) == 1 and "CHECK NOT RUNNING" in sent[0]


def test_new_expiry_date_is_a_new_token(w):
    run(w, report(T0 + timedelta(days=10), T0), T0)                # 14-day warning for token A
    t = T0 + timedelta(hours=6)
    sent = run(w, report(t + timedelta(days=12), t), t)[1]         # token B, also inside 14 days
    assert sent == [s for s in sent if "EXPIRES in 14" in s] and len(sent) == 1


def test_overdue_hidden_behind_another_verdict_is_still_the_probes(w):
    assert run(w, report(T0 - timedelta(days=2), T0, verdict="MISMATCH"), T0)[1] == []


def test_any_read_failure_with_any_message_fails_the_unit_after_24h(w):
    for cause in ("ssh refused the key (revoked or not authorized)", "unknown (ssh printed no reason)",
                  "no such host or alias"):
        box = Outbox()
        read = lambda b, path, attempts=1, c=cause: ("unreadable", c)
        assert w.main(read=read, sender=box, t=T0) == 0 and box.sent == []
        assert w.main(read=read, sender=box, t=T0 + timedelta(hours=25)) == 1 and box.sent == []
        w.main(read=lambda b, path, attempts=1: ("ok", json.dumps({"checked_at": ts(T0 + timedelta(hours=26))}))
               if path.endswith("fresh.json") else ("ok", report(T0 + timedelta(days=200), T0 + timedelta(hours=26))),
               sender=box, t=T0 + timedelta(hours=26))                # reset for the next cause


def test_unreachable_mid_box_leaves_the_rest_of_the_box_alone(w, tmp_path):
    (tmp_path / "decl" / "box-a" / "z_api.toml").write_text('name = "z_api"\nbox = "box-a"\nrunbook = "r"\n')

    def read(b, path, attempts=1):
        if path.endswith("credentials-fresh.json"):
            return "ok", json.dumps({"checked_at": ts(T0)})
        if path.endswith("test_api.json"):
            return "unreadable", "the network (no answer)"
        return "ok", json.dumps({"name": "z_api", "verdict": "OK", "expiry_state": "checked",
                                 "expires_at": ts(T0 + timedelta(days=5)), "checked_at": ts(T0)})
    box = Outbox()
    w.main(read=read, sender=box, t=T0)
    assert not any("z_api" in s for s in box.sent)


def test_heartbeat_read_is_retried_reports_are_not(w):
    seen = {}

    def read(b, path, attempts=1):
        seen[path.rsplit("/", 1)[-1]] = attempts
        if path.endswith("credentials-fresh.json"):
            return "ok", json.dumps({"checked_at": ts(T0)})
        return "ok", report(T0 + timedelta(days=200), T0)
    w.main(read=read, sender=Outbox(), t=T0)
    assert seen["credentials-fresh.json"] == w.READ_ATTEMPTS > 1 and seen["test_api.json"] == 1


def test_a_missing_report_for_a_while_never_resends_a_band(w):
    exp = T0 + timedelta(days=10)
    assert len(run(w, report(exp, T0), T0)[1]) == 1                # 14-day warning
    t = T0 + timedelta(hours=6)
    assert run(w, None, t)[1] == []                                # report missing: silent, memory kept
    t2 = T0 + timedelta(hours=12)
    assert run(w, report(exp, t2), t2)[1] == []                    # same date back: not re-sent


def test_threshold_from_a_stale_report_says_so(w):
    sent = run(w, report(T0 + timedelta(days=5), T0, age_min=60 * 30), T0)[1]
    assert len(sent) == 1 and "(as last read)" in sent[0]


def test_no_double_recovery_after_the_probe_owned_it(w):
    run(w, report(T0 + timedelta(days=10), T0), T0)                # 14-day warning, token A
    t1 = T0 + timedelta(hours=6)
    assert run(w, report(None, t1, state="gone", verdict="REVOKED"), t1)[1] == []    # deleted: the probe's
    t2 = T0 + timedelta(hours=12)
    assert run(w, report(t2 + timedelta(days=400), t2), t2)[1] == []                 # replaced: probe RECOVERED only


def test_reach_marker_cleared_when_readable_and_dropped_when_undeclared(w, tmp_path):
    run(w, None, T0, reachable=False)
    state = json.loads((tmp_path / "state.json").read_text())
    assert "box-a/(reach)" in state
    t = T0 + timedelta(hours=6)
    run(w, report(T0 + timedelta(days=200), t), t)
    assert "box-a/(reach)" not in json.loads((tmp_path / "state.json").read_text())
    run(w, None, t + timedelta(hours=6), reachable=False)               # unreadable again: a fresh count
    assert run(w, None, t + timedelta(hours=12), reachable=False)[0] == 0
    (tmp_path / "decl" / "box-a" / "test_api.toml").unlink()
    (tmp_path / "manifest.json").write_text(json.dumps({"credentials": [{"name": "hand", "expires_at": ts(T0)}]}))
    run(w, None, t + timedelta(hours=18))
    assert not any(k.endswith("(reach)") for k in json.loads((tmp_path / "state.json").read_text()))


def test_clock_going_backwards_does_not_hide_a_box(w, tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({"box-a/(reach)": {"since": ts(T0 + timedelta(days=365))}}))
    codes = [run(w, None, T0 + timedelta(hours=6 * h), reachable=False)[0] for h in range(0, 6)]
    assert codes[-1] == 1                                                # counted from now, not from the future


def test_the_program_runs_as_a_program_and_exits_zero(tmp_path):
    # Entry point end to end: a clean run must exit 0 (sys.exit raises SystemExit; it must never be caught as an error).
    import os
    import subprocess as sp
    (tmp_path / "decl").mkdir()
    (tmp_path / "manifest.json").write_text(json.dumps(
        {"credentials": [{"name": "hand", "expires_at": "2099-01-01T00:00:00Z", "renew": "x"}]}))
    env = dict(os.environ, CEW_MANIFEST=str(tmp_path / "manifest.json"), CEW_STATE=str(tmp_path / "state.json"),
               CEW_DECL_ROOT=str(tmp_path / "decl"), CEW_ALERT="/bin/true")
    p = sp.run(["/usr/bin/python3", "-I", str(WATCH)], env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and "internal error" not in p.stderr, (p.returncode, p.stderr)
    (tmp_path / "manifest.json").write_text("not json")
    assert sp.run(["/usr/bin/python3", "-I", str(WATCH)], env=env, capture_output=True, timeout=60).returncode == 1
