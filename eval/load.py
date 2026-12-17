import os, json, asyncio, time, statistics, argparse
from pathlib import Path
from eval import client

MIX = [
    ("tools",  "Какой у меня тариф?"),
    ("rag",    "Можно загрузить файл 800 МиБ на Team?"),
    ("memory", "Какой формат инструкций я просил?"),
    ("unknown","Расскажи про квантовые вычисления"),
]

async def one(kind: str, text: str) -> dict:
    t0 = time.perf_counter()
    res = await client.chat("alice", f"load-{kind}", text, timeout=600)
    duration = time.perf_counter() - t0
    return {"kind": kind, "duration_s": round(duration, 3),
            "state": res.get("state"), "ok": res.get("state") == "completed"}

async def run_level(concurrency: int, n: int = 30, warmup: int = 3) -> dict:
    for i in range(warmup):
        await one(*MIX[i % len(MIX)])
    sem = asyncio.Semaphore(concurrency)
    async def limited(i):
        async with sem:
            return await one(*MIX[i % len(MIX)])
    results = await asyncio.gather(*[limited(i) for i in range(n)])
    durs = sorted(r["duration_s"] for r in results)
    return {
        "concurrency": concurrency, "n": n, "warmup": warmup,
        "results": results,
        "p50_s": round(statistics.median(durs), 3),
        "p95_s": round(durs[int(0.95 * len(durs)) - 1], 3),
        "success_rate": round(sum(r["ok"] for r in results) / len(results), 3),
        "throughput_rps": round(len(results) / sum(durs), 3) if sum(durs) else 0,
    }

async def main(config: str, levels: list[int], n: int):
    out_dir = Path(f"reports/load/{config}")
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"config": config, "levels": []}
    for c in levels:
        print(f"level concurrency={c} ...", flush=True)
        res = await run_level(c, n=n)
        (out_dir / f"conc{c}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2))
        summary["levels"].append({
            "concurrency": c, "p50_s": res["p50_s"], "p95_s": res["p95_s"],
            "success_rate": res["success_rate"], "throughput_rps": res["throughput_rps"],
        })
        print(f"  p50={res['p50_s']}s p95={res['p95_s']}s ok={res['success_rate']} rps={res['throughput_rps']}", flush=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print("saved:", out_dir / "summary.json")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="baseline")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--n", type=int, default=30)
    args = ap.parse_args()
    asyncio.run(main(args.config, [args.concurrency], args.n))
