"""合成手写样本的重复采样实验：只发不含真实学生数据的图片。

回答一个问题：同参数（`temperature=0`）重复调用，逐题要点判定是否稳定。
产出写到 ``docs/research/vision-experiment-data.json``（只含聚合结果与题号），
原始响应留在仓库外。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import config, grading  # noqa: E402

SAMPLES = Path(r"C:\Users\27263\hw_local_work\synthetic")
RAW_OUT = Path(r"C:\Users\27263\hw_local_work\raw_calls")
REPO = Path(__file__).resolve().parents[1]
DATA_OUT = REPO / "docs" / "research" / "vision-experiment-data.json"

ROUNDS = 3


def main() -> int:
    key_file = Path(r"C:\Users\27263\hw_local_work\api_key.txt")
    if not key_file.exists():
        print("缺少 api_key.txt（仅本地，勿入库）")
        return 2
    cfg = config.load_config()
    cfg = config.Config(**{**cfg.__dict__,
                           "model_api_key": key_file.read_text(encoding="utf-8").strip()})

    truth = json.loads((SAMPLES / "truth.json").read_text(encoding="utf-8"))
    RAW_OUT.mkdir(parents=True, exist_ok=True)

    summary: dict = {"model": cfg.model_name, "temperature": 0,
                     "rounds_per_sample": ROUNDS, "samples": []}

    for name, spec in truth.items():
        image = SAMPLES / spec["file"]
        runs: list[dict] = []
        for r in range(1, ROUNDS + 1):
            started = time.monotonic()
            entry: dict = {"round": r}
            try:
                text = grading.call_model(cfg, [image])
                points, confidence, notes = grading.parse_response(text)
                raw = grading.rubric.raw_score(points)
                entry.update(
                    ok=True,
                    points=points,
                    confidence=confidence,
                    raw_total=raw,
                    final_score=grading.rubric.map_to_target(raw),
                    seconds=round(time.monotonic() - started, 1),
                )
                (RAW_OUT / f"{name}_r{r}.json").write_text(
                    json.dumps({"model": cfg.model_name, "sample": name,
                                "round": r, "content": text},
                               ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception as exc:  # noqa: BLE001
                entry.update(ok=False, error=f"{type(exc).__name__}: {exc}",
                             seconds=round(time.monotonic() - started, 1))
            runs.append(entry)
            print(f"{name} r{r}: {entry.get('raw_total')} -> {entry.get('final_score')} "
                  f"({entry.get('seconds')}s) {entry.get('error','')}")
        summary["samples"].append(
            {"name": name, "synthetic": True, "ground_truth": spec["questions"],
             "runs": runs}
        )

    # 聚合：逐得分点跨轮一致率、分数极差、题级判定一致率
    for sample in summary["samples"]:
        ok_runs = [r for r in sample["runs"] if r.get("ok")]
        if not ok_runs:
            sample["aggregate"] = {"usable": False}
            continue
        keys = sorted(ok_runs[0]["points"].keys())
        unstable = [k for k in keys if len({r["points"].get(k) for r in ok_runs}) > 1]
        totals = [r["raw_total"] for r in ok_runs]
        finals = [r["final_score"] for r in ok_runs]
        sample["aggregate"] = {
            "usable": True,
            "runs_ok": len(ok_runs),
            "points_compared": len(keys),
            "points_unstable": unstable,
            "raw_total_values": sorted(set(totals)),
            "raw_total_spread": max(totals) - min(totals),
            "final_scores": sorted(set(finals)),
            "all_rounds_identical": len(set(totals)) == 1 and not unstable,
        }

    DATA_OUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"\n聚合结果：{DATA_OUT}")
    for s in summary["samples"]:
        a = s.get("aggregate", {})
        print(f"  {s['name']}: identical={a.get('all_rounds_identical')} "
              f"spread={a.get('raw_total_spread')} unstable={a.get('points_unstable')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
