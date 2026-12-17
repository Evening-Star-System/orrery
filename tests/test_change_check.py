"""change-check: one fixture per rule, both directions (a compliant change passes; each defect is named)."""

from __future__ import annotations

import json
import os

import pytest

from orrery.changes import check, cli

WORDS = " ".join(["word"] * 60)
IDEAL = "## Ideal\n" + " ".join(["the", "ideal", "outcome", "for", "everyone"] * 4) + "\n"


def write(d, name, text):
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name), "w") as fh:
        fh.write(text)


def full_change(d, *, ideal=True, research=True, plan=True, audit_plan=True, ticks=0, actual=True,
                approval=True, tier="full", stamp=False, actual_marks=("AC1 MET", "AC2 GAP")):
    write(d, "proposal.md", "# P\n\n" + (IDEAL if ideal else "## Why\nx\n"))
    if research:
        write(d, "research.md", "# R\n" + WORDS + "\nsource: https://example.org/spec\n")
    if plan:
        write(d, "design.md", "# D\n" + WORDS + "\n")
        write(d, "tasks.md", "# T\n## Acceptance\n- AC1 it works\n- AC2 it is fast\n\n## Build\n"
              + "".join("- [x] step %d\n" % i for i in range(ticks)) + "- [ ] later\n")
    if audit_plan:
        write(d, "audit-plan.md", "# Audit\n" + WORDS + "\nVerdict: ready, no blocker.\n"
              + ("reviewer_session: abc InvocationID: 123\n" if stamp else ""))
    if actual:
        write(d, "audit-actual.md", "# Actual\n" + WORDS + "\n" + "\n".join("- " + m for m in actual_marks) + "\n")
    toml = 'schema = 1\ntier = "%s"\n' % tier if tier else ""
    if tier and approval:
        toml += '[[approvals]]\nstage = 4\nby = "Justin"\ndate = "2026-12-17"\n'
    if toml:
        write(d, "change.toml", toml)


def codes(rep):
    return {f.code for f in rep.findings}


def fails(rep):
    return {f.code for f in rep.findings if f.severity == "FAIL"}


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


def test_full_tier_needs_the_operator_stage4_approval_before_ticks(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, approval=False, actual=False)
    assert "NO_STAGE4_APPROVAL" in fails(check.analyze(d))
    d2 = str(tmp_path / "m")
    full_change(d2, ticks=1, approval=False, actual=False, tier="mini")
    assert "NO_STAGE4_APPROVAL" not in fails(check.analyze(d2))


def test_missing_toml_reads_as_full_and_is_reported(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, tier=None, ticks=1, actual=False)
    r = check.analyze(d)
    assert r.tier == "full" and not r.tier_declared and "NO_TIER" in codes(r) and "NO_STAGE4_APPROVAL" in fails(r)


def test_hollow_ideal_is_named_and_does_not_count(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "proposal.md", "# P\n## Ideal\nbe good\n## Why\n" + WORDS)
    r = check.analyze(d)
    assert "HOLLOW" in fails(r) and r.stage == 0 and "STAGE_SKIPPED" in fails(r)


def test_research_without_a_source_is_hollow(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "research.md", "# R\n" + WORDS + "\n")
    r = check.analyze(d)
    assert not r.present[2] and "HOLLOW" in fails(r)


def test_a_path_reference_counts_as_a_source(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "research.md", "# R\n" + WORDS + "\nsee orrery/changes/check.py:42\n")
    assert check.analyze(d).present[2]


def test_plan_needs_an_acceptance_section(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "tasks.md", "# T\n- [ ] a\n")
    r = check.analyze(d)
    assert not r.present[3] and "HOLLOW" in fails(r)


def test_stage_skipped_when_a_later_record_exists(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, research=False, actual=False)
    r = check.analyze(d)
    assert "STAGE_SKIPPED" in fails(r) and r.stage == 1


def test_audit_actual_must_mark_every_criterion(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual_marks=("AC1 MET",))
    r = check.analyze(d)
    assert "AUDIT_INCOMPLETE" in fails(r) and r.stage == 5


def test_audit_plan_needs_a_verdict(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    write(d, "audit-plan.md", "# Audit\n" + WORDS + "\n")
    r = check.analyze(d)
    assert not r.present[4] and "HOLLOW" in fails(r)


def test_unstamped_plan_audit_is_reported_not_independent(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    assert "NOT_INDEPENDENT" in codes(check.analyze(d))


def test_archived_without_actual_audit_fails(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, actual=False)
    assert "ARCHIVED_UNAUDITED" in fails(check.analyze(d, archived=True))


def test_mini_change_md_compliant(tmp_path):
    d = str(tmp_path / "c")
    body = "\n".join("## %d %s\n%s" % (k, n, "five words of real content here") for k, n in
                     [(1, "Ideal"), (2, "Research"), (3, "Plan"), (4, "Audit plan"), (5, "Build"), (6, "Implement"),
                      (7, "Audit actual")])
    write(d, "change.md", body)
    write(d, "change.toml", 'tier = "mini"\n')
    r = check.analyze(d)
    assert r.stage == 7 and not fails(r)


def test_trivial_one_liners_compliant_and_an_empty_line_is_hollow(tmp_path):
    d = str(tmp_path / "c")
    lines = ["1 Ideal: typo gone", "2 Research: grep shows one place", "3 Plan: fix it", "4 Audit: check passes",
             "5 Build: edited", "6 Implement: committed", "7 Audit actual: gates green"]
    write(d, "change.md", "\n".join(lines))
    write(d, "change.toml", 'tier = "trivial"\n')
    assert check.analyze(d).stage == 7
    write(d, "change.md", "\n".join(lines[:3] + ["4 Audit:"] + lines[4:]))
    r = check.analyze(d)
    assert "HOLLOW" in fails(r) and "BUILT_BEFORE_PLAN_AUDIT" in fails(r)


def test_legacy_is_reported_not_failed_until_it_gains_ticks(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=2, tier=None)
    r = check.analyze(d, {"legacy": True, "x_count": 2})
    assert r.legacy and not fails(r) and any(f.severity == "LEGACY" for f in r.findings)
    full_change(d, audit_plan=False, actual=False, ticks=3, tier=None)
    r = check.analyze(d, {"legacy": True, "x_count": 2})
    assert "LEGACY_NEW_TICKS" in fails(r)


def test_manifest_discover_and_run(tmp_path):
    root = tmp_path / "proj" / "openspec"
    a, b = str(root / "changes" / "a"), str(root / "changes" / "archive" / "b")
    full_change(a, ticks=1, stamp=True)
    full_change(b, ticks=1, actual=False)
    man = tmp_path / "m.tsv"
    man.write_text("# hdr\nC\t%s\t1\t2026-01-01T00:00:00Z\tyes\t5\nF\t%s\tx\tabc\t1\n" % (b, b))
    m = check.load_manifest(str(man))
    assert m[b]["legacy"] and m[b]["x_count"] == 1
    reps = {r.path: r for r in check.run([str(root)], m)}
    assert reps[b].archived and reps[b].legacy and not reps[b].failing()
    assert reps[a].stage == 7 and not reps[a].failing()


def test_cli_report_mode_exits_0_and_gate_mode_exits_1(tmp_path, capsys):
    root = tmp_path / "openspec"
    full_change(str(root / "changes" / "bad"), audit_plan=False, actual=False, ticks=1)
    assert cli.main([str(root)]) == 0
    assert "BUILT_BEFORE_PLAN_AUDIT" in capsys.readouterr().out
    assert cli.main([str(root), "--gate"]) == 1
    assert cli.main([str(root), "--manifest", str(tmp_path / "missing.tsv")]) == 2


def test_cli_json_is_parseable(tmp_path, capsys):
    root = tmp_path / "openspec"
    full_change(str(root / "changes" / "ok"), ticks=1, stamp=True)
    assert cli.main([str(root), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["changes"] == 1 and data["changes"][0]["stage"] == 7


def test_invalid_toml_is_a_warning_not_a_crash(tmp_path):
    d = str(tmp_path / "c")
    full_change(d)
    write(d, "change.toml", "tier = [broken")
    r = check.analyze(d)
    assert "TOML_INVALID" in codes(r) and r.tier == "full"


def test_acceptance_criteria_may_live_in_the_proposal_as_a_numbered_list(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    write(d, "tasks.md", "# T\n- [ ] a\n")
    write(d, "proposal.md", "# P\n" + IDEAL + "## Acceptance criteria (expected behaviour)\n1. it works\n2. it is fast\n")
    assert check.analyze(d).present[3]


def test_a_level3_success_criteria_heading_counts(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    write(d, "tasks.md", "# T\n## Work\n### Success criteria\n- people see it\n- [ ] a\n")
    assert check.analyze(d).present[3]


def test_split_plan_audits_count(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, audit_plan=False, actual=False, ticks=1)
    write(d, "audit-plan-correctness.md", "# A\n" + WORDS + "\n")
    write(d, "audit-plan-lenses.md", "# B\n" + WORDS + "\nVerdict: ready\n")
    r = check.analyze(d)
    assert r.present[4] and "BUILT_BEFORE_PLAN_AUDIT" not in fails(r)


def test_no_design_md_with_a_full_proposal_is_a_warning_not_a_fail(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, actual=False)
    os.remove(os.path.join(d, "design.md"))
    write(d, "proposal.md", "# P\n" + IDEAL + "## What changes\n" + " ".join(["design"] * 160) + "\n")
    r = check.analyze(d)
    assert r.present[3] and "NO_DESIGN" in codes(r) and "HOLLOW" not in fails(r)
    write(d, "proposal.md", "# P\n" + IDEAL)
    assert not check.analyze(d).present[3]


def test_approval_rule_applies_from_its_own_date(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, approval=False, actual=False)
    import time
    rule = time.time() + 3600
    r = check.analyze(d, approval_rule_from=rule)
    assert "NO_STAGE4_APPROVAL" in codes(r) and "NO_STAGE4_APPROVAL" not in fails(r)
    assert "NO_STAGE4_APPROVAL" in fails(check.analyze(d, approval_rule_from=time.time() - 3600))
    assert "NO_STAGE4_APPROVAL" in fails(check.analyze(d))        # no rule date given: the rule always applies


def test_cli_approval_rule_from_and_discover(tmp_path, capsys):
    root = tmp_path / "p" / "q" / "openspec"
    full_change(str(root / "changes" / "c"), ticks=1, approval=False, actual=False)
    assert cli.main(["--discover", str(tmp_path), "--approval-rule-from", "2999-01-01T00:00:00Z", "--gate"]) == 0
    assert cli.main(["--discover", str(tmp_path), "--approval-rule-from", "2000-01-01T00:00:00Z", "--gate"]) == 1
    assert cli.main(["--approval-rule-from", "yesterday", str(root)]) == 2
    assert cli.main([]) == 2


def test_first_seen_comes_from_the_freeze_when_files_were_edited_later(tmp_path):
    d = str(tmp_path / "c")
    full_change(d, ticks=1, approval=False, actual=False)        # files are new (edited tonight)
    rule = 1797475511.0   # 2026-12-17T02:45:11Z
    r = check.analyze(d, {"legacy": False, "x_count": 0, "earliest": "2026-12-16T10:00:00Z"}, approval_rule_from=rule)
    assert "NO_STAGE4_APPROVAL" in codes(r) and "NO_STAGE4_APPROVAL" not in fails(r)
    r = check.analyze(d, {"legacy": False, "x_count": 0, "earliest": "2026-12-17T10:00:00Z"}, approval_rule_from=rule)
    assert "NO_STAGE4_APPROVAL" in fails(r)
