"""Core pipeline orchestration for Renewal Auditor."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from agent.config import Config
from agent.constants import LLM_MAX_RETRIES
from agent.context import RunContext
from agent.errors import (
    BrowserBlocked,
    BrowserError,
    DataError,
    LLMOutputError,
    Quarantine,
)
from agent.executor import ToolRegistry, execute_tool
from agent.llm import LLMClient, get_llm
from agent.models import (
    Comparison,
    DocumentText,
    ExtractedRenewal,
    Proposal,
    RunResult,
    ValidatedRenewal,
)
from agent.profile import load_profile
from agent.states import State, assert_transition
from agent.tools import build_registry
from agent.tools.browser import BrowserDriver, PlaywrightBrowser
from agent.tools.catalog import find_current_plan, load_catalog
from agent.trace import TraceWriter, new_run_id
from agent.validation import validate_extracted


def compute_comparison(validated: ValidatedRenewal) -> Comparison:
    """Compute pricing differential and percentage change."""
    diff = validated.new_price_cents - validated.current_price_cents
    pct = round(diff * 10000 / validated.current_price_cents) / 100
    is_inc = diff > 0
    return Comparison(
        current_price_cents=validated.current_price_cents,
        new_price_cents=validated.new_price_cents,
        difference_cents=diff,
        percent_change=pct,
        is_increase=is_inc,
    )


def _call_model(
    ctx: RunContext,
    llm: LLMClient,
    purpose: str,
    arg: Any,
    doc_sha: str = "",
    doc_len: int = 0,
    candidates: list | None = None,
) -> Any:
    """Execute LLM call with bounded retries and sanitized trace logging."""
    for attempt in range(1, LLM_MAX_RETRIES + 1):
        if purpose == "extract":
            args = {
                "purpose": purpose,
                "attempt": attempt,
                "input_sha256": doc_sha,
                "input_length": doc_len,
            }
        else:
            args = {
                "purpose": purpose,
                "attempt": attempt,
                "input": "validated fields only",
            }

        try:
            if purpose == "extract":
                raw_res = llm.extract(arg)
                parsed = ExtractedRenewal(**raw_res)
                non_null_fields = [k for k, v in raw_res.items() if v is not None]
                res_summary = "fields: " + ", ".join(non_null_fields)
                ctx.trace.write_event(
                    step=ctx.step,
                    state=ctx.state,
                    event="llm_call",
                    tool=None,
                    args=args,
                    result_summary=res_summary,
                    policy="n/a",
                    reason="ok",
                )
                return raw_res

            elif purpose == "explain":
                val_ren, comp = arg
                raw_res = llm.explain(val_ren, comp)
                if not (isinstance(raw_res, str) and 0 < len(raw_res) <= 300):
                    raise ValueError("explain output invalid")
                ctx.trace.write_event(
                    step=ctx.step,
                    state=ctx.state,
                    event="llm_call",
                    tool=None,
                    args=args,
                    result_summary=raw_res,
                    policy="n/a",
                    reason="ok",
                )
                return raw_res

            elif purpose == "choose_plan":
                val_ren, cands, curr_p = arg
                raw_res = llm.choose_plan(val_ren, cands, curr_p)
                candidate_ids = [c.id for c in cands]
                if raw_res is not None and raw_res not in candidate_ids:
                    raise ValueError("chosen plan id is not a valid candidate")
                res_summary = f"plan_id={raw_res}" if raw_res else "no plan"
                ctx.trace.write_event(
                    step=ctx.step,
                    state=ctx.state,
                    event="llm_call",
                    tool=None,
                    args=args,
                    result_summary=res_summary,
                    policy="n/a",
                    reason="ok",
                )
                return raw_res

        except (ValueError, TypeError):
            ctx.trace.write_event(
                step=ctx.step,
                state=ctx.state,
                event="llm_call",
                tool=None,
                args=args,
                result_summary="",
                policy="n/a",
                reason="output rejected",
            )
            if attempt < LLM_MAX_RETRIES:
                retry_args = {"purpose": purpose, "attempt": attempt}
                ctx.trace.write_event(
                    step=ctx.step,
                    state=ctx.state,
                    event="retry",
                    tool=None,
                    args=retry_args,
                    policy="n/a",
                    reason="output rejected, retrying",
                )
            else:
                raise LLMOutputError(f"{purpose} output rejected after {LLM_MAX_RETRIES} attempts")


def run_document(
    config: Config,
    path: str | Path,
    llm: LLMClient | None = None,
    registry: ToolRegistry | None = None,
    run_id: str | None = None,
    stage: str = "analysis",
    browser: BrowserDriver | None = None,
) -> RunResult:
    """Run audit pipeline on a single renewal document with stage gating."""
    if stage not in ("analysis", "prepare"):
        raise ValueError("stage must be analysis or prepare")

    active_llm = get_llm(config) if llm is None else llm
    active_run_id = new_run_id() if run_id is None else run_id

    trace_writer = TraceWriter(config.trace_dir, active_run_id, config.secret_values())
    ctx = RunContext(
        run_id=active_run_id,
        config=config,
        trace=trace_writer,
        state=State.DETECT.value,
        step=0,
    )

    active_browser = browser
    if stage == "prepare" and active_browser is None:
        def _on_browser_retry(action: str, attempt: int) -> None:
            ctx.trace.write_event(
                step=ctx.step,
                state=ctx.state,
                event="retry",
                tool=None,
                args={"purpose": f"browser_{action}", "attempt": attempt},
                result_summary="",
                policy="n/a",
                reason="transient browser error, retrying",
            )

        artifacts_dir = config.trace_dir / f"{active_run_id}.artifacts"
        active_browser = PlaywrightBrowser(
            config,
            artifacts_dir,
            on_retry=_on_browser_retry,
        )

    if registry is None:
        active_reg = build_registry(config, browser=active_browser)
    else:
        active_reg = registry

    def move(new_state: State, reason: str, extra_args: dict[str, Any] | None = None) -> None:
        old_state_str = ctx.state
        assert_transition(old_state_str, new_state)
        ctx.state = new_state.value
        args = {"from": old_state_str, "to": new_state.value}
        if extra_args:
            args.update(extra_args)
        ctx.trace.write_event(
            step=ctx.step,
            state=new_state.value,
            event="state_change",
            tool=None,
            args=args,
            result_summary="",
            policy="n/a",
            reason=reason,
        )

    file_name = Path(path).name
    ctx.trace.write_event(
        step=0,
        state=State.DETECT.value,
        event="run_started",
        tool=None,
        args={"file_name": file_name, "mock_mode": config.mock_mode},
        result_summary="",
        policy="n/a",
        reason="run started",
    )

    doc_text: DocumentText | None = None
    try:
        # Step 1: DETECT
        inbox_resolved = config.inbox_dir.resolve()
        path_resolved = Path(path).resolve()
        try:
            rel = path_resolved.relative_to(inbox_resolved)
            tool_path = rel.as_posix()
        except ValueError:
            tool_path = str(path_resolved)

        doc_text = execute_tool(ctx, "read_document", {"path": tool_path}, active_reg)
        move(State.EXTRACT, "document read and type-checked")

        # Step 2: EXTRACT
        raw_dict = _call_model(
            ctx,
            active_llm,
            "extract",
            doc_text.text,
            doc_sha=doc_text.sha256,
            doc_len=doc_text.length,
        )
        extracted = ExtractedRenewal(**raw_dict)
        move(State.VALIDATE, "fields extracted")

        # Step 3: VALIDATE
        catalog = load_catalog(config.data_dir)

        def history_lookup(slug: str):
            return execute_tool(ctx, "query_history", {"provider": slug}, active_reg)

        validated = validate_extracted(extracted, doc_text.text, catalog, history_lookup)

        # IMMEDIATELY discard raw text
        doc_text = None

        move(State.COMPARE, "fields validated", {"validated": validated.model_dump()})

        # Step 4: COMPARE
        comparison = compute_comparison(validated)
        if not comparison.is_increase:
            move(State.DONE, "no price increase")
            outcome = "NO_ACTION_NEEDED"
            reason = "no price increase"
            proposal = None
            finish_reason = reason
            form_filled: list[str] = []
            screenshots: list[str] = []
        else:
            explanation = _call_model(ctx, active_llm, "explain", (validated, comparison))
            move(State.SEARCH, "price increase detected", {"comparison": comparison.model_dump()})

            # Step 5: SEARCH
            alternatives = execute_tool(
                ctx,
                "search_alternatives",
                {
                    "provider": validated.provider_slug,
                    "max_price_cents": validated.new_price_cents,
                    "period": validated.period,
                },
                active_reg,
            )

            if not alternatives:
                move(State.DONE, "no cheaper plan available")
                outcome = "NO_ACTION_NEEDED"
                reason = "no cheaper plan available"
                proposal = None
                finish_reason = reason
                form_filled = []
                screenshots = []
            else:
                current_plan = find_current_plan(catalog, validated.provider_slug, validated.plan)
                chosen_plan_id = _call_model(
                    ctx,
                    active_llm,
                    "choose_plan",
                    (validated, alternatives, current_plan),
                )

                if chosen_plan_id is None:
                    move(State.DONE, "no suitable cheaper plan")
                    outcome = "NO_ACTION_NEEDED"
                    reason = "no suitable cheaper plan"
                    proposal = None
                    finish_reason = reason
                    form_filled = []
                    screenshots = []
                else:
                    chosen_plan = next(p for p in alternatives if p.id == chosen_plan_id)
                    saving_cents = validated.new_price_cents - chosen_plan.price_cents
                    unit = "month" if chosen_plan.period == "monthly" else "year"
                    price_str = f"USD {chosen_plan.price_cents / 100:.2f}"
                    saving_str = f"USD {saving_cents / 100:.2f}"
                    summary = (
                        f"{explanation} Switching to {chosen_plan.name} ({price_str} per {unit}) "
                        f"saves {saving_str} per {unit} compared with the new price."
                    )
                    proposal = Proposal(
                        plan_id=chosen_plan.id,
                        plan_name=chosen_plan.name,
                        price_cents=chosen_plan.price_cents,
                        period=chosen_plan.period,
                        saving_vs_new_cents=saving_cents,
                        summary=summary,
                    )
                    move(State.PREPARE, "cheaper plan selected", {"plan_id": chosen_plan.id})

                    if stage == "analysis":
                        outcome = None
                        reason = "ready for the browser step"
                        finish_reason = "stopped before the browser step"
                        form_filled = []
                        screenshots = []
                    else:
                        # stage == "prepare"
                        profile = load_profile(config.data_dir)
                        slug_quoted = quote(validated.provider_slug)
                        plan_quoted = quote(chosen_plan.id)
                        switch_url = f"{config.portal_url}/provider/{slug_quoted}/switch?plan={plan_quoted}"

                        open_info = execute_tool(ctx, "browser_open", {"url": switch_url}, active_reg)

                        fill_payload = {
                            "plan_id": chosen_plan.id,
                            "account_holder": profile.account_holder,
                            "account_number": validated.customer_account,
                            "contact_email": profile.contact_email,
                        }
                        fill_res = execute_tool(ctx, "browser_fill", {"fields": fill_payload}, active_reg)

                        if fill_res.get("values") != fill_payload:
                            raise BrowserError("field value mismatch")

                        outcome = None
                        reason = "form pre-filled; not submitted"
                        finish_reason = "form pre-filled; stopped before the approval step"
                        form_filled = fill_res.get("filled", [])
                        screenshots = [
                            open_info.get("screenshot", ""),
                            fill_res.get("screenshot", ""),
                        ]

        # Step 6: Finish
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="run_finished",
            tool=None,
            args={
                "final_state": ctx.state,
                "outcome": outcome,
                "reason_code": None,
            },
            result_summary="",
            policy="n/a",
            reason=finish_reason,
        )
        return RunResult(
            run_id=active_run_id,
            final_state=ctx.state,
            outcome=outcome,
            reason_code=None,
            reason=reason,
            proposal=proposal,
            trace_path=str(ctx.trace.file_path),
            form_filled=form_filled,
            screenshots=screenshots,
        )

    except Quarantine as q:
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="quarantined",
            tool=None,
            args={"code": q.code},
            result_summary="",
            policy="n/a",
            reason=q.message,
        )
        move(State.QUARANTINED, q.message)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="run_finished",
            tool=None,
            args={
                "final_state": ctx.state,
                "outcome": "QUARANTINED",
                "reason_code": q.code,
            },
            result_summary="",
            policy="n/a",
            reason=q.message,
        )
        return RunResult(
            run_id=active_run_id,
            final_state=ctx.state,
            outcome="QUARANTINED",
            reason_code=q.code,
            reason=q.message,
            proposal=None,
            trace_path=str(ctx.trace.file_path),
        )

    except DataError as de:
        reason_code = "DATA_ERROR"
        reason_msg = str(de)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="error",
            tool=None,
            args={"type": type(de).__name__},
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        move(State.FAILED, reason_msg)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="run_finished",
            tool=None,
            args={
                "final_state": ctx.state,
                "outcome": "FAILED",
                "reason_code": reason_code,
            },
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        return RunResult(
            run_id=active_run_id,
            final_state=ctx.state,
            outcome="FAILED",
            reason_code=reason_code,
            reason=reason_msg,
            proposal=None,
            trace_path=str(ctx.trace.file_path),
        )

    except BrowserBlocked as bb:
        reason_code = "BROWSER_BLOCKED"
        reason_msg = f"browser blocked: {bb.code}"
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="error",
            tool=None,
            args={"type": type(bb).__name__},
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        move(State.FAILED, reason_msg)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="run_finished",
            tool=None,
            args={
                "final_state": ctx.state,
                "outcome": "FAILED",
                "reason_code": reason_code,
            },
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        return RunResult(
            run_id=active_run_id,
            final_state=ctx.state,
            outcome="FAILED",
            reason_code=reason_code,
            reason=reason_msg,
            proposal=None,
            trace_path=str(ctx.trace.file_path),
        )

    except BrowserError as be:
        reason_code = "BROWSER_ERROR"
        reason_msg = str(be)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="error",
            tool=None,
            args={"type": type(be).__name__},
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        move(State.FAILED, reason_msg)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="run_finished",
            tool=None,
            args={
                "final_state": ctx.state,
                "outcome": "FAILED",
                "reason_code": reason_code,
            },
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        return RunResult(
            run_id=active_run_id,
            final_state=ctx.state,
            outcome="FAILED",
            reason_code=reason_code,
            reason=reason_msg,
            proposal=None,
            trace_path=str(ctx.trace.file_path),
        )

    except LLMOutputError as le:
        reason_code = "LLM_OUTPUT_INVALID"
        reason_msg = str(le)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="error",
            tool=None,
            args={"type": type(le).__name__},
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        move(State.FAILED, reason_msg)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="run_finished",
            tool=None,
            args={
                "final_state": ctx.state,
                "outcome": "FAILED",
                "reason_code": reason_code,
            },
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        return RunResult(
            run_id=active_run_id,
            final_state=ctx.state,
            outcome="FAILED",
            reason_code=reason_code,
            reason=reason_msg,
            proposal=None,
            trace_path=str(ctx.trace.file_path),
        )

    except Exception as ex:
        reason_code = "UNEXPECTED_ERROR"
        reason_msg = f"unexpected error: {type(ex).__name__}"
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="error",
            tool=None,
            args={"type": type(ex).__name__},
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        move(State.FAILED, reason_msg)
        ctx.trace.write_event(
            step=ctx.step,
            state=ctx.state,
            event="run_finished",
            tool=None,
            args={
                "final_state": ctx.state,
                "outcome": "FAILED",
                "reason_code": reason_code,
            },
            result_summary="",
            policy="n/a",
            reason=reason_msg,
        )
        return RunResult(
            run_id=active_run_id,
            final_state=ctx.state,
            outcome="FAILED",
            reason_code=reason_code,
            reason=reason_msg,
            proposal=None,
            trace_path=str(ctx.trace.file_path),
        )

    finally:
        if active_browser is not None:
            active_browser.close()
