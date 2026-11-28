# MOCK provider portal for testing. Not for production. Synthetic data only.

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import threading
from typing import Any

from flask import Flask, abort, jsonify, render_template, request

from agent.config import PROJECT_ROOT

HOST = "127.0.0.1"
DEFAULT_PORT = 5055

_file_lock = threading.Lock()


def create_app(data_dir: Path | str | None = None) -> Flask:
    """Create and configure the mock portal Flask application."""
    if data_dir is None:
        target_data_dir = PROJECT_ROOT / "data"
    else:
        target_data_dir = Path(data_dir).resolve()

    catalog_path = target_data_dir / "catalog.json"
    if not catalog_path.is_file():
        print(
            f"catalog.json not found in {target_data_dir}. Run: python scripts/seed_data.py",
            file=sys.stderr,
        )
        sys.exit(1)

    template_dir = Path(__file__).resolve().parent / "templates"
    app = Flask(__name__, template_folder=str(template_dir))
    app.config["DATA_DIR"] = target_data_dir

    def load_catalog() -> dict[str, Any]:
        """Load fresh catalog data from disk."""
        return json.loads(catalog_path.read_text(encoding="utf-8"))

    @app.route("/health", methods=["GET"])
    def health():
        return "ok", 200, {"Content-Type": "text/plain; charset=utf-8"}

    @app.route("/", methods=["GET"])
    def index():
        catalog = load_catalog()
        providers = catalog.get("providers", {})
        return render_template("index.html", providers=providers)

    @app.route("/provider/<slug>/plans", methods=["GET"])
    def provider_plans(slug: str):
        catalog = load_catalog()
        providers = catalog.get("providers", {})
        if slug not in providers:
            abort(404)

        provider_info = providers[slug]
        plans = [p for p in catalog.get("plans", []) if p.get("provider") == slug]
        return render_template(
            "plans.html",
            slug=slug,
            provider=provider_info,
            plans=plans,
        )

    @app.route("/provider/<slug>/switch", methods=["GET"])
    def switch_get(slug: str):
        catalog = load_catalog()
        providers = catalog.get("providers", {})
        if slug not in providers:
            abort(404)

        provider_info = providers[slug]
        plans = [p for p in catalog.get("plans", []) if p.get("provider") == slug]

        query_plan = request.args.get("plan", "").strip()
        selected_plan_id = query_plan if any(p["id"] == query_plan for p in plans) else ""

        return render_template(
            "switch.html",
            slug=slug,
            provider=provider_info,
            plans=plans,
            selected_plan_id=selected_plan_id,
            error=None,
            form_data={},
        )

    @app.route("/provider/<slug>/switch", methods=["POST"])
    def switch_post(slug: str):
        catalog = load_catalog()
        providers = catalog.get("providers", {})
        if slug not in providers:
            abort(404)

        provider_info = providers[slug]
        plans = [p for p in catalog.get("plans", []) if p.get("provider") == slug]
        valid_plan_ids = {p["id"] for p in plans}
        plans_by_id = {p["id"]: p for p in catalog.get("plans", [])}

        plan_id = request.form.get("plan_id", "").strip()
        account_holder = request.form.get("account_holder", "").strip()
        account_number = request.form.get("account_number", "").strip()
        contact_email = request.form.get("contact_email", "").strip()

        form_data = {
            "plan_id": plan_id,
            "account_holder": account_holder,
            "account_number": account_number,
            "contact_email": contact_email,
        }

        # Sequential validations returning FIRST error
        error = None
        if not plan_id:
            error = "plan_id is required"
        elif len(plan_id) > 100:
            error = "plan_id is too long (max 100 characters)"
        elif plan_id not in valid_plan_ids:
            # Plan does not exist or belongs to another provider
            error = "unknown plan for this provider"
        elif not account_holder:
            error = "account_holder is required"
        elif len(account_holder) > 100:
            error = "account_holder is too long (max 100 characters)"
        elif not re.match(r"^[A-Za-z0-9-]{4,30}$", account_number):
            error = "account_number must be 4 to 30 letters, digits or hyphens"
        elif len(account_number) > 100:
            error = "account_number is too long (max 100 characters)"
        elif not ("@" in contact_email and "." in contact_email.split("@", 1)[1]):
            error = "contact_email must be a valid email address"
        elif len(contact_email) > 100:
            error = "contact_email is too long (max 100 characters)"

        if error:
            return (
                render_template(
                    "switch.html",
                    slug=slug,
                    provider=provider_info,
                    plans=plans,
                    selected_plan_id=plan_id,
                    error=error,
                    form_data=form_data,
                ),
                400,
            )

        # Record submission
        submissions_path = target_data_dir / "portal_submissions.jsonl"
        with _file_lock:
            existing_count = 0
            if submissions_path.is_file():
                for line in submissions_path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        existing_count += 1

            sub_id = f"sub-{existing_count + 1:04d}"
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            record = {
                "id": sub_id,
                "received_at": now_iso,
                "provider": slug,
                "plan_id": plan_id,
                "account_holder": account_holder,
                "account_number": account_number,
                "contact_email": contact_email,
            }

            with open(submissions_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")

        plan_name = plans_by_id[plan_id]["name"]
        return (
            render_template(
                "confirmation.html",
                submission_id=sub_id,
                plan_name=plan_name,
            ),
            200,
        )

    @app.route("/submissions", methods=["GET"])
    def get_submissions():
        submissions_path = target_data_dir / "portal_submissions.jsonl"
        subs = []
        if submissions_path.is_file():
            for line in submissions_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    subs.append(json.loads(line))
        return jsonify({"submissions": subs})

    return app
