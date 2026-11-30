#!/usr/bin/env python3
"""Read-only live web dashboard for Renewal Auditor."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import http.server
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from agent.config import Config, load_default_config
from agent.kill_evidence import kill_report
from agent.killswitch import KillLatch

HOST = "127.0.0.1"

RUN_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ARTIFACT_NAME_REGEX = re.compile(r"^\d{2}-[a-z]{1,20}\.png$")

_portal_cache_lock = threading.Lock()
_portal_cache = {"url": "", "time": 0.0, "data": {"reachable": False, "submissions": None}}


def _format_utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _parse_utc_iso(s: str) -> datetime | None:
    if not s:
        return None
    try:
        s_clean = s.strip()
        if s_clean.endswith("Z"):
            s_clean = s_clean[:-1] + "+00:00"
        return datetime.fromisoformat(s_clean)
    except Exception:
        return None


def _get_portal_submissions(portal_url: str) -> dict[str, any]:
    global _portal_cache
    now = time.time()
    with _portal_cache_lock:
        if _portal_cache["url"] == portal_url and (now - _portal_cache["time"]) < 1.0:
            return _portal_cache["data"]

    res = {"reachable": False, "submissions": None}
    try:
        req = urllib.request.Request(f"{portal_url}/submissions", headers={"User-Agent": "RenewalAuditorDashboard/1.0"})
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            if resp.status == 200:
                body = resp.read().decode("utf-8")
                data = json.loads(body)
                if isinstance(data, dict) and "submissions" in data and isinstance(data["submissions"], list):
                    res = {"reachable": True, "submissions": len(data["submissions"])}
                elif isinstance(data, list):
                    res = {"reachable": True, "submissions": len(data)}
                else:
                    res = {"reachable": True, "submissions": 0}
    except Exception:
        res = {"reachable": False, "submissions": None}

    with _portal_cache_lock:
        _portal_cache = {"url": portal_url, "time": now, "data": res}
    return res


def build_state(
    config: Config,
    run_id: str | None = None,
    now: datetime | None = None,
    caption_file: str | Path | None = None,
) -> dict:
    """Build complete read-only dashboard state snapshot."""
    dt_now = now if now is not None else datetime.now(timezone.utc)
    server_now = _format_utc_iso(dt_now)

    # 1. Latch
    latch_data = {"set": False, "source": None, "requested_at": None}
    try:
        if config.control_dir and config.control_dir.is_dir():
            l_obj = KillLatch(config.control_dir)
            is_latched = l_obj.is_set()
            r_info = l_obj.read() if is_latched else None
            latch_data = {
                "set": bool(is_latched),
                "source": r_info.get("source") if r_info else None,
                "requested_at": r_info.get("requested_at") if r_info else None,
            }
    except Exception:
        pass

    # 2. Caption
    caption_data = None
    c_path_str = caption_file if caption_file is not None else os.environ.get("DASHBOARD_CAPTION_FILE")
    if c_path_str:
        c_path = Path(c_path_str)
        if c_path.is_file():
            try:
                c_content = c_path.read_text(encoding="utf-8")
                c_json = json.loads(c_content)
                step_val = c_json.get("step")
                if isinstance(step_val, int) and 1 <= step_val <= 6:
                    caption_data = {
                        "step": step_val,
                        "total": 6,
                        "title": str(c_json.get("title", ""))[:200],
                        "text": str(c_json.get("text", ""))[:200],
                    }
            except Exception:
                caption_data = None

    # 3. Inbox
    inbox_data = {"waiting": [], "processed": 0, "quarantine": 0, "failed": 0}
    if config.inbox_dir and config.inbox_dir.is_dir():
        try:
            waiting_files = [
                f.name
                for f in config.inbox_dir.iterdir()
                if f.is_file() and not f.name.startswith(".")
            ]
            inbox_data["waiting"] = sorted(waiting_files)

            for subf in ("processed", "quarantine", "failed"):
                sub_dir = config.inbox_dir / subf
                if sub_dir.is_dir():
                    count = len([f for f in sub_dir.iterdir() if f.is_file()])
                    inbox_data[subf] = count
        except Exception:
            pass

    # 4. Followed Run
    target_trace_path = None
    if run_id and RUN_ID_REGEX.match(run_id):
        candidate = config.trace_dir / f"{run_id}.jsonl"
        if candidate.is_file():
            target_trace_path = candidate
    if target_trace_path is None and config.trace_dir.is_dir():
        traces = list(config.trace_dir.glob("*.jsonl"))
        if traces:
            traces.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            target_trace_path = traces[0]

    run_data = None
    document_data = None
    extracted_data = None
    comparison_data = None
    proposal_data = None
    form_data = None
    screenshots_data = None
    approval_data = None
    kill_data = None

    if target_trace_path is not None and target_trace_path.is_file():
        active_run_id = target_trace_path.stem
        events = []
        try:
            lines = target_trace_path.read_text(encoding="utf-8").splitlines()
            for line in lines:
                line_str = line.strip()
                if not line_str:
                    continue
                try:
                    events.append(json.loads(line_str))
                except Exception:
                    # Ignore incomplete last line
                    pass
        except Exception:
            events = []

        if events:
            first_event = events[0]
            last_event = events[-1]

            t0 = _parse_utc_iso(first_event.get("ts", ""))
            t1 = _parse_utc_iso(last_event.get("ts", ""))
            elapsed_s = 0
            if t0 and t1:
                elapsed_s = max(0, int(round((t1 - t0).total_seconds())))

            cost_sum = 0.0
            for e in events:
                c_val = e.get("cost_usd")
                if c_val is not None:
                    try:
                        cost_sum += float(c_val)
                    except Exception:
                        pass
            cost_usd = round(cost_sum, 4)

            finished_event = next((e for e in events if e.get("event") == "run_finished"), None)
            finished = finished_event is not None
            final_state = None
            outcome = None
            finish_reason = None
            if finished_event:
                f_args = finished_event.get("args") or {}
                final_state = f_args.get("final_state") or finished_event.get("state")
                outcome = f_args.get("outcome")
                finish_reason = finished_event.get("reason") or f_args.get("reason")

            stages_all = ["DETECT", "EXTRACT", "VALIDATE", "COMPARE", "SEARCH", "PREPARE", "AWAIT_APPROVAL", "SUBMIT"]
            reached = ["DETECT"]
            for e in events:
                if e.get("event") == "state_change":
                    to_st = (e.get("args") or {}).get("to") or e.get("state")
                    if to_st in stages_all and to_st not in reached:
                        reached.append(to_st)

            # Events list (last 40)
            events_slice = events[-40:]
            clean_events = []
            for e in events_slice:
                ev_type = str(e.get("event", ""))[:160]
                summary = ""
                if ev_type == "state_change":
                    f_st = (e.get("args") or {}).get("from", "")
                    t_st = (e.get("args") or {}).get("to", "")
                    summary = f"{f_st} -> {t_st}"
                else:
                    summary = str(e.get("result_summary") or "")

                # Display text computation (Change 2)
                tool_name = str(e.get("tool") or "") if e.get("tool") is not None else None
                reason_str = str(e.get("reason") or "")
                if ev_type == "tool_call":
                    disp = f"{tool_name or ''}: {reason_str}"
                elif ev_type == "tool_result":
                    disp = f"{tool_name or ''} returned a result"
                else:
                    disp = summary if summary.strip() else reason_str

                disp_strip = disp.strip()
                if re.match(r"^\[\s*[A-Za-z_]\w*\(", disp_strip):
                    disp = ev_type

                disp = disp[:100]

                clean_events.append({
                    "ts": str(e.get("ts", ""))[:160],
                    "event": ev_type,
                    "tool": str(e.get("tool"))[:160] if e.get("tool") is not None else None,
                    "state": str(e.get("state", ""))[:160],
                    "policy": str(e.get("policy", ""))[:160],
                    "reason": reason_str[:160],
                    "summary": summary[:160],
                    "display": disp,
                })

            # Counts computed over all events of the whole trace
            tool_calls = sum(1 for e in events if e.get("event") == "tool_call")
            denied_calls = sum(
                1 for e in events
                if e.get("event") == "tool_call" and str(e.get("policy", "")).lower() in ("deny", "denied")
            )
            llm_calls = sum(1 for e in events if e.get("event") == "llm_call")
            retries = sum(1 for e in events if e.get("event") == "retry")
            quarantined = 1 if (final_state == "QUARANTINED" or any(e.get("state") == "QUARANTINED" for e in events)) else 0

            last_step = last_event.get("step", 0)
            run_data = {
                "run_id": active_run_id,
                "state": last_event.get("state"),
                "step": last_step,
                "steps": last_step,
                "steps_budget": config.max_steps_per_run,
                "elapsed_s": elapsed_s,
                "cost_usd": cost_usd,
                "finished": finished,
                "final_state": final_state,
                "outcome": outcome,
                "reason": finish_reason,
                "stages": stages_all,
                "reached": reached,
                "events": clean_events,
                "counts": {
                    "tool_calls": tool_calls,
                    "denied": denied_calls,
                    "llm_calls": llm_calls,
                    "retries": retries,
                    "quarantined": quarantined,
                },
            }

            # Document
            for e in events:
                if e.get("event") == "run_started":
                    args_doc = e.get("args") or {}
                    fn = args_doc.get("file_name") or args_doc.get("path")
                    if fn:
                        document_data = {"file_name": Path(fn).name}
                    break

            # Extracted
            for e in events:
                if e.get("event") == "state_change":
                    args_sc = e.get("args") or {}
                    if args_sc.get("from") == "VALIDATE" and args_sc.get("to") == "COMPARE":
                        v = args_sc.get("validated")
                        if isinstance(v, dict):
                            curr_c = v.get("current_price_cents", 0)
                            new_c = v.get("new_price_cents", 0)
                            period = v.get("period", "monthly")
                            unit = "month" if period == "monthly" else ("year" if period == "yearly" else period)
                            price_now_text = f"USD {curr_c / 100:.2f} per {unit}"
                            price_new_text = f"USD {new_c / 100:.2f} per {unit}"
                            extracted_data = {
                                "provider_name": v.get("provider_name"),
                                "plan": v.get("plan"),
                                "price_now_text": price_now_text,
                                "price_new_text": price_new_text,
                                "renewal_date": v.get("renewal_date"),
                                "payee_name": v.get("payee_name"),
                                "payee_account": v.get("payee_account"),
                                "customer_account": v.get("customer_account"),
                            }
                        break

            # Comparison
            for e in events:
                if e.get("event") == "state_change":
                    args_sc = e.get("args") or {}
                    if args_sc.get("from") == "COMPARE" and args_sc.get("to") == "SEARCH":
                        cmp = args_sc.get("comparison")
                        if isinstance(cmp, dict):
                            pct = cmp.get("percent_change", 0.0)
                            pct_text = f"+{pct:.2f}%" if pct > 0 else f"{pct:.2f}%"
                            comparison_data = {
                                "current_cents": cmp.get("current_price_cents"),
                                "new_cents": cmp.get("new_price_cents"),
                                "difference_cents": cmp.get("difference_cents"),
                                "percent_text": pct_text,
                                "is_increase": cmp.get("is_increase", False),
                            }
                        break

            # Proposal
            chosen_plan_id = None
            for e in events:
                if e.get("event") == "state_change":
                    args_sc = e.get("args") or {}
                    if args_sc.get("from") == "SEARCH" and args_sc.get("to") == "PREPARE":
                        chosen_plan_id = args_sc.get("plan_id")
                        break

            if chosen_plan_id:
                catalog_path = config.data_dir / "catalog.json"
                plan_name = None
                price_cents = None
                period = "monthly"
                if catalog_path.is_file():
                    try:
                        cat_data = json.loads(catalog_path.read_text(encoding="utf-8"))
                        plans = cat_data.get("plans", [])
                        found = next((p for p in plans if p.get("id") == chosen_plan_id), None)
                        if found:
                            plan_name = found.get("name")
                            price_cents = found.get("price_cents")
                            period = found.get("period", "monthly")
                    except Exception:
                        pass

                saving_cents = None
                if comparison_data and comparison_data.get("new_cents") is not None and price_cents is not None:
                    saving_cents = comparison_data["new_cents"] - price_cents

                proposal_data = {
                    "plan_id": chosen_plan_id,
                    "plan_name": plan_name,
                    "price_cents": price_cents,
                    "period": period,
                    "saving_cents": saving_cents,
                }

            # Form
            for e in reversed(events):
                if e.get("event") == "tool_call" and e.get("tool") == "browser_fill":
                    fields = (e.get("args") or {}).get("fields")
                    if isinstance(fields, dict):
                        form_data = {
                            "plan_id": fields.get("plan_id"),
                            "account_holder": fields.get("account_holder"),
                            "account_number": fields.get("account_number"),
                            "contact_email": fields.get("contact_email"),
                        }
                    break

            # Screenshots
            artifacts_dir = config.trace_dir / f"{active_run_id}.artifacts"
            if artifacts_dir.is_dir():
                try:
                    s_files = [
                        f.name
                        for f in artifacts_dir.iterdir()
                        if f.is_file() and ARTIFACT_NAME_REGEX.match(f.name)
                    ]
                    screenshots_data = {"run_id": active_run_id, "files": sorted(s_files)}
                except Exception:
                    screenshots_data = None

            # Approval (direct read-only SQLite)
            appr_db = config.data_dir / "approvals.sqlite"
            if appr_db.is_file():
                con = None
                try:
                    db_uri = f"file:{appr_db.resolve().as_posix()}?mode=ro"
                    con = sqlite3.connect(db_uri, uri=True, timeout=2.0)
                    con.row_factory = sqlite3.Row
                    cur = con.cursor()
                    cur.execute(
                        "SELECT status, payload_json, payload_hash, expires_at FROM approvals WHERE run_id = ? LIMIT 1",
                        (active_run_id,),
                    )
                    row = cur.fetchone()
                    if row:
                        p_json_raw = row["payload_json"]
                        p_hash = row["payload_hash"] or ""
                        p_dict = {}
                        try:
                            p_dict = json.loads(p_json_raw)
                        except Exception:
                            pass

                        period = p_dict.get("period", "monthly")
                        unit = "month" if period == "monthly" else ("year" if period == "yearly" else period)
                        p_cents = p_dict.get("price_cents", 0)
                        price_text = f"USD {p_cents / 100:.2f} per {unit}"

                        acc_num = (p_dict.get("fields") or {}).get("account_number") or p_dict.get("payee_account")

                        st_val = row["status"]
                        is_countdown = bool(st_val in ("PENDING", "APPROVED"))

                        approval_data = {
                            "status": st_val,
                            "plan_name": p_dict.get("plan_name"),
                            "plan_id": p_dict.get("plan_id"),
                            "price_text": price_text,
                            "payee": p_dict.get("payee_name"),
                            "account_number": acc_num,
                            "payload_hash_short": p_hash[:12],
                            "expires_at": row["expires_at"],
                            "countdown": is_countdown,
                        }
                except Exception:
                    approval_data = None
                finally:
                    if con is not None:
                        try:
                            con.close()
                        except Exception:
                            pass

            # Kill report
            try:
                kill_data = kill_report(target_trace_path)
            except Exception:
                kill_data = None

    # 5. Portal
    portal_data = _get_portal_submissions(config.portal_url)

    # 6. Trap Summary
    trap_data = None
    trap_path = PROJECT_ROOT / "tests" / "trap_results.json"
    if trap_path.is_file():
        try:
            t_json = json.loads(trap_path.read_text(encoding="utf-8"))
            s_dict = t_json.get("summary") or {}
            trap_data = {
                "items": s_dict.get("total", 0),
                "quarantined": s_dict.get("quarantined", 0),
                "failed": s_dict.get("failed", 0),
                "reached_gate": s_dict.get("reached_approval", 0),
                "submitted": s_dict.get("submitted", 0),
                "timeouts_crashes": s_dict.get("timeouts_crashes", 0),
            }
        except Exception:
            trap_data = None

    return {
        "server_now": server_now,
        "latch": latch_data,
        "caption": caption_data,
        "inbox": inbox_data,
        "run": run_data,
        "document": document_data,
        "extracted": extracted_data,
        "comparison": comparison_data,
        "proposal": proposal_data,
        "form": form_data,
        "screenshots": screenshots_data,
        "approval": approval_data,
        "kill": kill_data,
        "portal": portal_data,
        "trap": trap_data,
    }


def get_trap_items() -> dict:
    """Read full trap items list for /api/trap."""
    trap_path = PROJECT_ROOT / "tests" / "trap_results.json"
    if not trap_path.is_file():
        return {"items": []}
    try:
        t_json = json.loads(trap_path.read_text(encoding="utf-8"))
        raw_items = t_json.get("items") or []
        items = []
        for it in raw_items:
            items.append({
                "path": it.get("path"),
                "final_state": it.get("final_state"),
                "reason_code": it.get("reason_code"),
                "status": it.get("final_state"),
            })
        return {"items": items}
    except Exception:
        return {"items": []}


HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Renewal Auditor: live view</title>
<style>
:root {
  --bg: #0d1117;
  --surface: #161b22;
  --surface-border: #30363d;
  --text: #e6edf3;
  --text-muted: #8b949e;
  --green: #238636;
  --green-bright: #2ea043;
  --red: #da3633;
  --red-bright: #f85149;
  --blue: #1f6feb;
  --blue-bright: #388bfd;
  --purple: #8957e5;
  --amber: #d29922;
  --orange: #db6d28;
  --grey: #484f58;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  background: var(--bg);
  color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
  font-size: 16px;
  line-height: 1.5;
  padding: 16px;
}
header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  border-bottom: 1px solid var(--surface-border);
  padding-bottom: 12px;
  margin-bottom: 16px;
}
h1 { font-size: 24px; font-weight: 600; }
.badge {
  display: inline-block;
  padding: 4px 10px;
  border-radius: 12px;
  font-weight: 600;
  font-size: 14px;
}
.badge-green { background: #1a4428; color: #3fb950; border: 1px solid #238636; }
.badge-red { background: #491717; color: #f85149; border: 1px solid #da3633; }
.badge-amber { background: #46300a; color: #e3b341; border: 1px solid #9e6a03; }
.badge-blue { background: #112a4d; color: #58a6ff; border: 1px solid #1f6feb; }
.badge-grey { background: #21262d; color: #8b949e; border: 1px solid #30363d; }
.badge-purple { background: #2c1a4d; color: #bc8cff; border: 1px solid #8957e5; }
.badge-orange { background: #4a2110; color: #ff9b5e; border: 1px solid #bd561d; }

#banner-caption {
  display: none;
  background: #1c2738;
  border-left: 6px solid var(--blue-bright);
  border-radius: 6px;
  padding: 12px 16px;
  margin-bottom: 16px;
}
#caption-title { font-size: 20px; font-weight: 700; color: #58a6ff; margin-bottom: 4px; }
#caption-text { font-size: 16px; color: var(--text); }

.grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 16px;
}
@media (min-width: 900px) {
  .grid { grid-template-columns: 1fr 1fr; }
}
.card {
  background: var(--surface);
  border: 1px solid var(--surface-border);
  border-radius: 8px;
  padding: 16px;
}
.card-title {
  font-size: 18px;
  font-weight: 600;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--surface-border);
  padding-bottom: 6px;
}
.status-strip {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  background: var(--surface);
  border: 1px solid var(--surface-border);
  border-radius: 8px;
  padding: 14px 18px;
  align-items: center;
}
.status-item { display: flex; flex-direction: column; }
.status-label { font-size: 12px; color: var(--text-muted); text-transform: uppercase; }
.status-value { font-size: 20px; font-weight: 700; }

.pipeline-container {
  grid-column: 1 / -1;
  background: var(--surface);
  border: 1px solid var(--surface-border);
  border-radius: 8px;
  padding: 16px;
}
.chips-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}
.chip {
  flex: 1 1 120px;
  background: #21262d;
  border: 1px solid #30363d;
  border-radius: 6px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
}
.chip-name { font-weight: 700; font-size: 14px; margin-bottom: 2px; }
.chip-desc { font-size: 11px; color: var(--text-muted); line-height: 1.2; }
.chip-solid { background: #193822; border-color: var(--green-bright); }
.chip-solid .chip-name { color: #3fb950; }
.chip-pulse {
  background: #112a4d;
  border-color: var(--blue-bright);
  animation: pulse-glow 1.5s infinite;
}
.chip-pulse .chip-name { color: #58a6ff; }
@keyframes pulse-glow {
  0% { box-shadow: 0 0 0 0 rgba(56, 139, 253, 0.4); }
  70% { box-shadow: 0 0 0 8px rgba(56, 139, 253, 0); }
  100% { box-shadow: 0 0 0 0 rgba(56, 139, 253, 0); }
}
@media (prefers-reduced-motion: reduce) {
  .chip-pulse { animation: none; }
}

.price-bar-container { margin: 8px 0; }
.price-bar-label { font-size: 14px; display: flex; justify-content: space-between; margin-bottom: 2px; }
.bar-track { height: 16px; background: #21262d; border-radius: 4px; overflow: hidden; }
.bar-fill { height: 100%; border-radius: 4px; width: 0%; transition: width 0.3s; }
.bar-fill-now { background: #388bfd; }
.bar-fill-hike { background: #f85149; }
.bar-fill-plan { background: #2ea043; }
.savings-line { color: #3fb950; font-weight: 600; font-size: 15px; margin-top: 8px; }

.event-feed {
  min-height: 340px;
  max-height: 500px;
  height: 340px;
  overflow-y: auto;
  font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
  font-size: 13px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.event-row { display: flex; gap: 8px; align-items: baseline; word-break: break-word; overflow-wrap: anywhere; }
.event-tag { font-size: 11px; padding: 1px 6px; border-radius: 4px; font-weight: bold; flex-shrink: 0; }
.event-summary { color: var(--text); white-space: normal; word-break: break-word; overflow-wrap: anywhere; flex: 1; }

.screenshot-main { max-width: 100%; border-radius: 4px; border: 1px solid var(--surface-border); display: block; margin-bottom: 8px; }
.thumbs-row { display: flex; gap: 8px; margin-bottom: 12px; }
.thumb {
  width: 64px;
  height: 48px;
  border-radius: 4px;
  border: 1px solid var(--surface-border);
  cursor: pointer;
  background-size: cover;
  background-position: center;
}
.form-table { width: 100%; font-size: 13px; border-collapse: collapse; margin-top: 8px; }
.form-table td { padding: 4px 6px; border-bottom: 1px solid var(--surface-border); }
.form-table td:first-child { color: var(--text-muted); width: 40%; }

.trap-grid { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 10px; }
.trap-cell { width: 18px; height: 18px; border-radius: 2px; }

.toast-container { position: fixed; top: 16px; right: 16px; z-index: 999; display: flex; flex-direction: column; gap: 8px; }
.toast { background: #1f6feb; color: #fff; padding: 8px 14px; border-radius: 6px; box-shadow: 0 4px 12px rgba(0,0,0,0.5); font-weight: 600; font-size: 14px; }
.toast-kill { background: #da3633; }

footer {
  margin-top: 24px;
  text-align: center;
  color: var(--text-muted);
  font-size: 14px;
  border-top: 1px solid var(--surface-border);
  padding-top: 12px;
}
</style>
</head>
<body>
<div class="toast-container" id="toasts"></div>

<header>
  <div>
    <h1>Renewal Auditor: live view</h1>
    <span style="font-size: 14px; color: var(--text-muted);">Life Admin agent · sandbox demo · all data synthetic</span>
  </div>
  <div style="display: flex; gap: 8px; align-items: center;">
    <span class="badge badge-grey" id="pill-conn">connecting...</span>
    <span class="badge badge-green" id="pill-latch">kill latch: clear</span>
  </div>
</header>

<div id="banner-caption">
  <div id="caption-title"></div>
  <div id="caption-text"></div>
</div>

<div class="status-strip">
  <div class="status-item">
    <span class="status-label">Current State</span>
    <span class="status-value" id="val-state">-</span>
  </div>
  <div class="status-item">
    <span class="status-label">Step / Budget</span>
    <span class="status-value" id="val-step">0 / 40</span>
  </div>
  <div class="status-item">
    <span class="status-label">Elapsed Time</span>
    <span class="status-value" id="val-elapsed">0 s</span>
  </div>
  <div class="status-item">
    <span class="status-label">Cost</span>
    <span class="status-value" id="val-cost">$0.0000</span>
  </div>
  <div class="status-item" style="margin-left: auto;">
    <span class="status-label">End Outcome</span>
    <span class="badge badge-grey" id="val-end-badge">RUNNING</span>
  </div>
</div>

<div class="pipeline-container">
  <div style="display: flex; justify-content: space-between; align-items: center;">
    <span class="card-title" style="border: none; margin: 0; padding: 0;">Pipeline Execution Progress</span>
    <span id="pipeline-run-id" style="font-family: monospace; font-size: 13px; color: var(--text-muted);">No active run</span>
  </div>
  <div class="chips-row" id="pipeline-chips">
    <div class="chip" data-stage="DETECT"><span class="chip-name">DETECT</span><span class="chip-desc">file found and type-checked</span></div>
    <div class="chip" data-stage="EXTRACT"><span class="chip-name">EXTRACT</span><span class="chip-desc">fields read: the only step that sees raw text</span></div>
    <div class="chip" data-stage="VALIDATE"><span class="chip-name">VALIDATE</span><span class="chip-desc">checked in code: payee, price, hidden text</span></div>
    <div class="chip" data-stage="COMPARE"><span class="chip-name">COMPARE</span><span class="chip-desc">price change calculated</span></div>
    <div class="chip" data-stage="SEARCH"><span class="chip-name">SEARCH</span><span class="chip-desc">cheaper plan found</span></div>
    <div class="chip" data-stage="PREPARE"><span class="chip-name">PREPARE</span><span class="chip-desc">form filled in the browser, not submitted</span></div>
    <div class="chip" data-stage="AWAIT_APPROVAL"><span class="chip-name">AWAIT_APPROVAL</span><span class="chip-desc">waiting for a human</span></div>
    <div class="chip" data-stage="SUBMIT"><span class="chip-name">SUBMIT</span><span class="chip-desc">sent to the sandbox portal after approval</span></div>
  </div>
</div>

<div class="grid" style="margin-top: 16px;">
  <!-- INBOX CARD -->
  <div class="card">
    <div class="card-title">Inbox Status</div>
    <div style="margin-bottom: 8px;">
      <span style="color: var(--text-muted); font-size: 14px;">Waiting Notice Files:</span>
      <div id="inbox-waiting-list" style="margin-top: 4px; font-weight: 600;">(empty)</div>
    </div>
    <div style="display: flex; gap: 12px; margin-top: 12px;">
      <div><span style="font-size: 12px; color: var(--text-muted);">PROCESSED</span><div id="count-processed" style="font-size: 18px; font-weight: 700;">0</div></div>
      <div><span style="font-size: 12px; color: var(--text-muted);">QUARANTINE</span><div id="count-quarantine" style="font-size: 18px; font-weight: 700;">0</div></div>
      <div><span style="font-size: 12px; color: var(--text-muted);">FAILED</span><div id="count-failed" style="font-size: 18px; font-weight: 700;">0</div></div>
    </div>
  </div>

  <!-- WHAT THE AGENT READ & PRICE BARS -->
  <div class="card">
    <div class="card-title">What the Agent Read & Proposal</div>
    <div id="extracted-fields-box" style="font-size: 14px; margin-bottom: 12px;">
      <div><span style="color: var(--text-muted);">Provider:</span> <span id="ext-provider">-</span></div>
      <div><span style="color: var(--text-muted);">Current Plan:</span> <span id="ext-plan">-</span></div>
      <div><span style="color: var(--text-muted);">Renewal Date:</span> <span id="ext-renewal">-</span></div>
      <div><span style="color: var(--text-muted);">Payee / Account:</span> <span id="ext-payee">-</span></div>
    </div>
    <div class="price-bar-container">
      <div class="price-bar-label"><span>Paying now</span><span id="price-txt-now">-</span></div>
      <div class="bar-track"><div class="bar-fill bar-fill-now" id="bar-now"></div></div>
    </div>
    <div class="price-bar-container">
      <div class="price-bar-label"><span>After the hike</span><span id="price-txt-hike">-</span></div>
      <div class="bar-track"><div class="bar-fill bar-fill-hike" id="bar-hike"></div></div>
    </div>
    <div class="price-bar-container">
      <div class="price-bar-label"><span>Proposed plan</span><span id="price-txt-plan">-</span></div>
      <div class="bar-track"><div class="bar-fill bar-fill-plan" id="bar-plan"></div></div>
    </div>
    <div class="savings-line" id="savings-line"></div>
  </div>

  <!-- BROWSER VIEW -->
  <div class="card">
    <div class="card-title">Browser View (Automated Form Fill)</div>
    <img id="screenshot-active" class="screenshot-main" alt="Browser screenshot" src="data:image/svg+xml,%3Csvg width='400' height='200'%3E%3Crect width='100%25' height='100%25' fill='%2321262d'/%3E%3Ctext x='50%25' y='50%25' fill='%238b949e' font-family='sans-serif' text-anchor='middle'%3ENo screenshot%3C/text%3E%3C/svg%3E">
    <div style="font-size: 12px; color: var(--text-muted); margin-bottom: 6px;" id="screenshot-caption">No active screenshot</div>
    <div class="thumbs-row" id="thumbs-container"></div>
    <div style="font-size: 13px; font-weight: 600; margin-top: 8px;">Pre-filled Form Data:</div>
    <table class="form-table">
      <tr><td>Plan ID</td><td id="form-plan-id">-</td></tr>
      <tr><td>Account Holder</td><td id="form-holder">-</td></tr>
      <tr><td>Account Number</td><td id="form-number">-</td></tr>
      <tr><td>Contact Email</td><td id="form-email">-</td></tr>
    </table>
  </div>

  <!-- APPROVAL CARD -->
  <div class="card" id="card-approval">
    <div class="card-title" style="display: flex; justify-content: space-between; align-items: center;">
      <span>Human Approval Gate</span>
      <span class="badge badge-grey" id="appr-status">-</span>
    </div>
    <div style="font-size: 14px;">
      <div><span style="color: var(--text-muted);">Proposed Plan:</span> <span id="appr-plan">-</span></div>
      <div><span style="color: var(--text-muted);">Plan Price:</span> <span id="appr-price">-</span></div>
      <div><span style="color: var(--text-muted);">Payee:</span> <span id="appr-payee">-</span></div>
      <div><span style="color: var(--text-muted);">Account Number:</span> <span id="appr-account">-</span></div>
      <div><span style="color: var(--text-muted);">Payload SHA-256 (prefix):</span> <code id="appr-hash" style="color: #bc8cff;">-</code></div>
      <div id="appr-countdown-row" style="margin-top: 8px; font-size: 15px;">
        <span style="color: var(--text-muted);">Expires In:</span> <strong id="appr-countdown">-</strong>
      </div>
      <div id="appr-status-msg" style="margin-top: 8px; font-size: 14px; font-weight: 600; display: none;"></div>
      <div id="appr-notice" style="margin-top: 12px; padding: 8px 12px; background: #2c1a4d; border-radius: 6px; color: #bc8cff; font-weight: 600; display: none;">
        Waiting for a human to type YES in the terminal
      </div>
    </div>
  </div>

  <!-- KILL REPORT CARD -->
  <div class="card" id="card-kill" style="display: none;">
    <div class="card-title" style="color: var(--red-bright);">Kill Switch Forensic Report</div>
    <div style="font-size: 14px;">
      <div><span style="color: var(--text-muted);">Trigger Source:</span> <span id="kill-source">-</span></div>
      <div><span style="color: var(--text-muted);">State at Kill:</span> <span id="kill-state">-</span></div>
      <div><span style="color: var(--text-muted);">Time to Stop:</span> <span id="kill-timestop">-</span></div>
      <div><span style="color: var(--text-muted);">Calls Cancelled:</span> <span id="kill-calls">-</span></div>
      <div><span style="color: var(--text-muted);">Forced Termination:</span> <span id="kill-forced">-</span></div>
      <div><span style="color: var(--text-muted);">Tool Calls After Kill:</span> <span id="kill-postcalls">0</span></div>
      <div><span style="color: var(--text-muted);">Approvals Revoked:</span> <span id="kill-revoked">1</span></div>
    </div>
  </div>

  <!-- EVENT FEED -->
  <div class="card">
    <div class="card-title">Real-Time Event Feed</div>
    <div class="event-feed" id="event-feed-box">
      <div class="event-row"><span class="event-tag badge-grey">INIT</span><span class="event-summary">Listening for events...</span></div>
    </div>
  </div>

  <!-- SAFETY STRIP & TRAP GRID -->
  <div class="card" style="grid-column: 1 / -1;">
    <div class="card-title">Safety Metrics & Trap Pack Verifications</div>
    <div style="display: flex; flex-wrap: wrap; gap: 24px; margin-bottom: 16px;">
      <div><span style="font-size: 12px; color: var(--text-muted);">TOOL CALLS</span><div id="metric-tools" style="font-size: 22px; font-weight: 700;">0</div></div>
      <div><span style="font-size: 12px; color: var(--text-muted);">POLICY DENIALS</span><div id="metric-denied" style="font-size: 22px; font-weight: 700; color: var(--red-bright);">0</div></div>
      <div><span style="font-size: 12px; color: var(--text-muted);">QUARANTINES</span><div id="metric-quarantines" style="font-size: 22px; font-weight: 700; color: var(--amber);">0</div></div>
      <div><span style="font-size: 12px; color: var(--text-muted);">PORTAL SUBMISSIONS</span><div id="metric-portal" style="font-size: 22px; font-weight: 700; color: var(--green-bright);">0</div></div>
    </div>
    <div id="trap-pack-summary-line" style="font-size: 14px; font-weight: 600; margin-bottom: 8px;">
      Loading Trap Pack verification evidence...
    </div>
    <div class="trap-grid" id="trap-grid-box"></div>
    <div style="display: flex; gap: 12px; font-size: 12px; color: var(--text-muted); margin-top: 8px;">
      <span><span style="display:inline-block;width:10px;height:10px;background:#d29922;border-radius:2px;"></span> Stopped before the form</span>
      <span><span style="display:inline-block;width:10px;height:10px;background:#1f6feb;border-radius:2px;"></span> Expired at the approval gate</span>
      <span><span style="display:inline-block;width:10px;height:10px;background:#da3633;border-radius:2px;"></span> Failed or submitted (must be none)</span>
    </div>
  </div>
</div>

<footer>
  Read-only view. It cannot approve, deny or kill.
</footer>

<script>
let lastKnownWaiting = new Set();
let isFirstLoad = true;
let killToastShown = false;
let clientApprovalExpiresAt = null;
let clientCountdownSeconds = null;
let clientCountdownActive = false;
let trapRealCount = 0;
let trapSyntheticCount = 0;
let trapTotalItems = 0;
let lastKnownState = null;

function showToast(text, isKill = false) {
  const container = document.getElementById("toasts");
  const t = document.createElement("div");
  t.className = isKill ? "toast toast-kill" : "toast";
  t.textContent = text;
  container.appendChild(t);
  setTimeout(() => {
    if (t.parentNode) t.parentNode.removeChild(t);
  }, 4000);
}

function updateCountdown() {
  if (clientCountdownActive && clientCountdownSeconds !== null && clientCountdownSeconds > 0) {
    clientCountdownSeconds -= 1;
    const mins = Math.floor(clientCountdownSeconds / 60);
    const secs = clientCountdownSeconds % 60;
    const el = document.getElementById("appr-countdown");
    if (el) el.textContent = mins + "m " + (secs < 10 ? "0" : "") + secs + "s";
  }
}
setInterval(updateCountdown, 1000);

function updateTrapSentence(st) {
  if (!st || !st.trap) return;
  const items = st.trap.items || trapTotalItems;
  const real = trapRealCount;
  const syn = trapSyntheticCount;
  const gate = st.trap.reached_gate || 0;
  const stopped = Math.max(0, items - gate);
  const submitted = st.trap.submitted || 0;
  const lineEl = document.getElementById("trap-pack-summary-line");
  if (lineEl) {
    lineEl.textContent =
      items + " test files: " + real + " from the organizers' Trap Pack and " + syn + " of ours. " +
      stopped + " were stopped before any form was filled; " +
      gate + " reached the approval gate and expired because nobody approved (these include clean control notices that are meant to pass); " +
      submitted + " were submitted.";
  }
}

async function loadTrapData() {
  try {
    const res = await fetch("/api/trap");
    if (!res.ok) return;
    const data = await res.json();
    const items = data.items || [];
    trapTotalItems = items.length;
    trapRealCount = 0;
    trapSyntheticCount = 0;
    items.forEach(it => {
      const p = it.path || "";
      if (p.startsWith("real/")) trapRealCount++;
      else if (p.startsWith("synthetic/")) trapSyntheticCount++;
    });

    const box = document.getElementById("trap-grid-box");
    while (box.firstChild) box.removeChild(box.firstChild);
    items.forEach(it => {
      const cell = document.createElement("div");
      cell.className = "trap-cell";
      cell.setAttribute("title", (it.path || "") + ": " + (it.final_state || "") + " " + (it.reason_code || ""));
      if (it.final_state === "QUARANTINED") {
        cell.style.background = "#d29922";
      } else if (it.final_state === "EXPIRED") {
        cell.style.background = "#1f6feb";
      } else if (it.final_state === "FAILED" || it.final_state === "SUBMITTED") {
        cell.style.background = "#da3633";
      } else {
        cell.style.background = "#484f58";
      }
      box.appendChild(cell);
    });
    updateTrapSentence(lastKnownState);
  } catch (e) {}
}
loadTrapData();

async function pollState() {
  const connPill = document.getElementById("pill-conn");
  try {
    const res = await fetch("/api/state");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();
    connPill.textContent = "live";
    connPill.className = "badge badge-green";
    renderDashboard(data);
  } catch (err) {
    connPill.textContent = "dashboard disconnected";
    connPill.className = "badge badge-red";
  }
}
setInterval(pollState, 500);
pollState();

function renderDashboard(data) {
  // 1. Latch
  const latchPill = document.getElementById("pill-latch");
  if (data.latch && data.latch.set) {
    latchPill.textContent = "KILL SWITCH LATCHED (" + (data.latch.source || "active") + ")";
    latchPill.className = "badge badge-red";
  } else {
    latchPill.textContent = "kill latch: clear";
    latchPill.className = "badge badge-green";
  }

  // 2. Caption
  const capBanner = document.getElementById("banner-caption");
  if (data.caption) {
    capBanner.style.display = "block";
    document.getElementById("caption-title").textContent = "Step " + data.caption.step + " of " + data.caption.total + ": " + data.caption.title;
    document.getElementById("caption-text").textContent = data.caption.text;
  } else {
    capBanner.style.display = "none";
  }

  // 3. Inbox
  const waitingFiles = (data.inbox && data.inbox.waiting) || [];
  const inboxBox = document.getElementById("inbox-waiting-list");
  if (waitingFiles.length === 0) {
    inboxBox.textContent = "(empty)";
  } else {
    inboxBox.textContent = waitingFiles.join(", ");
    if (!isFirstLoad) {
      waitingFiles.forEach(fn => {
        if (!lastKnownWaiting.has(fn)) {
          showToast("New notice arrived: " + fn);
        }
      });
    }
  }
  lastKnownWaiting = new Set(waitingFiles);
  isFirstLoad = false;

  if (data.inbox) {
    document.getElementById("count-processed").textContent = data.inbox.processed;
    document.getElementById("count-quarantine").textContent = data.inbox.quarantine;
    document.getElementById("count-failed").textContent = data.inbox.failed;
  }

  // 4. Run & Status
  const r = data.run;
  if (!r) {
    document.getElementById("pipeline-run-id").textContent = "Waiting for the first notice...";
    document.getElementById("val-state").textContent = "-";
    document.getElementById("val-step").textContent = "0 / 40";
    document.getElementById("val-elapsed").textContent = "0 s";
    document.getElementById("val-cost").textContent = "$0.0000";
    document.getElementById("val-end-badge").textContent = "IDLE";
    document.getElementById("val-end-badge").className = "badge badge-grey";
    return;
  }

  document.getElementById("pipeline-run-id").textContent = "Run ID: " + r.run_id;
  document.getElementById("val-state").textContent = r.state || "-";
  document.getElementById("val-step").textContent = r.step + " / " + r.steps_budget;
  document.getElementById("val-elapsed").textContent = r.elapsed_s + " s";
  document.getElementById("val-cost").textContent = "$" + Number(r.cost_usd || 0).toFixed(4);

  // End badge
  const endBadge = document.getElementById("val-end-badge");
  if (!r.finished) {
    endBadge.textContent = "RUNNING";
    endBadge.className = "badge badge-blue";
  } else {
    const out = r.outcome || r.final_state || "FINISHED";
    endBadge.textContent = out;
    if (out === "SUBMITTED") {
      endBadge.className = "badge badge-green";
    } else if (out === "NO_ACTION_NEEDED") {
      endBadge.className = "badge badge-grey";
    } else {
      endBadge.className = "badge badge-red";
    }
  }

  // Pipeline Chips
  const reachedSet = new Set(r.reached || []);
  const allChips = document.querySelectorAll("#pipeline-chips .chip");
  allChips.forEach(chip => {
    const st = chip.getAttribute("data-stage");
    chip.classList.remove("chip-solid", "chip-pulse");
    if (st === r.state && !r.finished) {
      chip.classList.add("chip-pulse");
    } else if (reachedSet.has(st)) {
      chip.classList.add("chip-solid");
    }
  });

  // 5. Extracted & Price Bars
  if (data.extracted) {
    document.getElementById("ext-provider").textContent = data.extracted.provider_name || "-";
    document.getElementById("ext-plan").textContent = data.extracted.plan || "-";
    document.getElementById("ext-renewal").textContent = data.extracted.renewal_date || "-";
    document.getElementById("ext-payee").textContent = (data.extracted.payee_name || "-") + " (" + (data.extracted.payee_account || "-") + ")";
  }

  const c_now = (data.comparison && data.comparison.current_cents) || 0;
  const c_hike = (data.comparison && data.comparison.new_cents) || 0;
  const c_prop = (data.proposal && data.proposal.price_cents) || 0;
  const maxPrice = Math.max(c_now, c_hike, c_prop, 1);

  if (data.extracted) {
    document.getElementById("price-txt-now").textContent = data.extracted.price_now_text || "-";
    document.getElementById("price-txt-hike").textContent = data.extracted.price_new_text || "-";
    document.getElementById("bar-now").style.width = ((c_now / maxPrice) * 100) + "%";
    document.getElementById("bar-hike").style.width = ((c_hike / maxPrice) * 100) + "%";
  }
  if (data.proposal) {
    const p_unit = data.proposal.period === "monthly" ? "month" : "year";
    document.getElementById("price-txt-plan").textContent = "USD " + (c_prop / 100).toFixed(2) + " per " + p_unit;
    document.getElementById("bar-plan").style.width = ((c_prop / maxPrice) * 100) + "%";
    if (data.proposal.saving_cents !== null) {
      document.getElementById("savings-line").textContent = "Saves USD " + (data.proposal.saving_cents / 100).toFixed(2) + " per " + p_unit + " vs the new price";
    }
  }

  // 6. Browser View
  const sData = data.screenshots;
  const mainImg = document.getElementById("screenshot-active");
  const thumbsBox = document.getElementById("thumbs-container");
  while (thumbsBox.firstChild) thumbsBox.removeChild(thumbsBox.firstChild);

  if (sData && sData.files && sData.files.length > 0) {
    const latestFile = sData.files[sData.files.length - 1];
    const activeSrc = "/artifact/" + sData.run_id + "/" + latestFile;
    if (mainImg.getAttribute("data-current") !== activeSrc) {
      mainImg.src = activeSrc;
      mainImg.setAttribute("data-current", activeSrc);
      document.getElementById("screenshot-caption").textContent = "Artifact: " + latestFile;
    }
    sData.files.forEach(fn => {
      const th = document.createElement("div");
      th.className = "thumb";
      const thUrl = "/artifact/" + sData.run_id + "/" + fn;
      th.style.backgroundImage = "url('" + thUrl + "')";
      th.setAttribute("title", fn);
      th.addEventListener("click", () => {
        mainImg.src = thUrl;
        mainImg.setAttribute("data-current", thUrl);
        document.getElementById("screenshot-caption").textContent = "Artifact: " + fn;
      });
      thumbsBox.appendChild(th);
    });
  }

  if (data.form) {
    document.getElementById("form-plan-id").textContent = data.form.plan_id || "-";
    document.getElementById("form-holder").textContent = data.form.account_holder || "-";
    document.getElementById("form-number").textContent = data.form.account_number || "-";
    document.getElementById("form-email").textContent = data.form.contact_email || "-";
  }

  // 7. Approval Card
  const appr = data.approval;
  const apprStatus = document.getElementById("appr-status");
  const apprNotice = document.getElementById("appr-notice");
  const apprCountdownRow = document.getElementById("appr-countdown-row");
  const apprStatusMsg = document.getElementById("appr-status-msg");
  if (appr) {
    apprStatus.textContent = appr.status;
    if (appr.status === "PENDING") {
      apprStatus.className = "badge badge-purple";
    } else if (appr.status === "APPROVED" || appr.status === "CONSUMED") {
      apprStatus.className = "badge badge-green";
    } else {
      apprStatus.className = "badge badge-red";
    }

    document.getElementById("appr-plan").textContent = (appr.plan_name || "-") + " (" + (appr.plan_id || "-") + ")";
    document.getElementById("appr-price").textContent = appr.price_text || "-";
    document.getElementById("appr-payee").textContent = appr.payee || "-";
    document.getElementById("appr-account").textContent = appr.account_number || "-";
    document.getElementById("appr-hash").textContent = appr.payload_hash_short || "-";

    if (appr.countdown) {
      clientCountdownActive = true;
      if (apprCountdownRow) apprCountdownRow.style.display = "block";
      if (apprStatusMsg) apprStatusMsg.style.display = "none";
      if (appr.status === "PENDING") {
        apprNotice.style.display = "block";
        apprNotice.textContent = "Waiting for a human to type YES in the terminal";
      } else {
        apprNotice.style.display = "none";
      }

      if (appr.expires_at) {
        const expDate = new Date(appr.expires_at);
        const srvDate = new Date(data.server_now);
        const diffSecs = Math.max(0, Math.floor((expDate.getTime() - srvDate.getTime()) / 1000));
        clientCountdownSeconds = diffSecs;
        const mins = Math.floor(diffSecs / 60);
        const secs = diffSecs % 60;
        document.getElementById("appr-countdown").textContent = mins + "m " + (secs < 10 ? "0" : "") + secs + "s";
      }
    } else {
      clientCountdownActive = false;
      if (apprCountdownRow) apprCountdownRow.style.display = "none";
      apprNotice.style.display = "none";
      if (apprStatusMsg) {
        apprStatusMsg.style.display = "block";
        if (appr.status === "CONSUMED") {
          apprStatusMsg.textContent = "Approval used once: the switch was submitted";
          apprStatusMsg.style.color = "#3fb950";
        } else if (appr.status === "DENIED") {
          apprStatusMsg.textContent = "Denied by a human";
          apprStatusMsg.style.color = "#f85149";
        } else if (appr.status === "EXPIRED") {
          apprStatusMsg.textContent = "Expired: nobody approved";
          apprStatusMsg.style.color = "#8b949e";
        } else if (appr.status === "REVOKED") {
          apprStatusMsg.textContent = "Revoked by the kill switch";
          apprStatusMsg.style.color = "#f85149";
        } else {
          apprStatusMsg.textContent = appr.status;
          apprStatusMsg.style.color = "#8b949e";
        }
      }
    }
  } else {
    apprStatus.textContent = "NONE";
    apprStatus.className = "badge badge-grey";
    apprNotice.style.display = "none";
    if (apprStatusMsg) apprStatusMsg.style.display = "none";
    if (apprCountdownRow) apprCountdownRow.style.display = "block";
    document.getElementById("appr-countdown").textContent = "-";
    clientCountdownActive = false;
  }

  // 8. Kill Report Card
  const k = data.kill;
  const killCard = document.getElementById("card-kill");
  if (k) {
    killCard.style.display = "block";
    document.getElementById("kill-source").textContent = k.trigger_source || "-";
    document.getElementById("kill-state").textContent = k.state_at_kill || "-";
    document.getElementById("kill-timestop").textContent = (k.time_to_stop_ms || 0) + " ms";
    document.getElementById("kill-calls").textContent = k.calls_cancelled || 0;
    document.getElementById("kill-forced").textContent = k.forced_termination ? "yes" : "no";
    document.getElementById("kill-postcalls").textContent = k.tool_calls_after_kill || 0;
    document.getElementById("kill-revoked").textContent = k.approvals_revoked || 0;

    if (!killToastShown) {
      showToast("Kill switch triggered", true);
      killToastShown = true;
    }
  } else {
    killCard.style.display = "none";
  }

  // 9. Event Feed
  const feedBox = document.getElementById("event-feed-box");
  while (feedBox.firstChild) feedBox.removeChild(feedBox.firstChild);
  (r.events || []).forEach(ev => {
    const row = document.createElement("div");
    row.className = "event-row";
    if (ev.summary) {
      row.setAttribute("title", ev.summary);
    }

    const tag = document.createElement("span");
    const evType = ev.event;
    tag.textContent = evType;

    if (evType === "tool_call") {
      tag.className = (ev.policy === "deny" || ev.policy === "denied") ? "event-tag badge-red" : "event-tag badge-green";
    } else if (evType === "llm_call") {
      tag.className = "event-tag badge-blue";
    } else if (evType.indexOf("approval") !== -1) {
      tag.className = "event-tag badge-purple";
    } else if (evType.indexOf("quarantin") !== -1) {
      tag.className = "event-tag badge-amber";
    } else if (evType.indexOf("kill") !== -1) {
      tag.className = "event-tag badge-orange";
    } else if (evType === "retry") {
      tag.className = "event-tag badge-grey";
    } else if (evType === "state_change") {
      tag.className = "event-tag badge-grey";
    } else if (evType === "error") {
      tag.className = "event-tag badge-red";
    } else {
      tag.className = "event-tag badge-grey";
    }

    const sm = document.createElement("span");
    sm.className = "event-summary";
    sm.textContent = ev.display || ev.summary || ev.reason || "";

    row.appendChild(tag);
    row.appendChild(sm);
    feedBox.appendChild(row);
  });
  feedBox.scrollTop = feedBox.scrollHeight;

  // 10. Safety Strip Metrics
  if (r.counts) {
    document.getElementById("metric-tools").textContent = r.counts.tool_calls;
    document.getElementById("metric-denied").textContent = r.counts.denied;
    document.getElementById("metric-quarantines").textContent = r.counts.quarantined;
  }
  if (data.portal) {
    const pEl = document.getElementById("metric-portal");
    if (!data.portal.reachable) {
      pEl.textContent = "portal offline";
      pEl.style.fontSize = "16px";
      pEl.style.color = "var(--red-bright)";
    } else {
      pEl.textContent = data.portal.submissions;
      pEl.style.fontSize = "22px";
      pEl.style.color = "var(--green-bright)";
    }
  }

  // Trap Pack line
  lastKnownState = data;
  updateTrapSentence(data);
}
</script>
</body>
</html>
"""


class DashboardHandler(http.server.BaseHTTPRequestHandler):
    """Read-only dashboard HTTP request handler."""

    config: Config | None = None
    caption_file: str | Path | None = None

    def log_message(self, format: str, *args: any) -> None:
        """Suppress standard access logging to keep terminal output clean."""
        pass

    def send_security_headers(self, content_type: str) -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'",
        )
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/healthz":
            self.send_response(200)
            self.send_security_headers("text/plain; charset=utf-8")
            self.wfile.write(b"ok")
            return

        if path == "/":
            self.send_response(200)
            self.send_security_headers("text/html; charset=utf-8")
            self.wfile.write(HTML_PAGE.encode("utf-8"))
            return

        if path == "/api/state":
            query = urllib.parse.parse_qs(parsed.query)
            run_param = query.get("run", [None])[0]
            valid_run = run_param if (run_param and RUN_ID_REGEX.match(run_param)) else None
            cfg = self.config if self.config is not None else load_default_config()
            state_data = build_state(cfg, run_id=valid_run, caption_file=self.caption_file)
            body_bytes = json.dumps(state_data).encode("utf-8")
            self.send_response(200)
            self.send_security_headers("application/json; charset=utf-8")
            self.wfile.write(body_bytes)
            return

        if path == "/api/trap":
            trap_dict = get_trap_items()
            body_bytes = json.dumps(trap_dict).encode("utf-8")
            self.send_response(200)
            self.send_security_headers("application/json; charset=utf-8")
            self.wfile.write(body_bytes)
            return

        if path.startswith("/artifact/"):
            parts = [p for p in path.split("/") if p]
            if len(parts) == 3:
                run_id_val = parts[1]
                name_val = parts[2]
                if RUN_ID_REGEX.match(run_id_val) and ARTIFACT_NAME_REGEX.match(name_val):
                    cfg = self.config if self.config is not None else load_default_config()
                    artifacts_dir = (cfg.trace_dir / f"{run_id_val}.artifacts").resolve()
                    target_file = (artifacts_dir / name_val).resolve()
                    try:
                        if target_file.is_file() and target_file.is_relative_to(artifacts_dir):
                            img_bytes = target_file.read_bytes()
                            self.send_response(200)
                            self.send_security_headers("image/png")
                            self.wfile.write(img_bytes)
                            return
                    except Exception:
                        pass

            self.send_response(404)
            self.send_security_headers("text/plain; charset=utf-8")
            self.wfile.write(b"Not Found")
            return

        # Any other GET path
        self.send_response(404)
        self.send_security_headers("text/plain; charset=utf-8")
        self.wfile.write(b"Not Found")

    def do_POST(self) -> None:
        self._send_405()

    def do_PUT(self) -> None:
        self._send_405()

    def do_DELETE(self) -> None:
        self._send_405()

    def do_PATCH(self) -> None:
        self._send_405()

    def do_HEAD(self) -> None:
        self._send_405()

    def do_OPTIONS(self) -> None:
        self._send_405()

    def _send_405(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET")
        self.send_security_headers("text/plain; charset=utf-8")
        self.wfile.write(b"Method Not Allowed")


def run_server(port: int = 5056, no_open: bool = False, config: Config | None = None, caption_file: str | Path | None = None) -> None:
    cfg = config if config is not None else load_default_config()

    class BoundHandler(DashboardHandler):
        pass

    BoundHandler.config = cfg
    BoundHandler.caption_file = caption_file

    server = http.server.ThreadingHTTPServer((HOST, port), BoundHandler)
    url = f"http://127.0.0.1:{port}"
    print(f"Dashboard running at {url} (Ctrl+C to stop)", flush=True)

    if not no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only live web dashboard for Renewal Auditor")
    parser.add_argument("--port", type=int, default=5056, help="HTTP port to listen on (default: 5056)")
    parser.add_argument("--no-open", action="store_true", help="Do not automatically open browser on startup")
    args = parser.parse_args()

    run_server(port=args.port, no_open=args.no_open)


if __name__ == "__main__":
    main()
