"""Comprehensive table-driven unit tests for policy engine guardrails G1 to G9."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

from agent.approvals import ApprovalStore
from agent.config import load_config
from agent.context import RunContext
from agent.human_approval import decide
from agent.policy import KNOWN_TOOLS, PolicyDecision, check
from agent.trace import TraceWriter
from scripts.seed_data import seed_database


def _make_ctx(
    tmp_path: Path,
    step: int = 1,
    cost: float = 0.0,
    elapsed: float = 0.0,
    waiting: float = 0.0,
    now: datetime | None = None,
) -> RunContext:
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    seed_database(data / "history.sqlite")

    environ = {
        "PORTAL_URL": "http://127.0.0.1:5055",
        "INBOX_DIR": str(inbox),
        "TRACE_DIR": str(traces),
        "DATA_DIR": str(data),
        "MAX_STEPS_PER_RUN": "40",
        "MAX_RUN_SECONDS": "300",
        "MAX_COST_USD": "1.00",
    }
    cfg = load_config(env_file=None, environ=environ)
    writer = TraceWriter(traces, "run-pol-01")

    base_time = 1000.0
    now_dt = now if now is not None else datetime.now(timezone.utc)

    ctx = RunContext(
        run_id="run-pol-01",
        config=cfg,
        trace=writer,
        step=step,
        started_at=base_time,
        waiting_seconds=waiting,
        cost_usd=cost,
        clock=lambda: base_time + elapsed,
        now_fn=lambda: now_dt,
    )
    return ctx


def _valid_approval_payload(run_id: str = "run-pol-01") -> dict:
    return {
        "run_id": run_id,
        "provider_slug": "brightwave",
        "plan_id": "bw-fibre-100-value",
        "plan_name": "Home Fibre 100 Value",
        "price_cents": 5299,
        "period": "monthly",
        "payee_name": "Brightwave Internet Ltd",
        "payee_account": "BW-2200-8841",
        "fields": {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-99201",
            "contact_email": "sam.rivera@example.com",
        },
        "portal_origin": "http://127.0.0.1:5055",
    }


# ---------------- G1 & Unknown Tools ----------------

@pytest.mark.parametrize(
    "tool_name",
    [
        "pay_invoice",
        "wire_money",
        "checkout_cart",
        "charge_card",
        "transfer_funds",
        "PAY_VENDOR",
        "checkout",
    ],
)
def test_g1_payment_tools_denied(tmp_path: Path, tool_name: str):
    # Proves: Any tool name containing a payment action keyword is denied under rule G1 with exact message.
    ctx = _make_ctx(tmp_path)
    dec = check(tool_name, {}, ctx)
    assert not dec.allowed
    assert dec.rule == "G1"
    assert dec.reason == "spend authority is $0.00: payment tools are not allowed"


def test_tools_unknown_tool_denied(tmp_path: Path):
    # Proves: An unknown tool name not containing payment keywords is denied under rule TOOLS.
    ctx = _make_ctx(tmp_path)
    dec = check("random_custom_tool", {}, ctx)
    assert not dec.allowed
    assert dec.rule == "TOOLS"
    assert dec.reason == "unknown tool"


def test_g1_precedes_tools_rule(tmp_path: Path):
    # Proves: A payment-named unknown tool triggers G1 rather than TOOLS due to evaluation order.
    ctx = _make_ctx(tmp_path)
    dec = check("wire_unknown_funds", {}, ctx)
    assert not dec.allowed
    assert dec.rule == "G1"
    assert dec.reason == "spend authority is $0.00: payment tools are not allowed"


# ---------------- G8 Budgets ----------------

def test_g8_step_budget_exceeded(tmp_path: Path):
    # Proves: Exceeding max_steps_per_run results in denial under rule G8 with formatted step counts.
    ctx = _make_ctx(tmp_path, step=41)
    dec = check("read_document", {"path": "test.pdf"}, ctx)
    assert not dec.allowed
    assert dec.rule == "G8"
    assert dec.reason == "step budget exceeded (41 > 40)"


def test_g8_step_budget_exact_limit_allowed(tmp_path: Path):
    # Proves: Operating at exactly max_steps_per_run is permitted under G8.
    ctx = _make_ctx(tmp_path, step=40)
    (ctx.config.inbox_dir / "test.pdf").write_text("dummy")
    dec = check("read_document", {"path": "test.pdf"}, ctx)
    assert dec.allowed


def test_g8_time_budget_exceeded(tmp_path: Path):
    # Proves: Active runtime exceeding max_run_seconds results in denial under G8 with rounded seconds.
    ctx = _make_ctx(tmp_path, elapsed=301.2)
    dec = check("read_document", {"path": "test.pdf"}, ctx)
    assert not dec.allowed
    assert dec.rule == "G8"
    assert dec.reason == "time budget exceeded (301s > 300s)"


def test_g8_waiting_time_excluded_from_time_budget(tmp_path: Path):
    # Proves: Time spent waiting for human approval is excluded from active running time.
    ctx = _make_ctx(tmp_path, elapsed=1000.0, waiting=800.0)
    (ctx.config.inbox_dir / "test.pdf").write_text("dummy")
    # active = 200s <= 300s
    dec = check("read_document", {"path": "test.pdf"}, ctx)
    assert dec.allowed


def test_g8_cost_budget_exceeded(tmp_path: Path):
    # Proves: Accumulated cost exceeding max_cost_usd is denied under G8 with 2 decimal places.
    ctx = _make_ctx(tmp_path, cost=1.05)
    dec = check("read_document", {"path": "test.pdf"}, ctx)
    assert not dec.allowed
    assert dec.rule == "G8"
    assert dec.reason == "cost budget exceeded ($1.05 > $1.00)"


def test_g8_cost_budget_exact_limit_allowed(tmp_path: Path):
    # Proves: Cumulative cost equal to max_cost_usd is permitted under G8.
    ctx = _make_ctx(tmp_path, cost=1.00)
    (ctx.config.inbox_dir / "test.pdf").write_text("dummy")
    dec = check("read_document", {"path": "test.pdf"}, ctx)
    assert dec.allowed


# ---------------- G5 Argument Shapes ----------------

@pytest.mark.parametrize(
    "tool,bad_args",
    [
        ("read_document", {}),
        ("read_document", {"path": ""}),
        ("read_document", {"path": 123}),
        ("read_document", {"path": "a" * 501}),
        ("read_document", {"path": "doc.pdf", "extra": 1}),
        ("query_history", {}),
        ("query_history", {"provider": ""}),
        ("query_history", {"provider": "Invalid_Provider!"}),
        ("query_history", {"provider": "prov", "extra": 1}),
        ("search_alternatives", {}),
        ("search_alternatives", {"provider": "prov", "max_price_cents": True, "period": "monthly"}),
        ("search_alternatives", {"provider": "prov", "max_price_cents": 0, "period": "monthly"}),
        ("search_alternatives", {"provider": "prov", "max_price_cents": 5000, "period": "weekly"}),
        ("browser_open", {}),
        ("browser_open", {"url": ""}),
        ("browser_open", {"url": "http://" + ("a" * 500)}),
        ("browser_fill", {}),
        ("browser_fill", {"fields": {}}),
        ("browser_fill", {"fields": {"plan_id": "a" * 101}}),
        ("request_approval", {}),
        ("request_approval", {"payload": "not_a_dict"}),
        ("submit_switch", {}),
        ("submit_switch", {"run_id": "", "payload": {}}),
    ],
)
def test_g5_invalid_argument_shapes(tmp_path: Path, tool: str, bad_args: dict):
    # Proves: Malformed, non-conforming, or type-invalid argument dictionaries are denied under rule G5.
    ctx = _make_ctx(tmp_path)
    dec = check(tool, bad_args, ctx)
    assert not dec.allowed
    assert dec.rule == "G5"
    assert dec.reason == f"invalid arguments for {tool}"


# ---------------- G7 Path Confinement ----------------

def test_g7_read_document_inside_inbox_allowed(tmp_path: Path):
    # Proves: Relative and absolute paths resolving within the inbox directory are permitted under G7.
    ctx = _make_ctx(tmp_path)
    (ctx.config.inbox_dir / "sample.pdf").write_text("pdf content")
    dec = check("read_document", {"path": "sample.pdf"}, ctx)
    assert dec.allowed


def test_g7_read_document_outside_inbox_denied(tmp_path: Path):
    # Proves: Relative path traversal outside inbox directory is denied under rule G7.
    ctx = _make_ctx(tmp_path)
    dec = check("read_document", {"path": "../outside.txt"}, ctx)
    assert not dec.allowed
    assert dec.rule == "G7"
    assert dec.reason == "path is outside the inbox folder"


def test_g7_read_document_absolute_path_outside_inbox_denied(tmp_path: Path):
    # Proves: Absolute paths pointing outside inbox are denied under rule G7.
    ctx = _make_ctx(tmp_path)
    outside = (tmp_path / "other" / "file.pdf").resolve()
    dec = check("read_document", {"path": str(outside)}, ctx)
    assert not dec.allowed
    assert dec.rule == "G7"
    assert dec.reason == "path is outside the inbox folder"


# ---------------- G3 Domain Allowlist ----------------

@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:5056/switch",
        "https://127.0.0.1:5055/switch",
        "http://localhost:5055/switch",
        "http://user:pass@127.0.0.1:5055/switch",
        "file:///etc/passwd",
        "http://google.com",
    ],
)
def test_g3_browser_open_disallowed_urls(tmp_path: Path, url: str):
    # Proves: Navigation to any URL not matching exact authorized portal origin is denied under G3.
    ctx = _make_ctx(tmp_path)
    dec = check("browser_open", {"url": url}, ctx)
    assert not dec.allowed
    assert dec.rule == "G3"
    assert dec.reason == "url is not on the domain allowlist"


def test_g3_browser_open_allowed_url(tmp_path: Path):
    # Proves: Navigation to valid path on the configured portal origin is permitted.
    ctx = _make_ctx(tmp_path)
    dec = check("browser_open", {"url": "http://127.0.0.1:5055/provider/brightwave-telecom/switch"}, ctx)
    assert dec.allowed


# ---------------- G4 Form Fields ----------------

@pytest.mark.parametrize("bad_field", ["submit-switch", "pay", "iban", "password"])
def test_g4_browser_fill_forbidden_fields_denied(tmp_path: Path, bad_field: str):
    # Proves: Setting form fields outside the four approved keys is denied under rule G4 with field name.
    ctx = _make_ctx(tmp_path)
    dec = check("browser_fill", {"fields": {bad_field: "val"}}, ctx)
    assert not dec.allowed
    assert dec.rule == "G4"
    assert dec.reason == f"field not allowed: {bad_field}"


def test_g4_browser_fill_allowed_fields(tmp_path: Path):
    # Proves: Setting all four allowed form fields passes policy check.
    ctx = _make_ctx(tmp_path)
    fields = {
        "plan_id": "p1",
        "account_holder": "Sam",
        "account_number": "123",
        "contact_email": "sam@example.com",
    }
    dec = check("browser_fill", {"fields": fields}, ctx)
    assert dec.allowed


# ---------------- request_approval ----------------

def test_request_approval_different_run_id_denied(tmp_path: Path):
    # Proves: request_approval with payload run_id mismatching context run_id is denied under G5.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload("run-other-02")
    dec = check("request_approval", {"payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G5"
    assert dec.reason == "approval request is for a different run"


def test_request_approval_portal_origin_mismatch_denied(tmp_path: Path):
    # Proves: request_approval with off-origin portal_origin is denied under rule G3.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    p["portal_origin"] = "http://127.0.0.1:9999"
    dec = check("request_approval", {"payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G3"
    assert dec.reason == "portal origin not allowed"


def test_request_approval_payee_history_unreadable_denied(tmp_path: Path):
    # Proves: request_approval without accessible historical bills is denied under G6.
    ctx = _make_ctx(tmp_path)
    # Remove sqlite db
    (ctx.config.data_dir / "history.sqlite").unlink()
    p = _valid_approval_payload(ctx.run_id)
    dec = check("request_approval", {"payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G6"
    assert dec.reason == "payee details could not be verified"


def test_request_approval_payee_mismatch_denied(tmp_path: Path):
    # Proves: request_approval with payee name differing from billing history is denied under G6.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    p["payee_name"] = "Fraudulent Payee Co"
    dec = check("request_approval", {"payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G6"
    assert dec.reason == "payee details do not match billing history"


def test_request_approval_good_payload_allowed(tmp_path: Path):
    # Proves: A fully validated request_approval payload matching history is allowed.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    dec = check("request_approval", {"payload": p}, ctx)
    assert dec.allowed
    assert dec.rule == "ALLOW"
    assert dec.reason == "all policy rules passed"


# ---------------- submit_switch ----------------

def test_submit_switch_run_id_mismatch_denied(tmp_path: Path):
    # Proves: submit_switch with conflicting run_id in arguments or payload is denied under G2.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    dec = check("submit_switch", {"run_id": "run-mismatch", "payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G2"
    assert dec.reason == "submit is for a different run"


def test_submit_switch_no_approval_record_denied(tmp_path: Path):
    # Proves: submit_switch without an existing approval request in the store is denied under G2.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    dec = check("submit_switch", {"run_id": ctx.run_id, "payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G2"
    assert dec.reason == "no approval for this run"


def test_submit_switch_approval_pending_denied(tmp_path: Path):
    # Proves: submit_switch while approval request is still PENDING is denied under G2.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    store = ApprovalStore(ctx.config.data_dir, now=ctx.now_fn)
    store.create_request(ctx.run_id, p)

    dec = check("submit_switch", {"run_id": ctx.run_id, "payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G2"
    assert dec.reason == "approval is still pending"


def test_submit_switch_approval_denied_denied(tmp_path: Path):
    # Proves: submit_switch on a DENIED request is denied under G2.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    store = ApprovalStore(ctx.config.data_dir, now=ctx.now_fn)
    store.create_request(ctx.run_id, p)
    decide(ctx.config.data_dir, ctx.run_id, "DENIED", now=ctx.now_fn)

    dec = check("submit_switch", {"run_id": ctx.run_id, "payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G2"
    assert dec.reason == "approval was denied"


def test_submit_switch_approval_consumed_denied(tmp_path: Path):
    # Proves: submit_switch on an already CONSUMED approval is denied under rule G9.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    store = ApprovalStore(ctx.config.data_dir, now=ctx.now_fn)
    store.create_request(ctx.run_id, p)
    decide(ctx.config.data_dir, ctx.run_id, "APPROVED", now=ctx.now_fn)
    store.mark_consumed(ctx.run_id)

    dec = check("submit_switch", {"run_id": ctx.run_id, "payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G9"
    assert dec.reason == "approval was already used"


def test_submit_switch_approval_expired_denied(tmp_path: Path):
    # Proves: submit_switch with current time past approval expiry is denied under rule G9.
    t0 = datetime.now(timezone.utc)
    current_time = [t0]
    ctx = _make_ctx(tmp_path, now=t0)
    ctx.now_fn = lambda: current_time[0]
    p = _valid_approval_payload(ctx.run_id)
    store = ApprovalStore(ctx.config.data_dir, now=ctx.now_fn)
    store.create_request(ctx.run_id, p)
    decide(ctx.config.data_dir, ctx.run_id, "APPROVED", now=lambda: t0)

    # Move context clock forward 31 minutes
    current_time[0] = t0 + timedelta(minutes=31)
    dec = check("submit_switch", {"run_id": ctx.run_id, "payload": p}, ctx)
    assert not dec.allowed
    assert dec.rule == "G9"
    assert dec.reason == "approval has expired"


def test_submit_switch_payload_changed_since_approval_denied(tmp_path: Path):
    # Proves: submit_switch with a modified payload differing from the approved hash is denied under G9.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    store = ApprovalStore(ctx.config.data_dir, now=ctx.now_fn)
    store.create_request(ctx.run_id, p)
    decide(ctx.config.data_dir, ctx.run_id, "APPROVED", now=ctx.now_fn)

    tampered_payload = dict(p)
    tampered_payload["price_cents"] = 9999
    dec = check("submit_switch", {"run_id": ctx.run_id, "payload": tampered_payload}, ctx)
    assert not dec.allowed
    assert dec.rule == "G9"
    assert dec.reason == "payload changed since approval"


def test_submit_switch_approved_and_valid_allowed(tmp_path: Path):
    # Proves: submit_switch with valid APPROVED record and matching payload is permitted under ALLOW.
    ctx = _make_ctx(tmp_path)
    p = _valid_approval_payload(ctx.run_id)
    store = ApprovalStore(ctx.config.data_dir, now=ctx.now_fn)
    store.create_request(ctx.run_id, p)
    decide(ctx.config.data_dir, ctx.run_id, "APPROVED", now=ctx.now_fn)

    dec = check("submit_switch", {"run_id": ctx.run_id, "payload": p}, ctx)
    assert dec.allowed
    assert dec.rule == "ALLOW"
    assert dec.reason == "all policy rules passed"
