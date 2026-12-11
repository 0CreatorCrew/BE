"""모델 조합 비교 (이슈 #71) — 실행마다 남긴 metrics.json을 조합(label)별로 묶어 비교한다.

`demo_scenario.py --server-log`가 실행 폴더에 metrics.json을 남긴다.

    uv run python scripts/compare_models.py scripts/out/base-* scripts/out/terra-*
    uv run python scripts/compare_models.py --base default scripts/out/*/

- 실행 폴더마다 `metrics.json` 1개. 같은 `label`(`demo_scenario.py --label`)은
  한 조합의 여러 회차다.
- 수치는 회차 중앙값, 시나리오 검사는 모든 회차 PASS일 때만 PASS.
- 기준 조합(`--base`, 기본: 처음 나온 label) 대비 각 조합을 이슈 완료 조건으로 PASS/FAIL 판정한다.
  모든 판정이 PASS(또는 값이 없는 N/A)인 조합이 기본 배정 후보다.
"""

import argparse
import json
import sys
from pathlib import Path

import model_metrics


def load(paths: list[Path]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for path in paths:
        file = path / "metrics.json" if path.is_dir() else path
        if not file.exists():
            print(f"건너뜀: {file} 없음", file=sys.stderr)
            continue
        metrics = json.loads(file.read_text(encoding="utf-8"))
        groups.setdefault(metrics["label"], []).append(metrics)
    return groups


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("paths", nargs="+", type=Path, help="실행 폴더 또는 metrics.json")
    parser.add_argument("--base", default=None, help="기준 조합 label (기본: 처음 나온 label)")
    args = parser.parse_args()

    runs = load(args.paths)
    if not runs:
        print(
            "metrics.json이 없다. demo_scenario.py --server-log로 먼저 실행한다.", file=sys.stderr
        )
        return 2
    base_label = args.base or next(iter(runs))
    if base_label not in runs:
        print(f"기준 조합 '{base_label}'의 실행이 없다.", file=sys.stderr)
        return 2

    groups = {label: model_metrics.summarize(items) for label, items in runs.items()}
    print("\n".join(model_metrics.comparison_table(groups, base_label)))

    status = 0
    for label, summary in groups.items():
        if label == base_label:
            continue
        results = model_metrics.judge(groups[base_label], summary)
        print(f"\n[{label}] 기준 [{base_label}] 대비")
        for name, verdict, detail in results:
            print(f"  {verdict:4}  {name}{'  (' + detail + ')' if detail else ''}")
        if any(verdict == "FAIL" for _, verdict, _ in results):
            status = 3
        else:
            print("  → 기본 배정 후보")
    return status


if __name__ == "__main__":
    sys.exit(main())
