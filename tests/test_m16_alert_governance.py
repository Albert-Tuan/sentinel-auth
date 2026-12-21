"""M16 - Alert investigation governance and independent Manager review.

Acceptance matrix INV-01..INV-24 (the identifiers of the milestone; they are
NOT the test function names).  These are the SQLite-backed APPLICATION tests:
the real FastAPI routes are driven through ``TestClient`` with the real
authentication override, and the real PostgreSQL concurrency matrix lives in
``tests/test_m16_concurrency_acceptance.py`` (INV-15/16/18/19/20 there).

    INV-01  New alerts begin in open without a fabricated investigation/review
    INV-02  SOC can acknowledge and assign an eligible alert
    INV-03  Only the assigned eligible SOC can start, edit and submit
    INV-04  Mandatory investigation evidence and conclusion validation
    INV-05  Submitted investigation evidence is immutable
    INV-06  SOC cannot directly resolve or close an unreviewed alert
    INV-07  Only Manager can approve or request reinvestigation
    INV-08  Manager cannot modify the SOC investigation or perform SOC actions
    INV-09  Self-review is refused using durable account identity
    INV-10  Approval of confirmed attack closes the investigation as resolved
    INV-11  Approval of false positive closes it as false_positive
    INV-12  Insufficient evidence is neither attack nor false positive
    INV-13  Request reinvestigation preserves evidence, requires a new round
    INV-14  Stale/mismatched/nonexistent/cross-alert references error contracts
    INV-17  Protective actions remain independent of Manager review
    INV-18  Enforcement evidence distinguishes applied/refused/unknown
    INV-19  Same-operation retries are idempotent; new operations possible
    INV-20  D11 refusal propagates without false enforcement
    INV-21  Timeline/closure attribution is authentic and not client-forgeable
    INV-22  Legacy migration preserves history without fabricated approval
    INV-23  Frontend/analytics reflect lifecycle, permissions and conclusions
    INV-24  M14/M15 and unrelated regression contracts remain protected
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from app.models import (
    Alert,
    AlertInvestigation,
    AlertReview,
    AlertTimeline,
    LoginAttempt,
    RiskAssessment,
    Role,
    SocAnalyst,
    User,
    UserRole,
)


# =============================================================================
# Helpers
# =============================================================================

def _apply_auth(user, db):
    from app.authz import AuthContext, get_current_auth_context
    from app.main import app

    async def _mock_auth_context(request=None):
        roles = frozenset(
            row[0]
            for row in db.query(UserRole.role_id).filter(UserRole.user_id == user.id).all()
        )
        return AuthContext(request=request, session=None, user=user, roles=roles)

    app.dependency_overrides[get_current_auth_context] = _mock_auth_context


def _remove_auth():
    from app.authz import get_current_auth_context
    from app.main import app

    app.dependency_overrides.pop(get_current_auth_context, None)


def _call(client, method, url, user, db, json_data=None):
    _apply_auth(user, db)
    try:
        return client.request(method, url, json=json_data)
    finally:
        _remove_auth()


def _role(db, role_id):
    if db.query(Role).filter(Role.id == role_id).first() is None:
        db.add(Role(id=role_id, name=role_id.title(), name_vi=role_id))
        db.commit()


def _make_user(db, username, roles):
    for role_id in roles:
        _role(db, role_id)
    user = User(username=username, password_hash="h", email=f"{username}@x.io", status="active")
    db.add(user)
    db.flush()
    for role_id in roles:
        db.add(UserRole(user_id=user.id, role_id=role_id))
    db.commit()
    db.refresh(user)
    return user


def _make_soc_profile(db, user, active=True):
    profile = SocAnalyst(user_id=user.id, display_name=user.username, is_active=active)
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return profile


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture()
def analyst(db):
    u = _make_user(db, "m16_analyst", ("USER", "SOC_ANALYST"))
    _make_soc_profile(db, u)
    return u


@pytest.fixture()
def analyst2(db):
    u = _make_user(db, "m16_analyst2", ("USER", "SOC_ANALYST"))
    _make_soc_profile(db, u)
    return u


@pytest.fixture()
def manager(db):
    return _make_user(db, "m16_manager", ("USER", "SECURITY_MANAGER"))


@pytest.fixture()
def subject(db):
    return _make_user(db, "m16_subject", ("USER",))


@pytest.fixture()
def alert(db, subject):
    attempt = LoginAttempt(
        event_id=uuid.uuid4(),
        user_id=subject.id,
        username_attempted="m16_subject",
        outcome="success",
        timestamp=datetime.now(timezone.utc),
    )
    db.add(attempt)
    db.flush()
    a = Alert(login_attempt_id=attempt.id, status="open", risk_level="critical")
    db.add(a)
    db.commit()
    db.refresh(a)
    return a


def _assigned(db, alert, analyst):
    """Put the alert in the acknowledged+assigned state the lifecycle needs."""
    profile = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst.id).first()
    alert.status = "acknowledged"
    alert.assigned_to_id = profile.id
    db.commit()
    return profile


def _submit(client, db, alert, analyst, **overrides):
    payload = {
        "summary": "Suspicious login",
        "reasoning": "Critical risk score from an unknown IP",
        "proposed_conclusion": "confirmed_attack",
        "no_action_rationale": "No live session existed",
    }
    payload.update(overrides)
    return _call(
        client, "POST", f"/api/v1/alerts/{alert.id}/submit-review", analyst, db, payload
    )


def _prepare_pending(client, db, alert, analyst):
    """acknowledged+assigned -> pending_review; returns the investigation id."""
    _assigned(db, alert, analyst)
    assert _call(
        client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db
    ).status_code == 200
    resp = _submit(client, db, alert, analyst)
    assert resp.status_code == 200, resp.json()
    return resp.json()["id"]


# =============================================================================
# INV-01 - initial state
# =============================================================================

class TestInv01InitialState:
    def test_a_new_alert_is_open_without_investigation_or_review(self, db, alert):
        db.expire_all()
        fresh = db.query(Alert).filter(Alert.id == uuid.UUID(str(alert.id))).first()
        assert fresh.status == "open"
        assert fresh.investigation_round == 0
        assert fresh.current_investigation_id is None
        assert fresh.closed_by_manager_id is None
        assert fresh.closed_at is None
        assert db.query(AlertInvestigation).filter_by(alert_id=alert.id).count() == 0
        assert db.query(AlertReview).filter_by(alert_id=alert.id).count() == 0


# =============================================================================
# INV-02 - acknowledge + assign
# =============================================================================

class TestInv02AcknowledgeAssign:
    def test_soc_acknowledges_an_open_alert(self, client, db, alert, analyst):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/acknowledge", analyst, db, {"notes": "n"}
        )
        assert resp.status_code == 200, resp.json()
        assert resp.json()["status"] == "acknowledged"

    def test_acknowledging_a_non_open_alert_is_409(self, client, db, alert, analyst):
        _assigned(db, alert, analyst)
        resp = _call(client, "POST", f"/api/v1/alerts/{alert.id}/acknowledge", analyst, db, {})
        assert resp.status_code == 409

    def test_soc_assigns_an_eligible_active_analyst(self, client, db, alert, analyst, analyst2):
        target = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst2.id).first()
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst, db,
            {"assigned_to_id": str(target.id)},
        )
        assert resp.status_code == 200, resp.json()
        assert resp.json()["assigned_to_id"] == str(target.id)

    def test_assigning_an_inactive_analyst_is_422(self, client, db, alert, analyst):
        inactive = _make_user(db, "m16_inactive", ("USER", "SOC_ANALYST"))
        profile = _make_soc_profile(db, inactive, active=False)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst, db,
            {"assigned_to_id": str(profile.id)},
        )
        assert resp.status_code == 422

    def test_assignment_is_recorded_in_the_timeline(self, client, db, alert, analyst, analyst2):
        target = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst2.id).first()
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst, db,
              {"assigned_to_id": str(target.id)})
        db.expire_all()
        events = db.query(AlertTimeline).filter(AlertTimeline.alert_id == alert.id).all()
        assert any(e.event_type == "assigned" and e.new_value == str(target.id) for e in events)


# =============================================================================
# INV-03 - ownership
# =============================================================================

class TestInv03Ownership:
    def test_start_requires_an_assignment(self, client, db, alert, analyst):
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/acknowledge", analyst, db, {})
        resp = _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        assert resp.status_code == 409

    def test_only_the_assignee_can_start(self, client, db, alert, analyst, analyst2):
        _assigned(db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst2, db
        )
        assert resp.status_code == 403

    def test_only_the_assignee_can_submit(self, client, db, alert, analyst, analyst2):
        _assigned(db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        resp = _submit(client, db, alert, analyst2)
        assert resp.status_code == 403

    def test_the_assignee_can_start_and_submit(self, client, db, alert, analyst):
        inv = _prepare_pending(client, db, alert, analyst)
        assert inv is not None

    def test_an_inactive_soc_profile_cannot_act(self, client, db, alert, analyst):
        profile = _assigned(db, alert, analyst)
        profile.is_active = False
        db.commit()
        resp = _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        assert resp.status_code == 403


# =============================================================================
# INV-04 - validation
# =============================================================================

class TestInv04Validation:
    @pytest.fixture()
    def in_progress(self, client, db, alert, analyst):
        _assigned(db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        return alert

    def test_an_empty_summary_is_422(self, client, db, in_progress, analyst):
        assert _submit(client, db, in_progress, analyst, summary="   ").status_code == 422

    def test_an_empty_reasoning_is_422(self, client, db, in_progress, analyst):
        assert _submit(client, db, in_progress, analyst, reasoning="").status_code == 422

    def test_an_unknown_conclusion_is_422(self, client, db, in_progress, analyst):
        assert _submit(
            client, db, in_progress, analyst, proposed_conclusion="true_attack"
        ).status_code == 422

    def test_no_action_without_rationale_is_422(self, client, db, in_progress, analyst):
        assert _submit(
            client, db, in_progress, analyst, no_action_rationale=None
        ).status_code == 422

    def test_a_missing_field_is_422(self, client, db, in_progress, analyst):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{in_progress.id}/submit-review",
            analyst, db, {"summary": "only a string"},
        )
        assert resp.status_code == 422

    def test_the_client_cannot_set_server_owned_fields(self, client, db, in_progress, analyst):
        """round_number / submitted_by / status are REJECTED, never trusted."""
        resp = _submit(
            client, db, in_progress, analyst,
            round_number=99, submitted_by_user_id=str(uuid.uuid4()), status="resolved",
        )
        assert resp.status_code == 422, resp.json()
        detail = str(resp.json())
        assert "round_number" in detail
        # Nothing was written: no investigation, no transition.
        db.expire_all()
        from app.models import AlertInvestigation
        assert db.query(AlertInvestigation).filter(
            AlertInvestigation.alert_id == in_progress.id
        ).count() == 0
        assert db.query(Alert).get(in_progress.id).status == "in_progress"


# =============================================================================
# INV-05 - immutability
# =============================================================================

class TestInv05Immutability:
    def test_the_snapshot_records_the_round_it_belongs_to(self, client, db, alert, analyst):
        """Round 1 is recorded as round 1, not as the pre-submission round 0."""
        inv_id = _prepare_pending(client, db, alert, analyst)
        db.expire_all()
        row = db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(inv_id))).first()
        assert row.round_number == 1
        assert row.evidence_snapshot["investigation_round"] == row.round_number

    def test_the_submitted_snapshot_is_frozen(self, client, db, alert, analyst):
        inv_id = _prepare_pending(client, db, alert, analyst)
        db.expire_all()
        row = db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(inv_id))).first()
        snapshot = dict(row.evidence_snapshot)
        # The snapshot pins the identity, the login event, the policy and the
        # risk-assessment values the analyst saw (F-M16-03).
        assert snapshot["alert_id"] == str(alert.id)
        assert snapshot["login_attempt_id"] == str(alert.login_attempt_id)
        assert snapshot["subject_username"] == "m16_subject"
        assert snapshot["login_attempt"]["outcome"] == "success"
        assert "policy_id" in snapshot
        assert "risk_assessment" in snapshot  # present even when the attempt has none
        # Mutating the underlying Detection evidence must not rewrite it.
        attempt = db.query(LoginAttempt).filter(LoginAttempt.id == alert.login_attempt_id).first()
        attempt.outcome = "failure"
        db.add(RiskAssessment(
            login_attempt_id=attempt.id, rule_score=0.9, combined_score=0.9,
            risk_level="critical", decision="block",
        ))
        db.commit()
        db.expire_all()
        row = db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(inv_id))).first()
        assert row.evidence_snapshot == snapshot
        assert row.evidence_snapshot["login_attempt"]["outcome"] == "success"
        assert row.evidence_snapshot["risk_assessment"] is None

    def test_the_snapshot_captures_the_risk_assessment_values(self, client, db, alert, analyst):
        assessment = RiskAssessment(
            login_attempt_id=alert.login_attempt_id, rule_score=0.42, ml_score=0.31,
            combined_score=0.73, ml_status="success", risk_level="critical",
            decision="block", rule_hits=[{"rule_name": "new_device", "triggered": True}],
        )
        db.add(assessment)
        db.commit()
        inv_id = _prepare_pending(client, db, alert, analyst)
        db.expire_all()
        row = db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(inv_id))).first()
        captured = row.evidence_snapshot["risk_assessment"]
        assert captured["combined_score"] == pytest.approx(0.73)
        assert captured["decision"] == "block"
        assert captured["rule_hits"] == [{"rule_name": "new_device", "triggered": True}]

    def test_later_enforcement_does_not_rewrite_the_submission(self, client, db, alert, analyst):
        inv_id = _prepare_pending(client, db, alert, analyst)
        db.expire_all()
        before = db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(inv_id))).first()
        actions_before = list(before.actions_taken)
        db.add(AlertTimeline(
            alert_id=alert.id, event_type="action_unknown", actor_type="user",
            new_value="REVOKE_SESSIONS", operation_id="op-later",
        ))
        db.commit()
        db.expire_all()
        after = db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(inv_id))).first()
        assert list(after.actions_taken) == actions_before

    def test_a_pending_review_is_frozen_for_assignment(self, client, db, alert, analyst, analyst2):
        _prepare_pending(client, db, alert, analyst)
        target = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst2.id).first()
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst, db,
            {"assigned_to_id": str(target.id)},
        )
        assert resp.status_code == 409


class TestInv05SnapshotCompleteness:
    """F-M16-03: the submitted snapshot is the EXACT evidence the Manager
    reviews - every mandated element, captured before it can change."""

    def _submitted(self, client, db, alert, analyst):
        inv_id = _prepare_pending(client, db, alert, analyst)
        db.expire_all()
        return db.query(AlertInvestigation).filter(
            AlertInvestigation.id == uuid.UUID(str(inv_id))
        ).first()

    def test_the_snapshot_pins_the_alert_and_subject_identity(
        self, client, db, alert, analyst
    ):
        row = self._submitted(client, db, alert, analyst)
        snapshot = row.evidence_snapshot
        assert snapshot["alert_id"] == str(alert.id)
        assert snapshot["login_attempt_id"] == str(alert.login_attempt_id)
        assert snapshot["subject_username"] == "m16_subject"
        assert snapshot["login_attempt"]["user_id"] == str(row.subject_user_id)
        assert row.subject_user_id is not None
        assert row.subject_username == "m16_subject"

    def test_the_snapshot_captures_the_login_event(self, client, db, alert, analyst):
        row = self._submitted(client, db, alert, analyst)
        login = row.evidence_snapshot["login_attempt"]
        attempt = db.query(LoginAttempt).filter(
            LoginAttempt.id == alert.login_attempt_id
        ).first()
        assert login["event_id"] == str(attempt.event_id)
        assert login["outcome"] == attempt.outcome
        assert login["timestamp"] == attempt.timestamp.isoformat()

    def test_the_snapshot_captures_the_policy_reference(self, client, db, alert, analyst):
        row = self._submitted(client, db, alert, analyst)
        snapshot = row.evidence_snapshot
        # Both the alert's policy and (when an assessment exists) the
        # assessment's policy are pinned.
        assert "policy_id" in snapshot
        assert snapshot["policy_id"] == (str(alert.policy_id) if alert.policy_id else None)

    def test_the_snapshot_captures_the_analyst_reasoning_and_conclusion(
        self, client, db, alert, analyst
    ):
        row = self._submitted(client, db, alert, analyst)
        assert row.summary == "Suspicious login"
        assert row.reasoning == "Critical risk score from an unknown IP"
        assert row.proposed_conclusion == "confirmed_attack"

    def test_the_no_action_rationale_is_part_of_the_record(
        self, client, db, alert, analyst
    ):
        row = self._submitted(client, db, alert, analyst)
        assert row.no_action_rationale == "No live session existed"
        assert row.actions_taken == []

    def test_a_submission_without_actions_needs_a_rationale(self, client, db, alert, analyst):
        _assigned(db, alert, analyst)
        assert _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db
        ).status_code == 200
        resp = _submit(client, db, alert, analyst, no_action_rationale=None)
        assert resp.status_code == 422
        db.expire_all()
        assert db.query(AlertInvestigation).filter(
            AlertInvestigation.alert_id == alert.id
        ).count() == 0

    def test_the_snapshot_records_the_protective_action_operation_and_outcome(
        self, client, db, alert, analyst, core_receiver
    ):
        _assigned(db, alert, analyst)
        assert _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db
        ).status_code == 200
        action = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions", analyst, db,
            {"action": "REVOKE_SESSIONS", "reason": "containment"},
        )
        assert action.status_code == 200, action.json()
        operation_id = action.json()["operation_id"]
        resp = _submit(client, db, alert, analyst)
        assert resp.status_code == 200, resp.json()

        db.expire_all()
        row = db.query(AlertInvestigation).filter(
            AlertInvestigation.id == uuid.UUID(resp.json()["id"])
        ).first()
        recorded = [a for a in row.actions_taken if a["operation_id"] == operation_id]
        # The operation id AND the ACTUAL recorded outcome are captured.
        assert recorded, row.actions_taken
        assert {a["outcome"] for a in recorded} >= {"applied"}
        assert recorded[-1]["action"] == "REVOKE_SESSIONS"

    def test_the_read_endpoint_returns_the_exact_snapshot(self, client, db, alert, analyst):
        row = self._submitted(client, db, alert, analyst)
        resp = _call(
            client, "GET", f"/api/v1/alerts/{alert.id}/investigations", analyst, db
        )
        assert resp.status_code == 200
        item = resp.json()[0]
        assert item["evidence_snapshot"] == row.evidence_snapshot
        assert item["actions_taken"] == row.actions_taken
        assert item["proposed_conclusion"] == row.proposed_conclusion
        assert item["no_action_rationale"] == row.no_action_rationale



# =============================================================================
# INV-06 - no direct closure
# =============================================================================

class TestInv06NoDirectClosure:
    @pytest.mark.parametrize("role_user", ["analyst", "manager"])
    def test_resolve_is_disabled(self, client, db, alert, request, role_user):
        actor = request.getfixturevalue(role_user)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/resolve",
            actor, db, {"resolution": "true_attack"},
        )
        assert resp.status_code == 410
        db.expire_all()
        assert db.query(Alert).filter(Alert.id == uuid.UUID(str(alert.id))).first().status == "open"

    def test_a_terminal_alert_cannot_be_reopened_by_a_generic_status_call(
        self, client, db, alert, analyst
    ):
        _assigned(db, alert, analyst)
        alert.status = "resolved"
        db.commit()
        # There is no generic status endpoint: the only mutations are typed.
        resp = _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        assert resp.status_code == 409


# =============================================================================
# INV-07 - Manager-only review
# =============================================================================

class TestInv07ManagerOnlyReview:
    def test_soc_cannot_approve(self, client, db, alert, analyst):
        inv = _prepare_pending(client, db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", analyst, db,
            {"investigation_id": inv},
        )
        assert resp.status_code == 403

    def test_soc_cannot_request_reinvestigation(self, client, db, alert, analyst):
        inv = _prepare_pending(client, db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/request-reinvestigation",
            analyst, db, {"investigation_id": inv, "reason": "x"},
        )
        assert resp.status_code == 403

    def test_manager_approves(self, client, db, alert, analyst, manager):
        inv = _prepare_pending(client, db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": inv},
        )
        assert resp.status_code == 200, resp.json()
        assert resp.json()["decision"] == "approved"

    def test_manager_requests_reinvestigation(self, client, db, alert, analyst, manager):
        inv = _prepare_pending(client, db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/request-reinvestigation",
            manager, db, {"investigation_id": inv, "reason": "Missing log evidence"},
        )
        assert resp.status_code == 200, resp.json()
        assert resp.json()["decision"] == "request_reinvestigation"


# =============================================================================
# INV-08 - Manager cannot do SOC work
# =============================================================================

class TestInv08ManagerHasNoSocControls:
    @pytest.mark.parametrize("path", ["acknowledge", "start-investigation"])
    def test_manager_is_refused_soc_mutations(self, client, db, alert, manager, path):
        resp = _call(client, "POST", f"/api/v1/alerts/{alert.id}/{path}", manager, db, {})
        assert resp.status_code == 403

    def test_manager_cannot_submit(self, client, db, alert, analyst, manager):
        _assigned(db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        resp = _submit(client, db, alert, manager)
        assert resp.status_code == 403

    def test_manager_cannot_assign(self, client, db, alert, analyst, manager):
        target = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst.id).first()
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", manager, db,
            {"assigned_to_id": str(target.id)},
        )
        assert resp.status_code == 403

    def test_manager_cannot_run_a_protective_action(self, client, db, alert, manager):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions", manager, db,
            {"action": "REVOKE_SESSIONS", "reason": "x"},
        )
        assert resp.status_code == 403

    def test_manager_can_read_investigations_and_reviews(self, client, db, alert, analyst, manager):
        _prepare_pending(client, db, alert, analyst)
        assert _call(
            client, "GET", f"/api/v1/alerts/{alert.id}/investigations", manager, db
        ).status_code == 200
        assert _call(
            client, "GET", f"/api/v1/alerts/{alert.id}/reviews", manager, db
        ).status_code == 200


# =============================================================================
# INV-09 - no self review
# =============================================================================

class TestInv09NoSelfReview:
    def test_a_manager_who_was_the_submitter_cannot_review(self, client, db, alert):
        """Durable account identity, even after a role change."""
        actor = _make_user(db, "m16_dual", ("USER", "SOC_ANALYST"))
        _make_soc_profile(db, actor)
        inv = _prepare_pending(client, db, alert, actor)
        # The same account now also carries SECURITY_MANAGER.
        _role(db, "SECURITY_MANAGER")
        db.add(UserRole(user_id=actor.id, role_id="SECURITY_MANAGER"))
        db.commit()
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", actor, db,
            {"investigation_id": inv},
        )
        assert resp.status_code == 403

    def test_a_manager_equal_to_the_assignee_cannot_review(self, client, db, alert, analyst, manager):
        inv = _prepare_pending(client, db, alert, analyst)
        # Force the assigned_soc_id to the manager account (simulated data drift).
        row = db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(inv))).first()
        row.assigned_soc_id = manager.id
        db.commit()
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": inv},
        )
        assert resp.status_code == 403


# =============================================================================
# INV-10 / INV-11 / INV-12 - conclusions
# =============================================================================

class TestInv10ConfirmedAttack:
    def test_approval_closes_the_correct_investigation_as_resolved(
        self, client, db, alert, analyst, manager
    ):
        inv = _prepare_pending(client, db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
              {"investigation_id": inv})
        db.expire_all()
        fresh = db.query(Alert).filter(Alert.id == uuid.UUID(str(alert.id))).first()
        assert fresh.status == "resolved"
        assert fresh.resolution == "confirmed_attack"
        assert str(fresh.closed_by_manager_id) == str(manager.id)
        review = db.query(AlertReview).filter(AlertReview.investigation_id == uuid.UUID(str(inv))).first()
        assert review.decision == "approved"
        assert review.approved_conclusion == "confirmed_attack"


class TestInv11FalsePositive:
    def test_approval_of_false_positive_closes_as_false_positive(
        self, client, db, alert, analyst, manager
    ):
        _assigned(db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        resp = _submit(
            client, db, alert, analyst,
            proposed_conclusion="false_positive",
            no_action_rationale="Benign travel login",
        )
        inv = resp.json()["id"]
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
              {"investigation_id": inv})
        db.expire_all()
        fresh = db.query(Alert).filter(Alert.id == uuid.UUID(str(alert.id))).first()
        assert fresh.status == "false_positive"
        assert fresh.resolution == "false_positive"


class TestInv12InsufficientEvidence:
    def test_insufficient_is_not_counted_as_attack_or_false_positive(
        self, client, db, alert, analyst, manager
    ):
        _assigned(db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        inv = _submit(
            client, db, alert, analyst,
            proposed_conclusion="insufficient_evidence",
            no_action_rationale="Logs were incomplete",
        ).json()["id"]
        # Without explicit residual-risk acceptance the closure is refused.
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": inv},
        )
        assert resp.status_code == 422
        db.expire_all()
        assert db.query(Alert).filter(Alert.id == uuid.UUID(str(alert.id))).first().status == "pending_review"

    def test_explicit_residual_risk_acceptance_closes_preserving_the_conclusion(
        self, client, db, alert, analyst, manager
    ):
        _assigned(db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db)
        inv = _submit(
            client, db, alert, analyst,
            proposed_conclusion="insufficient_evidence",
            no_action_rationale="Logs were incomplete",
        ).json()["id"]
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": inv, "residual_risk_accepted": True},
        )
        assert resp.status_code == 200, resp.json()
        db.expire_all()
        fresh = db.query(Alert).filter(Alert.id == uuid.UUID(str(alert.id))).first()
        assert fresh.resolution == "insufficient_evidence"
        assert fresh.resolution != "confirmed_attack"
        assert fresh.status != "false_positive"
        review = db.query(AlertReview).filter(AlertReview.investigation_id == uuid.UUID(str(inv))).first()
        assert review.approved_conclusion == "insufficient_evidence"
        assert review.residual_risk_accepted is True


# =============================================================================
# INV-13 - reinvestigation
# =============================================================================

class TestInv13Reinvestigation:
    def test_reinvestigation_preserves_history_and_requires_a_new_round(
        self, client, db, alert, analyst, manager
    ):
        first = _prepare_pending(client, db, alert, analyst)
        _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/request-reinvestigation",
            manager, db, {"investigation_id": first, "reason": "Need the firewall logs"},
        )
        db.expire_all()
        assert db.query(Alert).filter(Alert.id == uuid.UUID(str(alert.id))).first().status == "reopened"
        # The old investigation is preserved, unmodified.
        assert db.query(AlertInvestigation).filter(AlertInvestigation.id == uuid.UUID(str(first))).count() == 1
        # Approving the OLD investigation is now stale.
        stale = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": first},
        )
        assert stale.status_code == 409
        # A new round is required.
        assert _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/start-investigation", analyst, db
        ).status_code == 200
        second = _submit(client, db, alert, analyst).json()["id"]
        assert second != first
        db.expire_all()
        rounds = [
            r.round_number for r in db.query(AlertInvestigation)
            .filter(AlertInvestigation.alert_id == alert.id)
            .order_by(AlertInvestigation.round_number)
        ]
        assert rounds == [1, 2]

    def test_reinvestigation_requires_a_reason(self, client, db, alert, analyst, manager):
        inv = _prepare_pending(client, db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/request-reinvestigation",
            manager, db, {"investigation_id": inv, "reason": "   "},
        )
        assert resp.status_code == 422


# =============================================================================
# INV-14 - stale / mismatched / cross-alert references
# =============================================================================

class TestInv14References:
    def test_a_nonexistent_investigation_is_404(self, client, db, alert, analyst, manager):
        _prepare_pending(client, db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": str(uuid.uuid4())},
        )
        assert resp.status_code == 404

    def test_a_malformed_id_is_422(self, client, db, alert, analyst, manager):
        _prepare_pending(client, db, alert, analyst)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": "not-a-uuid"},
        )
        assert resp.status_code == 422

    def test_a_cross_alert_investigation_is_409(
        self, client, db, alert, analyst, manager, subject
    ):
        _prepare_pending(client, db, alert, analyst)
        attempt = LoginAttempt(
            event_id=uuid.uuid4(), user_id=subject.id, username_attempted="x",
            outcome="success", timestamp=datetime.now(timezone.utc),
        )
        db.add(attempt)
        db.flush()
        other = Alert(login_attempt_id=attempt.id, status="pending_review", risk_level="high")
        db.add(other)
        db.flush()
        foreign = AlertInvestigation(
            alert_id=other.id, round_number=1, assigned_soc_id=analyst.id,
            submitted_by_user_id=analyst.id, summary="s", reasoning="r",
            proposed_conclusion="confirmed_attack",
        )
        db.add(foreign)
        db.commit()
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
            {"investigation_id": str(foreign.id)},
        )
        assert resp.status_code == 409


# =============================================================================
# INV-17 - protective actions stay immediate
# =============================================================================

class TestInv17ImmediateActions:
    def test_soc_can_act_while_pending_review(self, client, db, alert, analyst, core_receiver):
        inv = _prepare_pending(client, db, alert, analyst)
        assert inv is not None
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "containment"},
        )
        assert resp.status_code == 200, resp.json()
        assert resp.json()["enforcement"] == "applied"


# =============================================================================
# INV-18 / INV-19 / INV-20 - enforcement evidence, idempotency, D11
# =============================================================================

class TestInv18EnforcementOutcomes:
    def test_applied_is_typed(self, client, db, alert, analyst, core_receiver):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REQUIRE_MFA", "reason": "x"},
        )
        assert resp.status_code == 200
        assert resp.json()["enforcement"] == "applied"

    def test_a_transport_timeout_is_unknown_not_failed(
        self, client, db, alert, analyst, monkeypatch
    ):
        import httpx
        from app import internal_client

        async def _timeout(*_a, **_k):
            return internal_client.ActionOutcome(
                error="core_unreachable:ReadTimeout", uncertain=True
            )

        monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _timeout)
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x"},
        )
        assert resp.status_code == 504
        db.expire_all()
        events = db.query(AlertTimeline).filter(AlertTimeline.alert_id == alert.id).all()
        assert any(e.event_type == "action_unknown" for e in events)
        assert not any(e.event_type == "action_applied" for e in events)


class TestInv19OperationIdentity:
    def test_a_new_operation_after_a_completed_one_is_not_suppressed(
        self, client, db, alert, analyst, core_receiver
    ):
        first = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x"},
        )
        assert first.status_code == 200
        op1 = first.json()["operation_id"]
        second = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "again"},
        )
        assert second.status_code == 200
        assert second.json()["operation_id"] != op1

    def test_replaying_a_completed_operation_is_a_noop(
        self, client, db, alert, analyst, core_receiver
    ):
        first = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x"},
        )
        op = first.json()["operation_id"]
        replay = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x", "operation_id": op},
        )
        assert replay.status_code == 200
        assert replay.json()["status"] == "already_applied"

    def test_reusing_an_operation_id_for_another_action_is_409(
        self, client, db, alert, analyst, core_receiver
    ):
        first = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x"},
        )
        op = first.json()["operation_id"]
        conflict = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REQUIRE_MFA", "reason": "x", "operation_id": op},
        )
        assert conflict.status_code == 409

    def test_an_unknown_outcome_retried_with_the_same_id_converges(
        self, client, db, alert, analyst, core_receiver, monkeypatch
    ):
        """An UNCERTAIN outcome keeps the identity and a retry applies it once.

        The first delivery times out (ReadTimeout -> ``unknown``): the
        operation id is returned in the header so the client can retry with
        the SAME identity instead of minting a second logical operation.
        The retry must not be suppressed as a duplicate, must reach Core
        exactly once more, and must converge to ``applied``.
        """
        from app import internal_client

        real = internal_client.enforce_action_in_core_detailed
        calls = {"n": 0}

        async def _first_times_out_then_real(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                return internal_client.ActionOutcome(
                    error="core_unreachable:ReadTimeout", uncertain=True
                )
            return await real(*a, **k)

        monkeypatch.setattr(
            internal_client, "enforce_action_in_core_detailed",
            _first_times_out_then_real,
        )

        first = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x"},
        )
        assert first.status_code == 504
        op = first.headers.get("X-Sentinel-Operation-Id")
        assert op
        assert "unknown" in first.json()["detail"].lower()

        retry = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x", "operation_id": op},
        )
        assert retry.status_code == 200, retry.json()
        assert retry.json()["enforcement"] == "applied"
        assert retry.json()["operation_id"] == op
        assert calls["n"] == 2
        # Exactly one successful enforcement reached Core for this operation.
        core_receiver.assert_only_actions(expected_count=1)

        db.expire_all()
        events = (
            db.query(AlertTimeline)
            .filter(
                AlertTimeline.alert_id == alert.id,
                AlertTimeline.operation_id == op,
            )
            .all()
        )
        assert sum(e.event_type == "action_applied" for e in events) == 1
        assert not any(e.event_type == "action_failed" for e in events)


class TestInv20D11Propagation:
    def test_last_active_admin_refusal_is_a_409_with_the_stable_reason(
        self, client, db, analyst, core_receiver
    ):
        """D11 on the TRUE last active admin, not on an ordinary user.

        The alert subject is the deployment's ONLY active
        ``SECURITY_ADMIN``, so a ``LOCK_USER`` against it must be refused by
        Core with exactly 409, the stable reason and no enforcement
        evidence.  The previous version of this test locked a plain
        ``USER`` and accepted either outcome, which could never prove D11.
        """
        admin = _make_user(db, "m16_last_admin", ("USER", "SECURITY_ADMIN"))
        attempt = LoginAttempt(
            event_id=uuid.uuid4(),
            user_id=admin.id,
            username_attempted=admin.username,
            outcome="success",
            timestamp=datetime.now(timezone.utc),
        )
        db.add(attempt)
        db.flush()
        admin_alert = Alert(login_attempt_id=attempt.id, status="open", risk_level="critical")
        db.add(admin_alert)
        db.commit()
        db.refresh(admin_alert)

        resp = _call(
            client, "POST", f"/api/v1/alerts/{admin_alert.id}/actions",
            analyst, db, {"action": "LOCK_USER", "reason": "containment"},
        )

        # Exact status and exact machine-readable reason.
        assert resp.status_code == 409, resp.json()
        assert resp.headers.get("X-Sentinel-Refusal-Reason") == "LAST_ACTIVE_ADMIN"
        assert resp.json()["detail"] == (
            "Cannot remove or lock the last active SECURITY_ADMIN"
        )

        # Typed refusal evidence: an action_refused event carrying the
        # operation id, and no action_applied event.
        db.expire_all()
        events = (
            db.query(AlertTimeline)
            .filter(AlertTimeline.alert_id == admin_alert.id)
            .all()
        )
        refused = [e for e in events if e.event_type == "action_refused"]
        assert len(refused) == 1
        assert refused[0].operation_id
        assert not any(e.event_type == "action_applied" for e in events)

        # Nothing was enforced in Core: the admin is still active.
        db.refresh(admin)
        assert admin.status == "active"
        assert admin.locked_at is None

        # Exactly ONE action reached Core - the requested LOCK_USER - and no
        # substitute action was attempted after the refusal.
        core_receiver.assert_only_actions(expected_count=1)
        assert core_receiver.last()["json"]["action"] == "LOCK_USER"


# =============================================================================
# INV-21 - authentic timeline
# =============================================================================

class TestInv21TimelineAuthenticity:
    @pytest.mark.parametrize(
        "event_type",
        ["investigation_approved", "investigation_submitted", "action_applied",
         "assigned", "acknowledged", "resolved"],
    )
    def test_a_client_cannot_forge_a_server_owned_event(
        self, client, db, alert, analyst, event_type
    ):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/timeline", analyst, db,
            {"event_type": event_type, "comment": "forged"},
        )
        assert resp.status_code == 400

    def test_a_plain_note_is_allowed_and_attributed(self, client, db, alert, analyst):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/timeline", analyst, db,
            {"event_type": "note_added", "comment": "real note"},
        )
        assert resp.status_code == 200
        assert resp.json()["actor_id"] == str(analyst.id)

    def test_closure_attribution_is_authentic(self, client, db, alert, analyst, manager):
        inv = _prepare_pending(client, db, alert, analyst)
        _call(client, "POST", f"/api/v1/alerts/{alert.id}/approve", manager, db,
              {"investigation_id": inv})
        db.expire_all()
        approved = (
            db.query(AlertTimeline)
            .filter(
                AlertTimeline.alert_id == alert.id,
                AlertTimeline.event_type == "investigation_approved",
            )
            .one()
        )
        assert str(approved.actor_id) == str(manager.id)
        assert str(approved.investigation_id) == str(inv)


# =============================================================================
# INV-24 - protected behaviour (application level)
# =============================================================================

class TestInv24ProtectedBehaviour:
    def test_plain_user_cannot_read_alerts(self, client, db, alert, subject):
        resp = _call(client, "GET", f"/api/v1/alerts/{alert.id}", subject, db)
        assert resp.status_code == 403

    def test_manager_can_still_read(self, client, db, alert, manager):
        assert _call(client, "GET", f"/api/v1/alerts/{alert.id}", manager, db).status_code == 200

    def test_soc_can_still_read(self, client, db, alert, analyst):
        assert _call(client, "GET", f"/api/v1/alerts/{alert.id}", analyst, db).status_code == 200

    def test_the_filter_accepts_every_lifecycle_state(self, client, db, analyst):
        for status in (
            "open", "acknowledged", "in_progress", "pending_review",
            "reopened", "resolved", "false_positive",
        ):
            resp = _call(
                client, "GET", f"/api/v1/alerts?status={status}", analyst, db
            )
            assert resp.status_code == 200, (status, resp.json())

    def test_an_unknown_status_filter_is_400(self, client, db, analyst):
        resp = _call(client, "GET", "/api/v1/alerts?status=escalated", analyst, db)
        assert resp.status_code == 400

    def test_security_admin_cannot_read_investigations_or_reviews(self, client, db, alert):
        """M16-R3 (R3-04): SECURITY_ADMIN is NOT a SOC/Manager alert reader."""
        admin = _make_user(db, "m16_admin_reader", ("USER", "SECURITY_ADMIN"))
        assert _call(client, "GET", f"/api/v1/alerts/{alert.id}", admin, db).status_code == 403
        assert _call(
            client, "GET", f"/api/v1/alerts/{alert.id}/investigations", admin, db
        ).status_code == 403
        assert _call(
            client, "GET", f"/api/v1/alerts/{alert.id}/reviews", admin, db
        ).status_code == 403


# =============================================================================
# M16-R3 - conditional assignment (R3-02) & CORS/headers contract (R3-03)
# =============================================================================

class TestR3ConditionalAssignmentAndHeaders:
    def test_assign_expecting_null_succeeds_when_unassigned_and_fails_409_when_assigned(
        self, client, db, alert, analyst, analyst2
    ):
        target = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst.id).first()
        target2 = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst2.id).first()
        # First assign expecting null on an unassigned alert -> 200.
        first = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst, db,
            {"assigned_to_id": str(target.id), "expected_assigned_to_id": None},
        )
        assert first.status_code == 200, first.json()
        assert first.json()["assigned_to_id"] == str(target.id)

        # Second assign explicitly expecting null when already assigned -> 409!
        conflict = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst2, db,
            {"assigned_to_id": str(target2.id), "expected_assigned_to_id": None},
        )
        assert conflict.status_code == 409, conflict.json()
        db.expire_all()
        assert str(db.query(Alert).get(alert.id).assigned_to_id) == str(target.id)

    def test_assign_omitting_expected_assigned_to_id_stays_backward_compatible(
        self, client, db, alert, analyst, analyst2
    ):
        target = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst.id).first()
        target2 = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst2.id).first()
        assert _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst, db,
            {"assigned_to_id": str(target.id)},
        ).status_code == 200
        # Legacy client omits expected_assigned_to_id entirely -> allowed.
        second = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst2, db,
            {"assigned_to_id": str(target2.id)},
        )
        assert second.status_code == 200, second.json()
        assert second.json()["assigned_to_id"] == str(target2.id)

    def test_assign_with_stale_uuid_is_409(
        self, client, db, alert, analyst, analyst2
    ):
        target = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst.id).first()
        target2 = db.query(SocAnalyst).filter(SocAnalyst.user_id == analyst2.id).first()
        assert _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst, db,
            {"assigned_to_id": str(target.id), "expected_assigned_to_id": None},
        ).status_code == 200
        stale = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/assign", analyst2, db,
            {
                "assigned_to_id": str(target2.id),
                "expected_assigned_to_id": str(uuid.uuid4()),
            },
        )
        assert stale.status_code == 409, stale.json()

    def test_action_response_headers_and_refusal_replay_reason(
        self, client, db, analyst, core_receiver
    ):
        admin = _make_user(db, "m16_r3_last_admin", ("USER", "SECURITY_ADMIN"))
        attempt = LoginAttempt(
            event_id=uuid.uuid4(),
            user_id=admin.id,
            username_attempted=admin.username,
            outcome="success",
            timestamp=datetime.now(timezone.utc),
        )
        db.add(attempt)
        db.flush()
        admin_alert = Alert(login_attempt_id=attempt.id, status="open", risk_level="critical")
        db.add(admin_alert)
        db.commit()

        op = f"op-{uuid.uuid4()}"
        first = _call(
            client, "POST", f"/api/v1/alerts/{admin_alert.id}/actions",
            analyst, db, {"action": "LOCK_USER", "reason": "d11", "operation_id": op},
        )
        assert first.status_code == 409
        assert first.headers.get("X-Sentinel-Operation-Id") == op
        assert first.headers.get("X-Sentinel-Operation-State") == "refused"
        assert first.headers.get("X-Sentinel-Refusal-Reason") == "LAST_ACTIVE_ADMIN"

        replay = _call(
            client, "POST", f"/api/v1/alerts/{admin_alert.id}/actions",
            analyst, db, {"action": "LOCK_USER", "reason": "d11", "operation_id": op},
        )
        assert replay.status_code == 409
        assert replay.headers.get("X-Sentinel-Operation-Id") == op
        assert replay.headers.get("X-Sentinel-Operation-State") == "refused"
        assert replay.headers.get("X-Sentinel-Refusal-Reason") == "LAST_ACTIVE_ADMIN"

    def test_action_200_sets_operation_headers_for_applied_and_already_applied(
        self, client, db, alert, analyst, core_receiver
    ):
        op = f"op-{uuid.uuid4()}"
        first = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x", "operation_id": op},
        )
        assert first.status_code == 200
        assert first.headers.get("X-Sentinel-Operation-Id") == op
        assert first.headers.get("X-Sentinel-Operation-State") in ("applied", "already_applied")
        assert first.json()["operation_state"] == first.headers.get("X-Sentinel-Operation-State")

        replay = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REVOKE_SESSIONS", "reason": "x", "operation_id": op},
        )
        assert replay.status_code == 200
        assert replay.headers.get("X-Sentinel-Operation-Id") == op
        assert replay.headers.get("X-Sentinel-Operation-State") == "already_applied"
        assert replay.json()["operation_state"] == "already_applied"
        assert replay.json()["details"]["deduplicated"] is True

    def test_cors_exposes_sentinel_operation_headers_for_allowlisted_origin_only(self):
        from fastapi import FastAPI
        from fastapi.responses import JSONResponse
        from fastapi.testclient import TestClient
        from app.cors_config import EXPOSED_HEADERS, install_cors_middleware

        mini = FastAPI()
        install_cors_middleware(mini, ["https://soc.example.test"])

        @mini.post("/probe")
        def _probe():
            return JSONResponse(
                {"ok": True},
                headers={
                    "X-Sentinel-Operation-Id": "op-12345678",
                    "X-Sentinel-Operation-State": "refused",
                    "X-Sentinel-Refusal-Reason": "LAST_ACTIVE_ADMIN",
                },
            )

        tc = TestClient(mini)
        # Allow-listed cross-origin receives expose-headers and exact origin.
        allowed = tc.post("/probe", headers={"Origin": "https://soc.example.test"})
        assert allowed.headers.get("access-control-allow-origin") == "https://soc.example.test"
        exposed = {
            h.strip().lower()
            for h in (allowed.headers.get("access-control-expose-headers") or "").split(",")
            if h.strip()
        }
        for header in EXPOSED_HEADERS:
            assert header.lower() in exposed, exposed

        # Disallowed origin does not receive access-control-allow-origin.
        disallowed = tc.post("/probe", headers={"Origin": "https://evil.example.test"})
        assert "access-control-allow-origin" not in {
            k.lower() for k in disallowed.headers.keys()
        }

        # Same-origin (no Origin header) still receives the headers directly.
        same = tc.post("/probe")
        assert same.headers.get("X-Sentinel-Operation-State") == "refused"
        assert same.headers.get("X-Sentinel-Refusal-Reason") == "LAST_ACTIVE_ADMIN"

    def test_unexpected_integrity_error_rolls_back_and_skips_core(
        self, client, db, alert, analyst, monkeypatch
    ):
        from sqlalchemy.exc import IntegrityError
        from sqlalchemy.orm import Session as _OrmSession
        from app import internal_client
        from app.models import AlertActionOperation

        called = {"n": 0}

        async def _no_core(*a, **k):
            called["n"] += 1
            raise AssertionError("Core must not be called")

        monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _no_core)
        real_flush = _OrmSession.flush

        class _FakeErr(Exception):
            pass

        def _boom(self, *a, **k):
            if any(isinstance(o, AlertActionOperation) for o in self.new):
                raise IntegrityError("INSERT", {}, _FakeErr("CHECK constraint failed: other"))
            return real_flush(self, *a, **k)

        monkeypatch.setattr(_OrmSession, "flush", _boom)
        op = f"op-{uuid.uuid4()}"
        resp = _call(
            client, "POST", f"/api/v1/alerts/{alert.id}/actions",
            analyst, db, {"action": "REQUIRE_MFA", "reason": "x", "operation_id": op},
        )
        assert resp.status_code == 500
        assert called["n"] == 0
        assert db.query(AlertActionOperation).filter_by(operation_id=op).first() is None
        assert db.query(AlertTimeline).filter_by(operation_id=op).count() == 0
