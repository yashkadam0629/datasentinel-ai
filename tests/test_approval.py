from pathlib import Path

from agents.human_approval_agent import ApprovalError, ApprovalNotAllowed, HumanApprovalAgent
from agents.shared_state import ApprovalDecision
from agents.validation_agent import ValidationAgent
from services.fix_service import FixApplier, FixApplyError
from tests.helpers import base_state, demo_env, merge
from tests.test_validation import _with_fix


def _validated(art, tmp):
    st = _with_fix(art, tmp)
    merge(st, ValidationAgent().run(st))
    return st


def _decision(st, kind="approve", user="u1", reason=None, version=None):
    return ApprovalDecision(decision=kind, user_id=user, reason=reason, fix_version=version or st["fix"]["version"])


def _raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False


def test_review_package_contains_everything_and_allows_approve():
    with demo_env() as (tmp, art):
        st = _validated(art, tmp)
        out = HumanApprovalAgent().run(st)
        req = out["approval_request"]
        assert out["status"] == "awaiting_approval" and "approve" in req["allowed_actions"]
        assert req["original_code"] and req["proposed_code"] and req["diff"] and req["validation"] and req["what_if"]


def test_approval_blocked_when_validation_failed():
    with demo_env() as (tmp, art):
        st = _with_fix(art, tmp, "SELECT nope FROM sales")
        merge(st, ValidationAgent().run(st))
        out = HumanApprovalAgent().run(st)
        assert out["status"] == "escalated" and "approve" not in out["approval_request"]["allowed_actions"]
        assert _raises(ApprovalError, lambda: HumanApprovalAgent().apply_decision(st, _decision(st), "engineer"))


def test_role_and_stale_version_enforced():
    with demo_env() as (tmp, art):
        st = _validated(art, tmp)
        agent = HumanApprovalAgent()
        assert _raises(ApprovalNotAllowed, lambda: agent.apply_decision(st, _decision(st), "viewer"))
        assert _raises(ApprovalError, lambda: agent.apply_decision(st, _decision(st, version=99), "engineer"))


def test_reject_and_regenerate_limit():
    with demo_env() as (tmp, art):
        st = _validated(art, tmp)
        rej = HumanApprovalAgent().apply_decision(st, _decision(st, "reject", reason="too risky"), "admin")
        assert rej["fix"]["stage"] == "rejected" and rej["approval"]["reason"] == "too risky"
        st["retry_count"] = 2
        assert HumanApprovalAgent().apply_decision(st, _decision(st, "regenerate"), "engineer")["status"] == "escalated"


def test_manual_edit_resets_validation_and_rejects_unsafe_code():
    with demo_env() as (tmp, art):
        st = _validated(art, tmp)
        agent = HumanApprovalAgent()
        assert _raises(ApprovalError, lambda: agent.apply_decision(st, _decision(st, "manual_edit"), "engineer", "DROP TABLE x"))
        out = agent.apply_decision(st, _decision(st, "manual_edit"), "engineer", "SELECT s.transaction_id FROM sales s")
        assert out["fix"]["version"] == 2 and out["fix"]["edited_by_human"] and out["validation"] is None
        assert out["fix"]["stage"] == "generated"


def test_apply_requires_approval_then_backs_up_and_rolls_back():
    with demo_env() as (tmp, art):
        st = _validated(art, tmp)
        applier = FixApplier(approved_roots=[tmp], backup_dir=tmp / "backups")
        assert _raises(FixApplyError, lambda: applier.apply(st["fix"], None))
        assert _raises(FixApplyError, lambda: applier.apply(st["fix"], {"decision": "approve", "fix_version": 1}))  # not approved stage
        merge(st, HumanApprovalAgent().apply_decision(st, _decision(st), "engineer"))
        original = Path(art["sql_file"]).read_text()
        info = applier.apply(st["fix"], st["approval"])
        assert "LEFT JOIN" in Path(art["sql_file"]).read_text() and Path(info["backup_path"]).read_text() == original
        applier.rollback(info["backup_path"], info["target_file"])
        assert Path(art["sql_file"]).read_text() == original


def test_apply_refuses_stale_file_and_unapproved_dirs():
    with demo_env() as (tmp, art):
        st = _validated(art, tmp)
        merge(st, HumanApprovalAgent().apply_decision(st, _decision(st), "engineer"))
        Path(art["sql_file"]).write_text("SELECT 1")
        assert _raises(FixApplyError, lambda: FixApplier(approved_roots=[tmp]).apply(st["fix"], st["approval"]))
        Path(art["sql_file"]).write_text(st["fix"]["original_code"])
        assert _raises(FixApplyError, lambda: FixApplier(approved_roots=[tmp / "other"]).apply(st["fix"], st["approval"]))
