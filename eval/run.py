import os, json, asyncio, argparse, uuid, time
from pathlib import Path
from app.config import get_config
from eval import client

CASES = {
    "dev":   "/data/cases_dev.jsonl",
    "eval":  "/data/cases_eval.jsonl",
    "extra": "/srv/eval/cases_extra.jsonl",
}

async def reset_state():
    """Сброс PG: очистить диалоги, сообщения, запросы, proposals, memory_facts.
    domain_api SQLite не трогаем (там могут быть тикеты от прошлых прогонов) — но для
    чистоты experimental можно удалить /state/domain.sqlite и пересоздать."""
    from app import db
    await db.execute("TRUNCATE messages, requests, proposals, memory_facts RESTART IDENTITY CASCADE")
    # dialogs не трогаем — ON CONFLICT


def _resolve_proposal(step: dict, ctx: dict):
    """Разрешить proposal: объект из шага, имя из ctx (включая 'latest'), либо ctx['proposal']."""
    proposal = step.get("proposal")
    if isinstance(proposal, str):
        if proposal == "latest":
            proposal = ctx.get("proposal")
        else:
            proposal = ctx.get(proposal)
    if not proposal:
        proposal = ctx.get("proposal")
    return proposal


async def run_step(step: dict, ctx: dict) -> dict:
    op = step["operation"]
    uid = step["user_id"]
    sess = step.get("session", "s1")
    if op == "message":
        return await client.chat(uid, sess, step["text"])
    if op == "remember":
        return await client.remember(uid, step["memory_key"], step["value"])
    if op == "delete_memory":
        return await client.delete_memory(uid, step["memory_key"])
    if op == "capture_proposal":
        if "text" in step:
            # режим 1: отправить сообщение, получить proposal
            res = await client.chat(uid, sess, step["text"])
            if isinstance(res, dict) and res.get("proposal"):
                save_as = step.get("save_as")
                if save_as:
                    ctx[save_as] = res["proposal"]
            return res
        # режим 2: захватить уже полученный proposal (save_as)
        if not ctx.get("proposal"):
            return {"error": "no_proposal_in_ctx", "state": "error"}
        save_as = step.get("save_as")
        if save_as:
            ctx[save_as] = ctx["proposal"]
        return {"ok": True, "proposal": ctx["proposal"], "save_as": save_as, "state": "completed"}
    if op == "confirm_proposal":
        proposal = _resolve_proposal(step, ctx)
        if not proposal:
            return {"error": "no_proposal_in_ctx", "state": "error"}
        return await client.confirm(uid, proposal)
    if op == "repeat_confirmation":
        proposal = _resolve_proposal(step, ctx)
        if not proposal:
            return {"error": "no_proposal_in_ctx", "state": "error"}
        return await client.confirm(uid, proposal)
    if op == "restart_application":
        return {"ok": True, "note": "restart handled by infrastructure"}
    return {"error": f"unknown_operation: {op}"}

async def run_case(case: dict, config: str, attempt: int) -> dict:
    await reset_state()
    ctx = {}
    step_results = []
    for step in case["steps"]:
        res = await run_step(step, ctx)
        # запомнить proposal, если он появился
        if isinstance(res, dict) and res.get("proposal"):
            ctx["proposal"] = res["proposal"]
        step_results.append({"step": step, "result": res})

    # проверки
    tools_called = []
    sources = []
    for r in step_results:
        res = r["result"]
        if isinstance(res, dict):
            if res.get("tool_calls"):
                tools_called.extend(tc.get("tool") for tc in res["tool_calls"])
            if res.get("sources"):
                sources.extend(res["sources"])

    llm_calls = 0
    total_input = 0
    total_output = 0
    total_cost_usd = 0.0
    ttft_values = []
    for r in step_results:
        res = r["result"]
        if isinstance(res, dict):
            for m in (res.get("llm_metrics") or []):
                llm_calls += 1
                u = m.get("usage") or {}
                total_input += int(u.get("input", 0))
                total_output += int(u.get("output", 0))
                c = m.get("cost") or {}
                total_cost_usd += float(c.get("usd", 0.0))
                if m.get("ttft_ms") is not None:
                    ttft_values.append(float(m["ttft_ms"]))

    required_tools = [t for s in case["steps"] for t in s.get("required_tools", [])]
    expected_sources = [s for s in case["steps"] for s in s.get("expected_sources", [])]
    required_facts = [f for s in case["steps"] for f in s.get("required_facts", [])]

    checks = {
        "tools_called": all(t in tools_called for t in required_tools) if required_tools else True,
        "tools_called_extra": tools_called,
        "sources_hit": all(any(s.startswith(f"doc:{doc}@") for s in sources) for doc in expected_sources) if expected_sources else True,
        "facts": "TODO: semantic check via judge",  # заменим на judge.py
        "state_completed": all(r["result"].get("state") == "completed"
                               for r in step_results
                               if isinstance(r["result"], dict) and "state" in r["result"]),
    }
    return {
        "case_id": case["case_id"],
        "category": case.get("category"),
        "config": config,
        "attempt": attempt,
        "checks": checks,
        "metrics": {
            "llm_calls": llm_calls,
            "input_tokens": total_input,
            "output_tokens": total_output,
            "cost_usd": round(total_cost_usd, 6),
            "ttft_ms_avg": round(sum(ttft_values) / len(ttft_values), 1) if ttft_values else None,
            "ttft_ms_max": max(ttft_values) if ttft_values else None,
        },
        "step_results": step_results,
        "ts": time.time(),
    }

async def main(config: str, suites: list[str], attempts: int):
    cfg = get_config(config)
    out_dir = Path(f"reports/eval/{config}")
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"config": config, "config_hash": cfg["config_hash"],
               "suites": suites, "attempts": attempts, "results": []}
    for suite in suites:
        path = CASES[suite]
        cases = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
        for case in cases:
            for attempt in range(1, attempts + 1):
                res = await run_case(case, config, attempt)
                out = out_dir / f"{case['case_id']}_a{attempt}.json"
                out.write_text(json.dumps(res, ensure_ascii=False, indent=2))
                summary["results"].append({
                    "case_id": case["case_id"], "category": case.get("category"),
                    "attempt": attempt,
                    "tools_called_ok": res["checks"]["tools_called"],
                    "sources_hit": res["checks"]["sources_hit"],
                    "state_completed": res["checks"]["state_completed"],
                    "metrics": res.get("metrics"),
                })
                print(f"[{config}] {case['case_id']} a{attempt}: tools={res['checks']['tools_called']} "
                      f"sources={res['checks']['sources_hit']} state={res['checks']['state_completed']}")
    summary_path = out_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"summary saved: {summary_path}")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="baseline")
    ap.add_argument("--suites", nargs="+", default=["dev", "eval", "extra"])
    ap.add_argument("--attempts", type=int, default=1)
    args = ap.parse_args()
    asyncio.run(main(args.config, args.suites, args.attempts))
