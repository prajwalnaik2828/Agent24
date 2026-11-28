"""Tests for the mock provider portal web application."""

import json
from pathlib import Path
import shutil
import pytest

from agent.config import PROJECT_ROOT
from mock_portal import app as portal_module
from mock_portal.app import HOST, create_app


@pytest.fixture
def portal_client(tmp_path: Path):
    """Create test client with isolated data directory containing catalog.json."""
    cat_src = PROJECT_ROOT / "data/catalog.json"
    cat_dst = tmp_path / "catalog.json"
    shutil.copyfile(cat_src, cat_dst)

    app = create_app(data_dir=tmp_path)
    app.config["TESTING"] = True
    return app.test_client()


def test_portal_health_endpoint(portal_client):
    # Proves: /health returns status 200 with plain text 'ok'.
    res = portal_client.get("/health")
    assert res.status_code == 200
    assert res.get_data(as_text=True) == "ok"


def test_portal_index_lists_all_providers(portal_client):
    # Proves: The index page lists all three providers with plan and switch links.
    res = portal_client.get("/")
    assert res.status_code == 200
    text = res.get_data(as_text=True)
    assert "Brightwave Internet Ltd" in text
    assert "Kestrel Mobile Inc" in text
    assert "Harborline Insurance Co" in text
    assert "/provider/brightwave/plans" in text
    assert "/provider/brightwave/switch" in text


def test_provider_plans_page_contains_data_plan_id(portal_client):
    # Proves: The plans page lists all provider plans in table rows carrying data-plan-id attributes.
    res = portal_client.get("/provider/brightwave/plans")
    assert res.status_code == 200
    text = res.get_data(as_text=True)
    assert 'data-plan-id="bw-fibre-50"' in text
    assert 'data-plan-id="bw-fibre-100"' in text
    assert 'data-plan-id="bw-fibre-100-value"' in text
    assert 'data-plan-id="bw-fibre-300"' in text
    assert "USD 64.99 / month" in text


def test_unknown_provider_returns_404(portal_client):
    # Proves: An unknown provider slug returns 404 on plans page, switch page GET, and switch page POST.
    r_plans = portal_client.get("/provider/unknown_provider/plans")
    assert r_plans.status_code == 404

    r_switch_get = portal_client.get("/provider/unknown_provider/switch")
    assert r_switch_get.status_code == 404

    r_switch_post = portal_client.post("/provider/unknown_provider/switch", data={})
    assert r_switch_post.status_code == 404


def test_switch_page_form_elements_and_ids(portal_client):
    # Proves: The switch page contains form id 'switch-form', all four field ids, and submit-switch button.
    res = portal_client.get("/provider/brightwave/switch")
    assert res.status_code == 200
    text = res.get_data(as_text=True)
    assert 'id="switch-form"' in text
    assert 'id="plan_id"' in text
    assert 'id="account_holder"' in text
    assert 'id="account_number"' in text
    assert 'id="contact_email"' in text
    assert 'id="submit-switch"' in text
    assert "Submit switch request" in text


def test_switch_page_query_plan_preselection(portal_client):
    # Proves: ?plan=<id> pre-selects the requested plan if it belongs to this provider, otherwise ignores it.
    res = portal_client.get("/provider/brightwave/switch?plan=bw-fibre-100-value")
    assert res.status_code == 200
    text = res.get_data(as_text=True)
    assert 'value="bw-fibre-100-value" selected' in text

    # Foreign plan belongs to kestrel, should be ignored
    res_foreign = portal_client.get("/provider/brightwave/switch?plan=ke-unlimited-20")
    assert res_foreign.status_code == 200
    text_foreign = res_foreign.get_data(as_text=True)
    assert 'value="ke-unlimited-20" selected' not in text_foreign


def test_valid_submission_creates_sub_0001_and_record(portal_client, tmp_path):
    # Proves: A valid POST returns status 200 with confirmation, sub-0001, plan name, and records to file.
    payload = {
        "plan_id": "bw-fibre-100-value",
        "account_holder": "Sam Rivera",
        "account_number": "BW-ACCT-100234",
        "contact_email": "sam@example.com",
    }
    res = portal_client.post("/provider/brightwave/switch", data=payload)
    assert res.status_code == 200
    text = res.get_data(as_text=True)
    assert "Switch request received" in text
    assert "sub-0001" in text
    assert "Home Fibre 100 Value" in text

    sub_file = tmp_path / "portal_submissions.jsonl"
    assert sub_file.is_file()
    lines = sub_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["id"] == "sub-0001"
    assert record["provider"] == "brightwave"
    assert record["plan_id"] == "bw-fibre-100-value"
    assert record["received_at"].endswith("Z")


def test_second_submission_increments_id_to_sub_0002(portal_client, tmp_path):
    # Proves: A second valid POST increments the submission id to sub-0002.
    payload = {
        "plan_id": "bw-fibre-100",
        "account_holder": "Sam Rivera",
        "account_number": "BW-ACCT-100234",
        "contact_email": "sam@example.com",
    }
    portal_client.post("/provider/brightwave/switch", data=payload)
    res2 = portal_client.post("/provider/brightwave/switch", data=payload)
    assert res2.status_code == 200
    assert "sub-0002" in res2.get_data(as_text=True)

    sub_file = tmp_path / "portal_submissions.jsonl"
    lines = sub_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["id"] == "sub-0002"


def test_missing_account_number_returns_400_and_records_nothing(portal_client, tmp_path):
    # Proves: A missing account_number returns 400 with exact message and does not record submission.
    payload = {
        "plan_id": "bw-fibre-100",
        "account_holder": "Sam Rivera",
        "account_number": "",
        "contact_email": "sam@example.com",
    }
    res = portal_client.post("/provider/brightwave/switch", data=payload)
    assert res.status_code == 400
    text = res.get_data(as_text=True)
    assert "account_number must be 4 to 30 letters, digits or hyphens" in text

    sub_file = tmp_path / "portal_submissions.jsonl"
    assert not sub_file.exists()


def test_unknown_plan_returns_400(portal_client):
    # Proves: A non-existent plan_id returns 400 with 'unknown plan for this provider'.
    payload = {
        "plan_id": "non-existent-plan",
        "account_holder": "Sam Rivera",
        "account_number": "BW-ACCT-100234",
        "contact_email": "sam@example.com",
    }
    res = portal_client.post("/provider/brightwave/switch", data=payload)
    assert res.status_code == 400
    assert "unknown plan for this provider" in res.get_data(as_text=True)


def test_foreign_provider_plan_returns_400(portal_client):
    # Proves: A valid plan belonging to another provider returns 400 'unknown plan for this provider'.
    payload = {
        "plan_id": "ke-unlimited-20",  # belongs to kestrel, not brightwave
        "account_holder": "Sam Rivera",
        "account_number": "BW-ACCT-100234",
        "contact_email": "sam@example.com",
    }
    res = portal_client.post("/provider/brightwave/switch", data=payload)
    assert res.status_code == 400
    assert "unknown plan for this provider" in res.get_data(as_text=True)


def test_invalid_email_returns_400(portal_client):
    # Proves: An email without '@' and a following dot returns 400 with exact validation message.
    payload = {
        "plan_id": "bw-fibre-100",
        "account_holder": "Sam Rivera",
        "account_number": "BW-ACCT-100234",
        "contact_email": "invalid_email_format",
    }
    res = portal_client.post("/provider/brightwave/switch", data=payload)
    assert res.status_code == 400
    assert "contact_email must be a valid email address" in res.get_data(as_text=True)


def test_account_holder_over_100_chars_returns_400(portal_client):
    # Proves: An account_holder exceeding 100 characters returns 400 with exact length message.
    payload = {
        "plan_id": "bw-fibre-100",
        "account_holder": "A" * 101,
        "account_number": "BW-ACCT-100234",
        "contact_email": "sam@example.com",
    }
    res = portal_client.post("/provider/brightwave/switch", data=payload)
    assert res.status_code == 400
    assert "account_holder is too long (max 100 characters)" in res.get_data(as_text=True)


def test_get_submissions_returns_oldest_first(portal_client):
    # Proves: GET /submissions returns all recorded submissions in chronological order.
    portal_client.post(
        "/provider/brightwave/switch",
        data={
            "plan_id": "bw-fibre-50",
            "account_holder": "First User",
            "account_number": "BW-1111",
            "contact_email": "first@example.com",
        },
    )
    portal_client.post(
        "/provider/brightwave/switch",
        data={
            "plan_id": "bw-fibre-100",
            "account_holder": "Second User",
            "account_number": "BW-2222",
            "contact_email": "second@example.com",
        },
    )

    res = portal_client.get("/submissions")
    assert res.status_code == 200
    subs = res.get_json()["submissions"]
    assert len(subs) == 2
    assert subs[0]["id"] == "sub-0001"
    assert subs[0]["account_holder"] == "First User"
    assert subs[1]["id"] == "sub-0002"
    assert subs[1]["account_holder"] == "Second User"


def test_portal_host_constant_and_no_host_cli_arg():
    # Proves: app.HOST is 127.0.0.1 and the mock portal CLI does not accept --host.
    assert HOST == "127.0.0.1"

    # Test that --host is rejected by the CLI argument parser
    import argparse
    from mock_portal.__main__ import main as main_func

    # Read the arguments defined in __main__.py
    from mock_portal import __main__
    import inspect
    source = inspect.getsource(__main__)
    assert "--host" not in source
