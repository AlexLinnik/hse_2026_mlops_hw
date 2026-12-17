import json, argparse
from pathlib import Path

SCALE = {
    1.0: "все обязательные факты присутствуют и подкреплены источниками",
    0.5: "часть фактов есть, часть отсутствует или не подкреплена",
    0.0: "факты отсутствуют или противоречат источникам",
}

def manual_review(eval_dir: Path, out: Path, n: int = 12):
    files = sorted(eval_dir.glob("*_a1.json"))[:n]
    rows = []
    for f in files:
        data = json.loads(f.read_text())
        answer = ""
        facts = []
        for sr in data.get("step_results", []):
            r = sr["result"]
            if isinstance(r, dict):
                answer += (r.get("text") or "") + "\n"
                facts.extend(sr["step"].get("required_facts") or [])
        rows.append({
            "case_id": data["case_id"],
            "category": data.get("category"),
            "answer": answer.strip()[:500],
            "required_facts": facts,
            "score": None,
            "note": "",
        })
    out.write_text(json.dumps({"scale": SCALE, "rows": rows}, ensure_ascii=False, indent=2))
    print(f"written {out} — заполните score (0/0.5/1) и note для каждого")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-dir", default="reports/eval/baseline")
    ap.add_argument("--out", default="reports/eval/judge_manual.json")
    ap.add_argument("--n", type=int, default=12)
    args = ap.parse_args()
    manual_review(Path(args.eval_dir), Path(args.out), args.n)
