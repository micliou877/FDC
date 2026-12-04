"""排程掃描要不要跳過。手動觸發不跳過。

只有 market_scan.json 裡上市、上櫃都已經是最近一個已收盤交易日，才算完成。
資料還沒補齊時，台北時間 17:00 之後的補跑不會被下午較早的成功擋住。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scan_market import should_skip_scheduled_scan  # noqa: E402


def _load_doc():
    path = Path(__file__).resolve().parent.parent / "market_scan.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"讀不到 market_scan.json（{e}），這次照常掃描。", file=sys.stderr)
        return {}


def _early_hits(now_tpe):
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        return 0
    try:
        raw = subprocess.check_output(
            ["gh", "api", f"repos/{repo}/actions/workflows/scan-market.yml/runs?per_page=20"],
            text=True,
        )
        runs = json.loads(raw).get("workflow_runs", [])
    except Exception as e:
        print(f"Guard 查不到先前的執行（{e}），這次照常掃描。", file=sys.stderr)
        return 0

    my_id = os.environ.get("GITHUB_RUN_ID")
    close = now_tpe.replace(hour=13, minute=30, second=0, microsecond=0).astimezone(timezone.utc)
    late = now_tpe.replace(hour=17, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    hits = 0
    for run in runs:
        if my_id and str(run.get("id")) == str(my_id):
            continue
        active = run.get("conclusion") == "success" or run.get("status") in ("in_progress", "queued", "waiting", "pending", "requested")
        if not active:
            continue
        stamp = run.get("created_at") or ""
        try:
            created = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except Exception:
            continue
        if close <= created < late:
            hits += 1
    return hits


def main():
    now_tpe = datetime.now(timezone(timedelta(hours=8)))
    event = os.environ.get("EVENT_NAME") or ""
    skip = should_skip_scheduled_scan(event, _load_doc(), now_tpe, _early_hits(now_tpe))
    print("skip" if skip else "run", f"event={event} now={now_tpe.strftime('%Y-%m-%d %H:%M')}")
    out_path = os.environ.get("GITHUB_OUTPUT")
    if out_path:
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(f"skip={'true' if skip else 'false'}\n")


if __name__ == "__main__":
    main()
