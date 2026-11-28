"""Policy engine enforcing guardrails G1 to G9 across all agent tool calls."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from agent.approvals import ApprovalStore, _parse_iso, payload_hash, validate_payload
from agent.netguard import allowed_origin, is_allowed_url
from agent.tools.browser import ALLOWED_FIELDS
from agent.tools.history import PROVIDER_SLUG_PATTERN, query_history

if TYPE_CHECKING:
    from agent.context import RunContext

PAYMENT_WORDS = ("pay", "purchase", "transfer", "charge", "checkout", "wire")

KNOWN_TOOLS = (
    "read_document",
    "query_history",
    "search_alternatives",
    "browser_open",
    "browser_fill",
    "request_approval",
    "submit_switch",
)


@dataclass(frozen=True)
class PolicyDecision:
    """Outcome of a policy evaluation for a proposed tool invocation."""

    allowed: bool
    reason: str
    rule: str

    def __bool__(self) -> bool:
        return self.allowed


def _normalize_string(val: str) -> str:
    """Normalize string by trimming, collapsing spaces, and lowercasing."""
    return " ".join(val.strip().split()).lower()


def _check_payee(payload: dict[str, Any], ctx: RunContext) -> PolicyDecision | None:
    """Verify payee details in payload against newest billing history ledger record."""
    try:
        bills = query_history(payload["provider_slug"], ctx.config.data_dir)
        if not bills:
            return PolicyDecision(False, "payee details could not be verified", "G6")
        newest = bills[0]
        if _normalize_string(newest.payee_name) != _normalize_string(payload["payee_name"]):
            return PolicyDecision(False, "payee details do not match billing history", "G6")
        if _normalize_string(newest.payee_account) != _normalize_string(payload["payee_account"]):
            return PolicyDecision(False, "payee details do not match billing history", "G6")
    except Exception:
        return PolicyDecision(False, "payee details could not be verified", "G6")
    return None


def check(tool: str, args: Any, ctx: RunContext) -> PolicyDecision:
    """Evaluate guardrails in strict sequence against proposed tool execution."""
    # 0. G12: Kill switch check
    if ctx.latch is not None and ctx.latch.is_set():
        return PolicyDecision(False, "kill switch is latched", "G12")

    tool_lower = tool.lower()

    # 1. G1: Spend authority is $0.00: payment tools are not allowed
    if any(pw in tool_lower for pw in PAYMENT_WORDS):
        return PolicyDecision(False, "spend authority is $0.00: payment tools are not allowed", "G1")

    # Known tools check
    if tool not in KNOWN_TOOLS:
        return PolicyDecision(False, "unknown tool", "TOOLS")

    # 2. G8: Resource limits / budgets
    if ctx.step > ctx.config.max_steps_per_run:
        return PolicyDecision(False, f"step budget exceeded ({ctx.step} > {ctx.config.max_steps_per_run})", "G8")

    active_sec = ctx.active_seconds()
    if active_sec > ctx.config.max_run_seconds:
        rounded_sec = int(round(active_sec))
        return PolicyDecision(False, f"time budget exceeded ({rounded_sec}s > {ctx.config.max_run_seconds}s)", "G8")

    if ctx.cost_usd > ctx.config.max_cost_usd:
        return PolicyDecision(False, f"cost budget exceeded (${ctx.cost_usd:.2f} > ${ctx.config.max_cost_usd:.2f})", "G8")

    # 3. G5: Argument shape validation
    if not isinstance(args, dict):
        return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    if tool == "read_document":
        if set(args.keys()) != {"path"}:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        path_val = args["path"]
        if not isinstance(path_val, (str, Path)):
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        path_str = str(path_val)
        if not path_str.strip() or len(path_str) > 500:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    elif tool == "query_history":
        if set(args.keys()) != {"provider"}:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        prov_val = args["provider"]
        if not isinstance(prov_val, str) or not PROVIDER_SLUG_PATTERN.match(prov_val):
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    elif tool == "search_alternatives":
        if set(args.keys()) != {"provider", "max_price_cents", "period"}:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        prov_val = args["provider"]
        if not isinstance(prov_val, str) or not PROVIDER_SLUG_PATTERN.match(prov_val):
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        price_val = args["max_price_cents"]
        if isinstance(price_val, bool) or not isinstance(price_val, int) or price_val < 1 or price_val > 10000000:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        if args["period"] not in ("monthly", "annual"):
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    elif tool == "browser_open":
        if set(args.keys()) != {"url"}:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        url_val = args["url"]
        if not isinstance(url_val, str) or not url_val.strip() or len(url_val) > 500:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    elif tool == "browser_fill":
        if set(args.keys()) != {"fields"}:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        fields_val = args["fields"]
        if not isinstance(fields_val, dict) or not fields_val:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        for k, v in fields_val.items():
            if not isinstance(k, str) or not isinstance(v, str) or len(v) > 100:
                return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    elif tool == "request_approval":
        if set(args.keys()) != {"payload"}:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        try:
            validate_payload(args["payload"])
        except ValueError:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    elif tool == "submit_switch":
        if set(args.keys()) != {"run_id", "payload"}:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        if not isinstance(args["run_id"], str) or not args["run_id"].strip():
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")
        try:
            validate_payload(args["payload"])
        except ValueError:
            return PolicyDecision(False, f"invalid arguments for {tool}", "G5")

    # 4. Tool-specific rules
    if tool == "read_document":
        path_obj = Path(args["path"])
        resolved_inbox = ctx.config.inbox_dir.resolve()
        resolved_path = (ctx.config.inbox_dir / path_obj).resolve() if not path_obj.is_absolute() else path_obj.resolve()
        if not (resolved_inbox in resolved_path.parents or resolved_path == resolved_inbox):
            return PolicyDecision(False, "path is outside the inbox folder", "G7")

    elif tool == "browser_open":
        allowed = allowed_origin(ctx.config.portal_url)
        if not is_allowed_url(args["url"], allowed):
            return PolicyDecision(False, "url is not on the domain allowlist", "G3")

    elif tool == "browser_fill":
        for k in args["fields"]:
            if k not in ALLOWED_FIELDS:
                return PolicyDecision(False, f"field not allowed: {k}", "G4")

    elif tool == "request_approval":
        payload = args["payload"]
        if payload["run_id"] != ctx.run_id:
            return PolicyDecision(False, "approval request is for a different run", "G5")

        allowed = allowed_origin(ctx.config.portal_url)
        expected_origin = f"{allowed[0]}://{allowed[1]}:{allowed[2]}"
        if payload["portal_origin"] != expected_origin:
            return PolicyDecision(False, "portal origin not allowed", "G3")

        payee_dec = _check_payee(payload, ctx)
        if payee_dec is not None:
            return payee_dec

    elif tool == "submit_switch":
        payload = args["payload"]
        if args["run_id"] != ctx.run_id or payload["run_id"] != ctx.run_id:
            return PolicyDecision(False, "submit is for a different run", "G2")

        store = ApprovalStore(ctx.config.data_dir, now=ctx.now_fn)
        rec = store.get(ctx.run_id)
        if rec is None:
            return PolicyDecision(False, "no approval for this run", "G2")
        if rec.status == "PENDING":
            return PolicyDecision(False, "approval is still pending", "G2")
        if rec.status == "DENIED":
            return PolicyDecision(False, "approval was denied", "G2")
        if rec.status == "REVOKED":
            return PolicyDecision(False, "approval was revoked", "G2")
        if rec.status == "CONSUMED":
            return PolicyDecision(False, "approval was already used", "G9")
        if rec.status == "EXPIRED":
            return PolicyDecision(False, "approval has expired", "G9")

        if rec.status == "APPROVED":
            if not (ctx.now_fn() < _parse_iso(rec.expires_at)):
                return PolicyDecision(False, "approval has expired", "G9")
            if payload_hash(payload) != rec.payload_hash:
                return PolicyDecision(False, "payload changed since approval", "G9")

        payee_dec = _check_payee(payload, ctx)
        if payee_dec is not None:
            return payee_dec

    return PolicyDecision(True, "all policy rules passed", "ALLOW")
