"""change-check: one fixture per rule, both directions (a compliant change passes; each defect is named)."""

from __future__ import annotations

import hashlib
import json
import os
import time

from orrery.changes import check, cli

WORDS = " ".join("word%d" % (i % 9) for i in range(60))
IDEAL = "## Ideal\nEveryone sees what changed the same day, and nothing breaks for the people who rely on it.\n"
VERDICT_OK = "\nVerdict: ready, no blocker.\n"


def write(d, name, text):
    os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
    with open(os.path.join(d, name), "w") as fh:
        fh.write(text)


def full_change(d, *, ideal=True, research=True, plan=True, audit_plan=True, ticks=0, actual=True,
                approval=True, tier="full", stamp=False, actual_marks=("AC1 MET", "AC2 GAP"), verdict=VERDICT_OK):
    write(d, "proposal.md", "# P\n\n" + (IDEAL if ideal else "## Why\nx\n"))
    if research:
        write(d, "research.md", "# R\n" + WORDS + "\nsource: https://example.org/spec\n")
    if plan:
        write(d, "design.md", "# D\n" + WORDS + "\n")
        write(d, "tasks.md", "# T\n## Acceptance\n- AC1 it works\n- AC2 it is fast\n\n## Build\n"
              + "".join("- [x] step %d\n" % i for i in range(ticks)) + "- [ ] later\n")
    if audit_plan:
        write(d, "audit-plan.md", "# Audit\n" + WORDS + verdict + ("review-run: abc\n" if stamp else ""))
    if actual:
        write(d, "audit-actual.md", "# Actual\n" + WORDS + "\n" + "\n".join("- " + m for m in actual_marks) + "\n")
    toml = 'tier = "%s"\n' % tier if tier else ""
    if tier and approval:
        toml += '[[approvals]]\nstage = 4\nby = "operator"\ndate = "2026-12-17"\n'
    if toml:
        write(d, "change.toml", toml)


def mini(d, stages, tier="mini", toml=True):
    write(d, "change.md", "\n".join("## %d %s\n%s" % (k, n, body) for k, n, body in stages))
    if toml:
        write(d, "change.toml", 'tier = "%s"\n' % tier)


MINI_OK = [(1, "Ideal", "people see the right price at once"), (2, "Research", "two places compute it today"),
           (3, "Plan", "one function, both callers use it"), (4, "Audit plan", "Verdict: ready. The reviewer found nothing to change"),
           (5, "Build", "function written and both callers switched"), (6, "Implement", "deployed after the gates passed"),
           (7, "Audit actual", "AC price shown right on both pages MET")]


def codes(rep):
    return {f.code for f in rep.findings}


def fails(rep):
    return {f.code for f in rep.findings if f.severity == "FAIL"}


# ---- the full folder
def test_compliant_full_change_reaches_stage_7_with_no_fail(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=3, stamp=True)
    r = check.analyze(d)
    assert r.stage == 7 and not fails(r) and r.ticks == 3
    assert "NOT_INDEPENDENT" not in codes(r) and "OPEN_GAP" in codes(r)


def test_ticks_before_plan_audit_fail(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=2)
    r = check.analyze(d)
    assert "BUILT_BEFORE_PLAN_AUDIT" in fails(r) and r.stage == 3


def test_numbered_and_plus_ticks_count(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False)
    write(d, "tasks.md", "# T\n## Acceptance\n- AC1 x\n1. [x] did it\n+ [x] and this\n")
    r = check.analyze(d)
    assert r.ticks == 2 and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_a_blocking_verdict_is_not_a_passed_audit(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, verdict="\nVerdict: NOT READY. 3 blockers. Do not start.\n")
    r = check.analyze(d)
    assert not r.present[4] and "PLAN_AUDIT_BLOCKS" in codes(r) and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_the_last_verdict_decides_and_prose_is_not_a_verdict(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False, verdict="\nVerdict: not ready.\n\nRound 2\nVerdict: ready.\n")
    assert check.analyze(d).present[4]
    full_change(d, actual=False, verdict="\nwe go through it next week, approved by nobody yet\n")
    assert not check.analyze(d).present[4]


def test_full_tier_needs_the_operator_stage4_approval_before_ticks(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, approval=False, actual=False)
    assert "NO_STAGE4_APPROVAL" in fails(check.analyze(d))


def test_a_listed_change_is_warned_not_failed_for_the_approval_and_mtimes_do_not_matter(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, approval=False, actual=False)
    for f in os.listdir(d):
        os.utime(os.path.join(d, f), (0, 0))                 # back-dated files change nothing
    assert "NO_STAGE4_APPROVAL" in fails(check.analyze(d))
    r = check.analyze(d, {"legacy": False, "x_count": 0, "hashes": set()})
    assert "NO_STAGE4_APPROVAL" in codes(r) and "NO_STAGE4_APPROVAL" not in fails(r)


def test_declaring_a_lower_tier_on_a_full_folder_fails(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, approval=False, actual=False, tier="mini")
    r = check.analyze(d)
    assert "TIER_MISMATCH" in fails(r) and "NO_STAGE4_APPROVAL" in fails(r)


def test_missing_toml_reads_as_full_and_is_reported(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, tier=None, ticks=1, actual=False)
    r = check.analyze(d)
    assert r.tier == "full" and not r.tier_declared and "NO_TIER" in codes(r) and "NO_STAGE4_APPROVAL" in fails(r)


def test_hollow_and_repetitive_ideals_fail_and_a_short_real_one_passes(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "proposal.md", "# P\n## Ideal\nbe good\n## Why\n" + WORDS)
    r = check.analyze(d)
    assert "HOLLOW" in fails(r) and r.stage == 0 and "STAGE_SKIPPED" in fails(r)
    write(d, "proposal.md", "# P\n## Ideal\n" + "lorem " * 15 + "\n")
    assert not check.analyze(d).present[1]
    write(d, "proposal.md", "# P\n## Ideal\nNo user data leaves the phone unless they choose to share it.\n")
    assert check.analyze(d).present[1]


def test_research_needs_a_real_source(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "research.md", "# R\n" + WORDS + "\nread/write and/or input/output\n")
    r = check.analyze(d)
    assert not r.present[2] and "HOLLOW" in fails(r)
    for src in ("see orrery/changes/check.py:42", "see /opt/app/src/main.py", "see ./lib/x.py"):
        write(d, "research.md", "# R\n" + WORDS + "\n" + src + "\n")
        assert check.analyze(d).present[2], src


def test_plan_needs_acceptance_criteria(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "tasks.md", "# T\n- [ ] a\n")
    r = check.analyze(d)
    assert not r.present[3] and "HOLLOW" in fails(r)


def test_acceptance_may_be_in_the_proposal_numbered_per_task_or_as_spec_scenarios(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    write(d, "tasks.md", "# T\n- [ ] a\n")
    write(d, "proposal.md", "# P\n" + IDEAL + "## Acceptance criteria (expected behaviour)\n1. it works\n")
    assert check.analyze(d).present[3]
    write(d, "proposal.md", "# P\n" + IDEAL)
    write(d, "tasks.md", "# T\n- [ ] 1.1 build it\n  - AC: the page shows the price\n")
    assert check.analyze(d).present[3]
    write(d, "tasks.md", "# T\n- [ ] a\n")
    write(d, "specs/pricing/spec.md", "## ADDED Requirements\n### Requirement: price\n#### Scenario: shown\n- WHEN x\n- THEN y\n")
    assert check.analyze(d).present[3]


def test_split_plan_audits_count(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=1)
    write(d, "audit-plan-correctness.md", "# A\n" + WORDS + "\n")
    write(d, "audit-plan-lenses.md", "# B\n" + WORDS + "\nVerdict: ready\n")
    r = check.analyze(d)
    assert r.present[4] and "BUILT_BEFORE_PLAN_AUDIT" not in fails(r)


def test_no_design_md_with_a_full_proposal_is_a_warning(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    os.remove(os.path.join(d, "design.md"))
    write(d, "proposal.md", "# P\n" + IDEAL + "## What changes\n" + " ".join(["design"] * 160) + "\n")
    r = check.analyze(d)
    assert r.present[3] and "NO_DESIGN" in codes(r) and "HOLLOW" not in fails(r)
    write(d, "proposal.md", "# P\n" + IDEAL)
    assert not check.analyze(d).present[3]


def test_unstamped_plan_audit_is_warned_not_independent(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    assert any(f.code == "NOT_INDEPENDENT" and f.severity == "WARN" for f in check.analyze(d).findings)


# ---- stage 7
def test_audit_actual_must_mark_every_criterion(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=("AC1 MET",))
    r = check.analyze(d)
    assert "AUDIT_INCOMPLETE" in fails(r) and r.stage == 5


def test_placeholders_do_not_mark_and_not_met_is_a_gap(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=("| AC1 | MET/GAP: TBD |", "AC2 MET"))
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))
    full_change(d, ticks=1, actual_marks=("AC1 NOT MET", "AC2 MET"))
    r = check.analyze(d)
    assert r.stage == 7 and "OPEN_GAP" in codes(r)


def test_without_ac_ids_every_bullet_needs_its_own_mark(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=("all fine MET",))
    write(d, "tasks.md", "# T\n## Acceptance\n- a\n- b\n- c\n- d\n- [x] built\n")
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))
    full_change(d, ticks=1, actual_marks=("a MET", "b MET", "c MET", "d MET", "e MET"))
    write(d, "tasks.md", "# T\n## Acceptance\n- a\n- b\n- c\n- d\n- [x] built\n")
    assert check.analyze(d).stage == 7


def test_archived_changes_must_be_audited_and_fully_met(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual=False)
    assert "ARCHIVED_UNAUDITED" in fails(check.analyze(d, archived=True))
    full_change(d, ticks=1, stamp=True)                       # AC2 is a GAP
    assert "OPEN_GAP" in fails(check.analyze(d, archived=True))
    full_change(d, ticks=0, stamp=True, actual_marks=("AC1 MET", "AC2 MET"))
    assert "ARCHIVED_UNBUILT" in codes(check.analyze(d, archived=True))


# ---- change.md (mini / trivial)
def test_mini_change_md_compliant(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK)
    r = check.analyze(d)
    assert r.stage == 7 and not fails(r)


def test_a_change_md_without_toml_is_checked_as_mini(tmp_path):
    d = str(tmp_path / "c")
    write(d, "change.md", "## 1 Ideal\npeople see the right price at once\n- [x] shipped\n")
    r = check.analyze(d)
    assert r.tier == "mini" and "NO_TIER" in codes(r) and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)
    write(d, "change.md", "(tier: trivial)\n1 Ideal: typo gone\n")
    r = check.analyze(d)
    assert r.tier == "trivial" and r.tier_declared


def test_mini_results_stand_even_beside_a_later_check(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK[:6] + [(7, "Audit actual", "(a) real submission stored: MET. Live check after deploy: page loads")])
    assert check.analyze(d).stage == 7


def test_mini_stage_7_needs_a_result(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK[:6] + [(7, "Audit actual", "will check it after the deploy tomorrow")])
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))


def test_a_mini_in_progress_is_not_hollow(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK[:4] + [(5, "Build", ""), (6, "Implement", ""), (7, "Audit actual", "")])
    r = check.analyze(d)
    assert r.stage == 4 and not fails(r)


def test_mini_stages_out_of_order_are_warned(tmp_path):
    d = str(tmp_path / "c")
    mini(d, list(reversed(MINI_OK)))
    assert "STAGE_ORDER" in codes(check.analyze(d))


def test_trivial_one_liners_compliant_and_an_empty_line_is_hollow(tmp_path):
    d = str(tmp_path / "c")
    lines = ["1 Ideal: typo gone", "2 Research: grep shows one place", "3 Plan: fix it", "4 Audit: check passes",
             "5 Build: edited", "6 Implement: committed", "7 Audit actual: gates green"]
    write(d, "change.md", "\n".join(lines))
    write(d, "change.toml", 'tier = "trivial"\n')
    assert check.analyze(d).stage == 7
    write(d, "change.md", "\n".join(lines[:6] + ["7 Audit actual vs expected: git grep empty; push result below."]))
    assert check.analyze(d).stage == 7
    write(d, "change.md", "\n".join(lines[:6] + ["7 Audit actual: will check it after the deploy"]))
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))
    write(d, "change.md", "\n".join(lines[:3] + ["4 Audit:"] + lines[4:]))
    r = check.analyze(d)
    assert "HOLLOW" in fails(r) and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


# ---- overrides (emergency hotfix)
def test_an_override_excuses_a_skipped_stage_until_its_due_date(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, research=False, ticks=1, approval=False, tier=None)
    import datetime as dt
    write(d, "change.toml", 'tier = "full"\n[[approvals]]\nstage = 4\nby = "operator"\n'
          '[[overrides]]\nstage = 2\nby = "operator"\nreason = "outage"\ndate = "%s"\ndue = "2999-01-01"\n'
          % dt.date.today().isoformat())
    r = check.analyze(d)
    assert "STAGE_SKIPPED" not in fails(r) and any(f.code == "STAGE_OVERRIDDEN" and f.severity == "WARN" for f in r.findings)
    write(d, "change.toml", 'tier = "full"\n[[overrides]]\nstage = 2\nby = "operator"\nreason = "outage"\n'
          'date = "2000-01-01"\ndue = "2000-01-02"\n')
    assert "OVERRIDE_OVERDUE" in fails(check.analyze(d))


# ---- legacy
def _manifest(path, change, legacy=True, ticks=0, hashes=()):
    rows = ["# test", "C\t%s\t%d\t2026-01-01T00:00:00Z\t%s\t%d" % (change, ticks, "yes" if legacy else "no", len(hashes))]
    rows += ["F\t%s\tf\t%s\t1" % (change, h) for h in hashes]
    path.write_text("\n".join(rows) + "\n")
    return check.load_manifest(str(path))


def _hashes(d):
    return [hashlib.sha256(open(os.path.join(d, f), "rb").read().decode("utf-8", "replace").encode()).hexdigest()
            for f in os.listdir(d)]


def test_legacy_is_reported_not_failed_until_it_gains_ticks(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=2, tier=None)
    r = check.analyze(d, {"legacy": True, "x_count": 2, "hashes": set()})
    assert r.legacy and not fails(r) and any(f.severity == "LEGACY" for f in r.findings)
    full_change(d, audit_plan=False, actual=False, ticks=3, tier=None)
    assert "LEGACY_NEW_TICKS" in fails(check.analyze(d, {"legacy": True, "x_count": 2, "hashes": set()}))


def test_legacy_survives_relative_paths_and_archiving_but_not_a_rewrite(tmp_path, monkeypatch):
    root = tmp_path / "proj" / "openspec"
    c = root / "changes" / "feature-x"
    full_change(str(c), audit_plan=False, actual=False, ticks=1, tier=None)
    man = _manifest(tmp_path / "m.tsv", str(c), ticks=1, hashes=_hashes(str(c)))
    monkeypatch.chdir(tmp_path)
    for given in ("proj/openspec", "proj/./openspec"):
        reps = check.run([given], man)
        assert reps[0].legacy and not reps[0].failing(), given
    arch = root / "changes" / "archive" / "2026-12-20-feature-x"
    os.makedirs(arch.parent)
    os.rename(str(c), str(arch))
    full_change(str(arch), audit_plan=False, actual=True, ticks=1, tier=None)
    rep = check.run([str(root)], man)[0]
    assert rep.archived and rep.legacy
    for f in os.listdir(str(arch)):
        with open(os.path.join(str(arch), f), "a") as fh:
            fh.write("\nrewritten\n")
    rep = check.run([str(root)], man)[0]
    assert not rep.legacy and "LEGACY_REWRITTEN" in codes(rep)


# ---- robustness
def test_odd_files_never_hang_or_crash(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    os.remove(os.path.join(d, "tasks.md"))
    os.mkfifo(os.path.join(d, "tasks.md"))
    os.symlink("/dev/zero", os.path.join(d, "design.md.tmp"))
    os.remove(os.path.join(d, "design.md"))
    os.symlink("/dev/zero", os.path.join(d, "design.md"))
    write(d, "change.toml", 'tier = "full"\napprovals = 5\n')
    t = time.time()
    r = check.analyze(d)
    assert time.time() - t < 5 and "TOML_INVALID" in codes(r) and not r.present[3]


def test_a_bad_manifest_row_is_skipped_not_fatal(tmp_path):
    p = tmp_path / "m.tsv"
    p.write_text("C\t/x/y\tabc\t2026\tyes\t1\n")
    assert check.load_manifest(str(p))["by_path"]["/x/y"]["x_count"] == 0


def test_a_newline_in_a_folder_name_cannot_forge_a_report_line(tmp_path, capsys):
    root = tmp_path / "openspec"
    full_change(str(root / "changes" / "evil\n    FAIL FORGED: nope"), audit_plan=False, actual=False, ticks=1)
    cli.main([str(root)])
    out = capsys.readouterr().out
    assert "\n    FAIL FORGED" not in out and "\\n" in out


# ---- run, cli, determinism
def test_cli_modes(tmp_path, capsys):
    root = tmp_path / "p" / "q" / "openspec"
    full_change(str(root / "changes" / "bad"), audit_plan=False, actual=False, ticks=1)
    assert cli.main([str(root)]) == 0
    assert "BUILT_BEFORE_PLAN_AUDIT" in capsys.readouterr().out
    assert cli.main([str(root), "--gate"]) == 1
    assert cli.main(["--discover", str(tmp_path), "--gate"]) == 1
    assert cli.main([]) == 2
    assert cli.main([str(root), "--manifest", str(tmp_path / "missing.tsv")]) == 2


def test_json_is_parseable_and_deterministic(tmp_path, capsys):
    root = tmp_path / "openspec"
    full_change(str(root / "changes" / "ok"), ticks=1, stamp=True)
    full_change(str(root / "changes" / "bad"), audit_plan=False, actual=False, ticks=1)
    assert cli.main([str(root), "--json"]) == 0
    first = capsys.readouterr().out
    cli.main([str(root), "--json"])
    assert capsys.readouterr().out == first
    data = json.loads(first)
    assert data["summary"]["changes"] == 2


def test_invalid_toml_is_a_warning_not_a_crash(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "change.toml", "tier = [broken")
    r = check.analyze(d)
    assert "TOML_INVALID" in codes(r) and r.tier == "full"


def test_an_ordinary_lowercase_met_is_not_a_mark(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=("a MET", "we met on Monday to review b"))
    write(d, "tasks.md", "# T\n## Acceptance\n- a\n- b\n\n## Build\n- [x] built\n")
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))
    full_change(d, ticks=1, actual_marks=("a MET", "b MET"))
    write(d, "tasks.md", "# T\n## Acceptance\n- a\n- b\n\n## Build\n- [x] built\n")
    assert check.analyze(d).stage == 7


def test_only_regular_files_are_read(tmp_path):
    fifo = str(tmp_path / "pipe.md")
    os.mkfifo(fifo)
    assert check._read(fifo) is None
    os.symlink(str(tmp_path / "real.md"), str(tmp_path / "link.md"))
    (tmp_path / "real.md").write_text("x")
    assert check._read(str(tmp_path / "link.md")) is None and check._read(str(tmp_path / "real.md")) == "x"


# ---- v3 (review round 2)
def test_conditional_and_negated_verdicts_block(tmp_path):
    d = str(tmp_path / "c")
    for v in ("Verdict: not yet ready", "Verdict: do not proceed until B1 is fixed",
              "Verdict: ready once the 3 blockers are fixed", "Verdict: ready after F1 is applied"):
        full_change(d, ticks=1, verdict="\n" + v + "\n")
        r = check.analyze(d)
        assert not r.present[4] and "BUILT_BEFORE_PLAN_AUDIT" in fails(r), v
    full_change(d, actual=False, verdict="\nVerdict: ready, no blockers.\n")
    assert check.analyze(d).present[4]
    full_change(d, actual=False, verdict="\nVerdict: PASS. Matches the form, not the API, if the field stays hidden.\n")
    assert check.analyze(d).present[4]
    full_change(d, actual=False, verdict="\nVerdict: not ready. Fix the form first.\n")
    assert not check.analyze(d).present[4]


def test_a_blocking_stage4_in_change_md_is_not_an_audit(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK[:3] + [(4, "Audit plan", "Verdict: NOT READY, do not start.")] + MINI_OK[4:])
    r = check.analyze(d)
    assert not r.present[4] and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_an_oversized_tasks_file_is_reported(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False)
    write(d, "tasks.md", "# T\n## Acceptance\n- AC1 x\n" + "x" * (check.MAX_BYTES + 10) + "\n- [x] hidden\n")
    assert "TOO_LARGE" in fails(check.analyze(d))


def test_marks_must_be_structural_and_unambiguous(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=())
    write(d, "tasks.md", "# T\n## Acceptance\n- a\n- b\n\n## Build\n- [x] built\n")
    write(d, "audit-actual.md", "# Actual\n" + WORDS + "\nLegend: MET means done.\nNothing is MET until b ships.\n")
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))
    write(d, "audit-actual.md", "# Actual\n" + WORDS + "\n- a MET or GAP?\n- b MET\n")
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))
    write(d, "audit-actual.md", "# Actual\n" + WORDS + "\n| a | MET for the main path |\n| b | MET |\n")
    assert check.analyze(d).stage == 7


def test_lowercase_not_met_is_a_gap_and_fails_an_archived_change(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, stamp=True, actual_marks=("AC1: not MET", "AC2 MET"))
    assert "OPEN_GAP" in fails(check.analyze(d, archived=True))


def test_a_trivial_result_cannot_be_a_plan(tmp_path):
    d = str(tmp_path / "c")
    lines = ["1 Ideal: typo gone", "2 Research: one place", "3 Plan: fix it", "4 Audit: check passes",
             "5 Build: edited", "6 Implement: committed", "7 Audit actual: will check the page looks ok after deploy"]
    write(d, "change.md", "\n".join(lines))
    write(d, "change.toml", 'tier = "trivial"\n')
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))


def test_a_revised_acceptance_list_supersedes_the_first(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=("x MET", "y MET"))
    write(d, "tasks.md", "# T\n- [x] built\n")
    write(d, "proposal.md", "# P\n" + IDEAL + "## Acceptance criteria\n- a\n- b\n- c\n- d\n- e\n"
          "## Acceptance criteria (revised; supersedes the list above)\n- x\n- y\n")
    assert check.analyze(d).stage == 7


def test_a_folder_with_a_change_md_declared_mini_is_still_a_mismatch(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=2, approval=False, actual=False, tier="mini")
    write(d, "change.md", "## 1 Ideal\nfive words of real content\n")
    r = check.analyze(d)
    assert "TIER_MISMATCH" in fails(r) and r.ticks == 2


def test_a_mostly_rewritten_legacy_change_is_judged_in_full_and_loses_its_grace(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, approval=False, actual=False, tier=None)
    hashes = set(_hashes(d))
    keep = sorted(os.listdir(d))[0]
    for f in os.listdir(d):
        if f != keep:
            with open(os.path.join(d, f), "a") as fh:
                fh.write("\nnew work\n")
    r = check.analyze(d, {"legacy": True, "x_count": 1, "hashes": hashes})
    assert not r.legacy and not r.listed and "LEGACY_REWRITTEN" in codes(r) and "NO_STAGE4_APPROVAL" in fails(r)


def test_overrides_need_dates_and_expire(tmp_path):
    import datetime as dt
    today = dt.date.today().isoformat()
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=1, approval=False, tier=None)
    write(d, "change.toml", 'tier = "full"\n[[overrides]]\nstage = 4\nby = "operator"\nreason = "outage"\ndue = "9999"\n')
    r = check.analyze(d)
    assert "OVERRIDE_INVALID" in fails(r) and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)
    write(d, "change.toml", 'tier = "full"\n[[overrides]]\nstage = 4\nby = "operator"\nreason = "outage"\n'
          'date = "%s"\ndue = "2999-01-01"\n' % today)
    r = check.analyze(d)
    assert "BUILT_BEFORE_PLAN_AUDIT" not in fails(r) and "OVERRIDE_OVERDUE" not in fails(r)
    write(d, "change.toml", 'tier = "full"\n[[overrides]]\nstage = 4\nby = "operator"\nreason = "outage"\n'
          'date = "2000-01-01"\ndue = "2999-01-01"\n')
    r = check.analyze(d)
    assert "OVERRIDE_OVERDUE" in fails(r) and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_an_analysis_error_fails_instead_of_passing_quietly(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=1)
    write(d, "change.toml", "x = " + "[" * 5000 + "]" * 5000 + "\n")
    r = check.analyze(d)
    assert r.failing()


def test_each_mark_rule_alone(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=())
    write(d, "tasks.md", "# T\n## Acceptance\n- a\n- b\n\n## Build\n- [x] built\n")
    write(d, "audit-actual.md", "# Actual\n" + WORDS + "\n| a | MET (TBD) |\n| b | MET |\n")      # a placeholder alone
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))
    write(d, "audit-actual.md", "# Actual\n" + WORDS + "\nOverall the change is MET.\nEverything MET.\n")  # prose alone
    assert "AUDIT_INCOMPLETE" in fails(check.analyze(d))


def test_an_override_without_its_date_is_refused(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=1, approval=False, tier=None)
    write(d, "change.toml", 'tier = "full"\n[[overrides]]\nstage = 4\nby = "operator"\nreason = "outage"\ndue = "2999-01-01"\n')
    assert "OVERRIDE_INVALID" in fails(check.analyze(d))


# ---- v4 (review round 3)
def test_verdict_grammar(tmp_path):
    d = str(tmp_path / "c")
    for v, ok in (("Verdict: cannot proceed", False), ("Verdict: ready but B1 must be fixed first", False),
                  ("Verdict: conditional go, rework B2 before build", False), ("Verdict: ready after F1 is applied", False),
                  ("Verdict: ready, all blockers fixed", True), ("Verdict: ready (none pending)", True),
                  ("Verdict: GO", True), ("Verdict: approved", True),
                  ("VERDICT: APPROVE WITH FIXES. The diagnosis is right, but the cache must move", True),
                  ("Verdict: PASS WITH FIXES", True), ("Verdict: approve with two required notes", True),
                  ("Verdict: ready but the fixes must land first", False)):
        full_change(d, actual=False, verdict="\n" + v + "\n")
        assert check.analyze(d).present[4] is ok, v


def test_a_mini_stage_4_needs_a_passing_verdict(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK[:3] + [(4, "Audit plan", "reviewer: three blockers open, rework needed, cannot start")] + MINI_OK[4:])
    r = check.analyze(d)
    assert not r.present[4] and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_not_yet_met_is_a_gap(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, stamp=True, actual_marks=("AC1: not yet MET", "AC2 MET"))
    assert "OPEN_GAP" in fails(check.analyze(d, archived=True))


def test_ticks_in_a_tasks_md_beside_change_md_count(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK[:3] + [(4, "Audit plan", "")])
    write(d, "tasks.md", "- [x] built anyway\n")
    r = check.analyze(d)
    assert r.ticks == 1 and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_an_override_dated_in_the_future_is_refused(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=1, approval=False, tier=None)
    write(d, "change.toml", 'tier = "full"\n[[overrides]]\nstage = 4\nby = "operator"\nreason = "outage"\n'
          'date = "2099-01-01"\ndue = "2099-01-02"\n')
    r = check.analyze(d)
    assert "OVERRIDE_INVALID" in fails(r) and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_resumed_work_on_a_legacy_tasks_md_ends_its_grace(tmp_path):
    root = tmp_path / "openspec"
    c = root / "changes" / "old"
    full_change(str(c), audit_plan=False, actual=False, ticks=1, tier=None)
    rows = ["C\t%s\t1\t2026-01-01T00:00:00Z\tyes\t5" % c]
    for f in sorted(os.listdir(str(c))):
        h = hashlib.sha256(open(os.path.join(str(c), f), "rb").read().decode("utf-8", "replace").encode()).hexdigest()
        rows.append("F\t%s\t%s\t%s\t1" % (c, f, h))
    (tmp_path / "m.tsv").write_text("\n".join(rows) + "\n")
    man = check.load_manifest(str(tmp_path / "m.tsv"))
    assert check.run([str(root)], man)[0].legacy
    with open(str(c / "tasks.md"), "a") as fh:
        fh.write("- [ ] new work\n")
    rep = check.run([str(root)], man)[0]
    assert not rep.legacy and "LEGACY_REWRITTEN" in codes(rep) and "BUILT_BEFORE_PLAN_AUDIT" in fails(rep)


def test_a_mini_stage_4_may_lead_with_its_verdict_word(tmp_path):
    d = str(tmp_path / "c")
    mini(d, MINI_OK[:3] + [(4, "Audit plan", "PASS with two required notes (reviewer, independent).")] + MINI_OK[4:])
    assert check.analyze(d).present[4]
    mini(d, MINI_OK[:3] + [(4, "Audit plan", "Not ready: the signer list resets on remount.")] + MINI_OK[4:])
    assert not check.analyze(d).present[4]


def test_a_listed_non_legacy_change_keeps_its_approval_grace_while_work_continues(tmp_path):
    root = tmp_path / "openspec"
    c = root / "changes" / "begun-before-the-rule"
    full_change(str(c), ticks=1, approval=False, actual=False)
    rows = ["C\t%s\t1\t2026-12-16T21:00:00Z\tno\t5" % c]
    for f in sorted(os.listdir(str(c))):
        h = hashlib.sha256(open(os.path.join(str(c), f), "rb").read().decode("utf-8", "replace").encode()).hexdigest()
        rows.append("F\t%s\t%s\t%s\t1" % (c, f, h))
    (tmp_path / "m.tsv").write_text("\n".join(rows) + "\n")
    man = check.load_manifest(str(tmp_path / "m.tsv"))
    with open(str(c / "tasks.md"), "a") as fh:
        fh.write("- [x] more work\n")
    rep = check.run([str(root)], man)[0]
    assert rep.listed and "NO_STAGE4_APPROVAL" in codes(rep) and "NO_STAGE4_APPROVAL" not in fails(rep)
