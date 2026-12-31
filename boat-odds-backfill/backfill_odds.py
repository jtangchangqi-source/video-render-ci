#!/usr/bin/env python3
"""ボートレース公式オッズ 過去分バックフィル (締切時オッズ).

公式サイト (boatrace.jp) のオッズページは過去日 (hd=過去日付) でも
「締切時オッズ」を表示する (ブラウザ実地調査 2026-12-31 で確認。
遡れる最古日は 2017-03-09)。その過去分を一括取得して蓄積するための
スクリプト。設計は odds_forward/DESIGN.md §12。

前方蓄積 (fetch_odds.py) との違い:
- 記録する snapshot_type は "deadline" (締切時オッズ = 発売票数の
  集計が完了した時点のオッズ。レース開始後の返還・欠場による変動は
  反映されないため、最終確定オッズとは厳密には別物)。
  "pre" とは絶対に名乗らない (docs/odds_timing_definition.md の一次区分
  pre / post_grace のどちらにも属さない第三の区分)。
- source_route は "backfill"。
- minutes_before_deadline / deadline は定義不能のため null。
- 出力先は odds_forward/backfill/data/odds_YYYYMM.jsonl (月別)。
  前方蓄積の data/odds_YYYYMMDD.jsonl とは混ぜない。

ポリシー (前方蓄積と同一):
- 通常のブラウザUA、リクエスト間隔は1秒以上 (既定3秒。下限1秒は
  GitHub Actions 実行時の指定値で、親の承認済み)。
- 403/429 等の拒否 (非200) を受けたら、そのチャンク (既定1日) を
  即停止し、状態ファイルに blocked として記録して終了コード3で終わる。
  再実行時は取得済みレースをスキップして続きから再開できる。
  回避行為 (ヘッダ偽装・並行連打・ブロック突破) は一切しない。
- 取得するのは公開オッズページのみ。投票機能には一切触れない。

対象レースの列挙:
- 既定: canonical の開催実績 (period_2016_2019_alt / period_2020_2025 /
  daily) の canonical_races.csv から、期間内・中止でないレースを列挙。
- --targets-csv: canonical から切り出した対象リスト (race_key,date,jcd,rno)
  を直接読む (GitHub Actions 実行用。canonical 本体を repo に置かないため)。

使い方:
  # ドライラン (ネットワーク取得なし。列挙と状態ファイル処理のみ)
  python3 backfill_odds.py --start 2020-01-01 --end 2025-12-31 --dry-run

  # 実取得 (発射は親の確認後。それまでは実行しないこと)
  python3 backfill_odds.py --start 2020-01-01 --end 2020-01-31

  # Actions 用 (対象リストCSV + 出力先を明示)
  python3 backfill_odds.py --targets-csv targets.csv \
      --data-dir out/data --state out/state.json
"""
import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_odds import (  # noqa: E402
    BASE, EXPECTED_COUNTS, PAGE_BET_TYPES, VENUES,
    FetchStopped, Http, parse_race_odds, select_odds_pages,
)

JST = timezone(timedelta(hours=9))

SCRIPTS_DIR = Path(__file__).resolve().parent
ODDS_ROOT = SCRIPTS_DIR.parent                      # odds_forward/
FOUNDATION = ODDS_ROOT.parent                       # boat-qchan-foundation/
BACKFILL_DIR = ODDS_ROOT / "backfill"
DEFAULT_DATA_DIR = BACKFILL_DIR / "data"
DEFAULT_STATE = BACKFILL_DIR / "state.json"
DEFAULT_LOG_DIR = BACKFILL_DIR / "logs"

# バックフィル対象は前方蓄積の現行運用と同じ2ページ種別のみ (132点/レース)
PAGES_ARG = "oddstf,odds3t"

CANON_SOURCES = [
    ("period_2016_2019_alt",
     FOUNDATION / "canonical/period_2016_2019_alt/canonical_races.csv"),
    ("period_2020_2025",
     FOUNDATION / "canonical/period_2020_2025/canonical_races.csv"),
]


def now_iso():
    return datetime.now(JST).isoformat(timespec="seconds")


def norm_date(s):
    """'YYYY-MM-DD' / 'YYYYMMDD' -> 'YYYYMMDD'."""
    return s.replace("-", "")


# ---------- 対象レース列挙 (ネットワーク不使用) ----------

def _rows_from_races_csv(path, source_name, start, end, seen, out, stats):
    if not path.exists():
        stats[source_name] = {"file_missing": str(path)}
        return
    n_in = n_cancel = n_dup = 0
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            hd = norm_date(row["date"])
            if not (start <= hd <= end):
                continue
            if (row.get("cancelled") or "").strip().lower() == "true":
                n_cancel += 1
                continue
            key = row["race_key"]
            if key in seen:
                n_dup += 1
                continue
            seen.add(key)
            out.append({
                "race_key": key,
                "date": hd,
                "jcd": str(row["venue_code"]).zfill(2),
                "rno": int(row["race_no"]),
                "source": source_name,
            })
            n_in += 1
    stats[source_name] = {"included": n_in, "cancelled_skipped": n_cancel,
                          "duplicates_skipped": n_dup}


def enumerate_targets(start, end):
    """canonical 開催実績から対象レースを列挙する. (targets, period_stats)"""
    targets, seen, stats = [], set(), {}
    for name, path in CANON_SOURCES:
        _rows_from_races_csv(path, name, start, end, seen, targets, stats)
    daily_files = sorted(
        (FOUNDATION / "canonical/daily").glob("*/canonical_races.csv"))
    agg = {"included": 0, "cancelled_skipped": 0, "duplicates_skipped": 0,
           "files": len(daily_files)}
    for path in daily_files:
        before = len(targets)
        tmp = {}
        _rows_from_races_csv(path, "daily", start, end, seen, targets, tmp)
        d = tmp.get("daily", {})
        agg["included"] += d.get("included", 0)
        agg["cancelled_skipped"] += d.get("cancelled_skipped", 0)
        agg["duplicates_skipped"] += d.get("duplicates_skipped", 0)
        assert len(targets) - before == d.get("included", 0)
    stats["daily"] = agg
    targets.sort(key=lambda t: (t["date"], t["jcd"], t["rno"]))
    return targets, stats


def load_targets_csv(path, start, end):
    """--targets-csv (race_key,date,jcd,rno) から対象を読む (Actions用)."""
    targets, seen = [], set()
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            hd = norm_date(row["date"])
            if start and not (start <= hd <= end):
                continue
            jcd = str(row["jcd"]).zfill(2)
            rno = int(row["rno"])
            key = row.get("race_key") or f"{hd}_{jcd}_{rno:02d}"
            if key in seen:
                continue
            seen.add(key)
            targets.append({"race_key": key, "date": hd, "jcd": jcd,
                            "rno": rno, "source": "targets_csv"})
    targets.sort(key=lambda t: (t["date"], t["jcd"], t["rno"]))
    return targets, {"targets_csv": {"included": len(targets)}}


# ---------- 状態ファイル / 既存出力 ----------

def load_state(state_path):
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.setdefault("errors", {})
        return state
    return {"version": 1, "created_at": now_iso(), "updated_at": None,
            "done": {}, "empty": {}, "errors": {}, "blocked": None,
            "runs": []}


def save_state(state_path, state):
    state["updated_at"] = now_iso()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(state_path)


def scan_existing(data_dir):
    """既存の月別JSONLから取得済み race_key 集合を復元する (状態喪失対策)."""
    done = set()
    if data_dir.is_dir():
        for p in sorted(data_dir.glob("odds_*.jsonl")):
            with p.open(encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    done.add(f"{rec['date']}_{rec['jcd']}_"
                             f"{int(rec['rno']):02d}")
    return done


def log_event(log_dir, hd, event):
    log_dir.mkdir(parents=True, exist_ok=True)
    p = log_dir / f"backfill_{hd}.log"
    event = {"ts": now_iso(), **event}
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
    print(json.dumps(event, ensure_ascii=False))


# ---------- 実取得 (発射は親の確認後) ----------

def fetch_one(http, hd, jcd, rno, selected_pages):
    """1レース分の2ページを取得し deadline (締切時オッズ) レコードを作る."""
    pages, urls = {}, []
    for path_key, key in selected_pages:
        url = f"{BASE}/{path_key}?rno={rno}&jcd={jcd}&hd={hd}"
        pages[key] = http.get(url)  # 非200は FetchStopped (呼び出し側で停止)
        urls.append(url)
    odds, counts = parse_race_odds(pages)
    expected = {bet: EXPECTED_COUNTS[bet]
                for _, key in selected_pages
                for bet in PAGE_BET_TYPES[key]}
    bad = {k: (counts.get(k), v) for k, v in expected.items()
           if counts.get(k) != v}
    record = {
        "date": hd, "jcd": jcd, "venue": VENUES.get(jcd, "?"), "rno": rno,
        "deadline": None,
        "fetched_at": now_iso(),
        "minutes_before_deadline": None,
        "snapshot_type": "deadline",
        "source_route": "backfill",
        "odds": {bt: {c: list(v) for c, v in combos.items()}
                 for bt, combos in odds.items()},
        "counts": counts, "count_check_ok": not bad,
        "source_urls": urls,
    }
    return record, bad


def append_monthly(data_dir, record, suffix=""):
    data_dir.mkdir(parents=True, exist_ok=True)
    p = data_dir / f"odds_{record['date'][:6]}{suffix}.jsonl"
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_fetch(args, targets, state, state_path, data_dir, log_dir):
    """チャンク (既定1日) 単位で逐次取得. 403/429 では即停止して3を返す."""
    selected_pages = select_odds_pages(PAGES_ARG)
    done_keys = set(state["done"]) | scan_existing(data_dir)
    empty_keys = set(state["empty"])
    todo = [t for t in targets
            if t["race_key"] not in done_keys
            and t["race_key"] not in empty_keys]
    if args.max_races:
        todo = todo[:args.max_races]
    run_rec = {"started_at": now_iso(), "planned": len(todo), "fetched": 0,
               "empty": 0, "stopped": None}
    state["runs"].append(run_rec)
    state["runs"] = state["runs"][-50:]
    save_state(state_path, state)  # 開始直後に保存 (早期異常でも証跡を残す)
    if not todo:
        run_rec["finished_at"] = now_iso()
        save_state(state_path, state)
        print("nothing to do: all targets already captured")
        return 0
    http = Http(interval=args.interval, min_interval=1.0)
    chunks = {}
    for t in todo:
        chunks.setdefault(t["date"], []).append(t)
    processed_since_save = 0
    try:
        for hd in sorted(chunks):
            for t in chunks[hd]:
                try:
                    rec, bad = fetch_one(http, hd, t["jcd"], t["rno"],
                                         selected_pages)
                except FetchStopped:
                    raise
                except Exception as e:
                    # レース単位の失敗 (パース不能等) は記録して継続する。
                    # 1レースの異常でチャンク全体を落とさない。
                    state["errors"][t["race_key"]] = {
                        "at": now_iso(),
                        "error": f"{type(e).__name__}: {str(e)[:300]}"}
                    run_rec.setdefault("errors", 0)
                    run_rec["errors"] += 1
                    log_event(log_dir, hd, {
                        "event": "backfill_error", "race_key": t["race_key"],
                        "error": state["errors"][t["race_key"]]["error"]})
                    processed_since_save += 1
                    if processed_since_save >= 25:
                        save_state(state_path, state)
                        processed_since_save = 0
                    continue
                if not rec["counts"] or all(
                        v == 0 for v in rec["counts"].values()):
                    # オッズ表が無い (中止・不成立等) -> レース単位で記録し継続
                    state["empty"][t["race_key"]] = {
                        "at": now_iso(), "reason": "no_odds_parsed"}
                    state["errors"].pop(t["race_key"], None)
                    run_rec["empty"] += 1
                    log_event(log_dir, hd, {
                        "event": "backfill_empty", "race_key": t["race_key"],
                        "counts": rec["counts"]})
                    processed_since_save += 1
                    if processed_since_save >= 25:
                        save_state(state_path, state)
                        processed_since_save = 0
                    continue
                append_monthly(data_dir, rec, suffix=args.out_suffix)
                state["done"][t["race_key"]] = {
                    "fetched_at": rec["fetched_at"], "counts": rec["counts"],
                    "count_check_ok": rec["count_check_ok"]}
                state["errors"].pop(t["race_key"], None)
                run_rec["fetched"] += 1
                log_event(log_dir, hd, {
                    "event": "backfilled", "race_key": t["race_key"],
                    "counts": rec["counts"],
                    "count_check_ok": rec["count_check_ok"],
                    "count_mismatch": bad or None})
                processed_since_save += 1
                if processed_since_save >= 25:
                    save_state(state_path, state)
                    processed_since_save = 0
            save_state(state_path, state)  # チャンク (1日) ごとに保存
            processed_since_save = 0
    except FetchStopped as e:
        state["blocked"] = {"at": now_iso(), "chunk_date": hd,
                            "reason": str(e)}
        run_rec["stopped"] = str(e)
        run_rec["finished_at"] = now_iso()
        save_state(state_path, state)
        log_event(log_dir, hd, {"event": "backfill_stopped",
                                "chunk_date": hd, "reason": str(e)})
        return 3
    state["blocked"] = None
    run_rec["finished_at"] = now_iso()
    save_state(state_path, state)
    log_event(log_dir, todo[-1]["date"], {
        "event": "backfill_run_done", "fetched": run_rec["fetched"],
        "empty": run_rec["empty"], "http_ok": http.n_ok,
        "http_ng": http.n_ng})
    return 0


# ---------- ドライラン (ネットワーク取得なし) ----------

def run_dry(args, targets, stats, state, data_dir):
    done_keys = set(state["done"]) | scan_existing(data_dir)
    empty_keys = set(state["empty"])
    remaining = [t for t in targets
                 if t["race_key"] not in done_keys
                 and t["race_key"] not in empty_keys]
    by_year, by_month = {}, {}
    for t in remaining:
        by_year[t["date"][:4]] = by_year.get(t["date"][:4], 0) + 1
        by_month[t["date"][:6]] = by_month.get(t["date"][:6], 0) + 1
    print("=== backfill dry-run (no network) ===")
    print(f"range: {args.start} .. {args.end}")
    print("enumeration by canonical source:")
    for name, s in stats.items():
        print(f"  {name}: {s}")
    print(f"targets total: {len(targets)}")
    print(f"already done (state + existing jsonl): "
          f"{len(targets) - len(remaining) - len([t for t in targets if t['race_key'] in empty_keys])}")
    print(f"marked empty: {len([t for t in targets if t['race_key'] in empty_keys])}")
    print(f"remaining: {len(remaining)}")
    print("remaining by year:")
    for y in sorted(by_year):
        print(f"  {y}: {by_year[y]}")
    print(f"remaining months: {len(by_month)} "
          f"(first {min(by_month) if by_month else '-'}, "
          f"last {max(by_month) if by_month else '-'})")
    est_req = len(remaining) * 2
    est_sec = est_req * args.interval
    print(f"estimated requests: {est_req} (2 pages/race)")
    print(f"estimated wall time at {args.interval}s interval: "
          f"{est_sec / 3600:.1f} hours")
    if state.get("blocked"):
        print(f"state.blocked: {state['blocked']}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--start", help="開始日 (YYYY-MM-DD or YYYYMMDD)")
    ap.add_argument("--end", help="終了日 (YYYY-MM-DD or YYYYMMDD)")
    ap.add_argument("--targets-csv",
                    help="対象リストCSV (race_key,date,jcd,rno) を使う "
                         "(canonical列挙の代替。Actions用)")
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--state", default=str(DEFAULT_STATE))
    ap.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR))
    ap.add_argument("--interval", type=float, default=3.0,
                    help="リクエスト間隔秒 (下限1.0、既定3.0)")
    ap.add_argument("--max-races", type=int, default=None,
                    help="1回の実行で取得するレース数の上限")
    ap.add_argument("--out-suffix", default="",
                    help="出力ファイル名の接尾辞 (例: _202501p1)。 "
                         "月を細分したチャンク並行実行時の資産名競合回避用")
    ap.add_argument("--dry-run", action="store_true",
                    help="ネットワーク取得なし。列挙と状態処理のみ")
    args = ap.parse_args()
    if args.interval < 1.0:
        ap.error("--interval must be >= 1.0 seconds (backfill policy)")
    state_path = Path(args.state)
    data_dir = Path(args.data_dir)
    log_dir = Path(args.log_dir)

    state = load_state(state_path)
    if not state_path.exists():
        save_state(state_path, state)  # 初期状態ファイルを作成 (処理の一部)

    if args.targets_csv:
        start = norm_date(args.start) if args.start else "00000000"
        end = norm_date(args.end) if args.end else "99999999"
        targets, stats = load_targets_csv(args.targets_csv, start, end)
        args.start, args.end = start, end
    else:
        if not (args.start and args.end):
            ap.error("--start and --end are required "
                     "(unless --targets-csv covers the range)")
        args.start, args.end = norm_date(args.start), norm_date(args.end)
        targets, stats = enumerate_targets(args.start, args.end)

    if args.dry_run:
        return run_dry(args, targets, stats, state, data_dir)
    return run_fetch(args, targets, state, state_path, data_dir, log_dir)


if __name__ == "__main__":
    sys.exit(main())
