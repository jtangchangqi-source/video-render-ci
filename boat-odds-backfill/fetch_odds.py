#!/usr/bin/env python3
"""ボートレース公式オッズ 発走前前方蓄積フェッチャー.

公式サイト (boatrace.jp) の公開オッズページを通常アクセスで取得し、
発走締切の数分前にオッズスナップショットを蓄積する。

ポリシー:
- 通常のブラウザUA、リクエスト間隔は最低2秒 (既定3秒)。403等で拒否されたら
  その時点で全体を停止し、回避行為は一切しない。
- 取得するのは公開オッズページのみ。投票機能には一切触れない。

使い方:
  python3 fetch_odds.py --mode schedule          # 当日スケジュール表示
  python3 fetch_odds.py --mode poll              # 締切窓に入った未取得レースを取得 (cron用)
  python3 fetch_odds.py --mode capture --jcd 20 --rno 5   # 1レース手動取得
  python3 fetch_odds.py --mode poll --pages oddstf,odds3t  # 券種を限定して取得
  python3 fetch_odds.py --mode ingest            # ブラウザ取り込み口 (第2経路・ネットワーク不使用)

経路構成 (3段フォールバックの考え方を本用途向けに2経路化。DESIGN.md §11):
- 第1経路 (script): 本スクリプトの requests 取得。403等の拒否で経路単独停止。
- 第2経路 (browser): 実ブラウザで保存したHTMLを browser_inbox/<hd>/ から
  取り込む (ingest)。第1経路の停止状態と無関係に独立に動く。
"""
import argparse
import csv
import gzip
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from lxml import html as LH

JST = timezone(timedelta(hours=9))
BASE = "https://www.boatrace.jp/owpc/pc/race"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs"
INBOX_DIR = ROOT / "browser_inbox"

VENUES = {
    "01": "桐生", "02": "戸田", "03": "江戸川", "04": "平和島", "05": "多摩川",
    "06": "浜名湖", "07": "蒲郡", "08": "常滑", "09": "津", "10": "三国",
    "11": "びわこ", "12": "住之江", "13": "尼崎", "14": "鳴門", "15": "丸亀",
    "16": "児島", "17": "宮島", "18": "徳山", "19": "下関", "20": "若松",
    "21": "芦屋", "22": "福岡", "23": "唐津", "24": "大村",
}

# ページ種別: (URLパス, 券種キー)
ODDS_PAGES = [
    ("oddstf", "tf"),    # 単勝・複勝
    ("odds2tf", "2tf"),  # 2連単・2連複
    ("odds3t", "3t"),    # 3連単
    ("odds3f", "3f"),    # 3連複
    ("oddsk", "k"),      # 拡連複
]
EXPECTED_COUNTS = {
    "tansho": 6, "fukusho": 6, "rentan2": 30, "renfuku2": 15,
    "rentan3": 120, "renfuku3": 20, "kakurenfuku": 15,
}
# ページキー -> そのページから得られる券種キー
PAGE_BET_TYPES = {
    "tf": ("tansho", "fukusho"),
    "2tf": ("rentan2", "renfuku2"),
    "3t": ("rentan3",),
    "3f": ("renfuku3",),
    "k": ("kakurenfuku",),
}


def select_odds_pages(pages_arg):
    """--pages (URLパス名のカンマ区切り) -> 対象の ODDS_PAGES サブリスト.

    未指定 (None) なら従来どおり全5ページ。未知のパス名は ValueError。
    """
    if pages_arg is None:
        return list(ODDS_PAGES)
    wanted = [p.strip() for p in pages_arg.split(",") if p.strip()]
    known = {path for path, _ in ODDS_PAGES}
    unknown = [p for p in wanted if p not in known]
    if unknown:
        raise ValueError(
            f"unknown --pages entries: {unknown} (known: {sorted(known)})")
    if not wanted:
        raise ValueError("--pages must name at least one page")
    return [(path, key) for path, key in ODDS_PAGES if path in set(wanted)]


class FetchStopped(Exception):
    """アクセス拒否などで全体停止すべき事態."""


class Http:
    def __init__(self, interval=3.0, min_interval=2.0):
        # min_interval は呼び出し側のポリシー下限。前方蓄積は既定の2秒。
        # 過去バックフィルはオーナー承認済みの1秒 (backfill_odds が明示する)。
        if interval < min_interval:
            raise ValueError(
                f"interval must be >= {min_interval} seconds (policy)")
        self.interval = interval
        self.last = 0.0
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA})
        self.n_ok = 0
        self.n_ng = 0

    def get(self, url):
        last_err = None
        for attempt in range(3):
            wait = self.interval - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            try:
                r = self.session.get(url, timeout=30)
            except requests.RequestException as e:
                # プロキシの一時切断等はバックオフして再試行 (回避行為ではない)
                self.last = time.time()
                last_err = e
                if attempt < 2:
                    time.sleep(10 * (attempt + 1))
                continue
            self.last = time.time()
            if r.status_code == 403:
                self.n_ng += 1
                raise FetchStopped(f"HTTP 403 for {url} -- stopping, no evasion")
            if r.status_code != 200:
                self.n_ng += 1
                raise FetchStopped(f"HTTP {r.status_code} for {url}")
            self.n_ok += 1
            r.encoding = "utf-8"
            return r.text
        self.n_ng += 1
        raise FetchStopped(f"network error after retries: {last_err}")



def _doc(html_text):
    if isinstance(html_text, str):
        html_text = html_text.encode("utf-8")
    return LH.fromstring(html_text)


# ---------- HTML table grid expansion ----------

def table_grid(table):
    """rowspan/colspan を展開した文字列グリッドを返す."""
    grid, carry = [], {}
    for tr in table.xpath(".//tr"):
        row, col, ci = [], 0, 0
        cells = tr.xpath("./th|./td")
        while ci < len(cells) or col in carry:
            if col in carry:
                txt, rem = carry[col]
                row.append(txt)
                if rem <= 1:
                    del carry[col]
                else:
                    carry[col] = (txt, rem - 1)
                col += 1
                continue
            if ci >= len(cells):
                break
            c = cells[ci]
            ci += 1
            txt = " ".join(c.text_content().split())
            rs = int(c.get("rowspan") or 1)
            cs = int(c.get("colspan") or 1)
            for k in range(cs):
                row.append(txt)
                if rs > 1:
                    carry[col + k] = (txt, rs - 1)
            col += cs
        grid.append(row)
    return grid


def parse_deadlines(html_text):
    """table0 から {rno: 'HH:MM'} を返す."""
    doc = _doc(html_text)
    for t in doc.xpath("//table"):
        g = table_grid(t)
        if len(g) >= 2 and g[1] and "締切" in g[1][0]:
            out = {}
            for v in g[1]:
                if re.fullmatch(r"\d{1,2}:\d{2}", v or ""):
                    out[len(out) + 1] = v
            if out:
                return out
    return {}


def _num_or_range(v):
    """'3.1' -> (3.1, 3.1) / '1.0-2.1' -> (1.0, 2.1) / それ以外 None."""
    if v is None:
        return None
    v = v.strip()
    # 1000倍以上は '1492' のように小数点なしで表示される
    m = re.fullmatch(r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)", v)
    if m:
        return (float(m.group(1)), float(m.group(2)))
    if re.fullmatch(r"\d+(?:\.\d+)?", v):
        f = float(v)
        return (f, f)
    return None


def parse_tf(html_text):
    """単勝・複勝ページ -> (tansho{}, fukusho{})."""
    doc = _doc(html_text)
    tables = doc.xpath("//table")
    tansho, fukusho = {}, {}
    for t in tables[1:]:
        g = table_grid(t)
        if not g:
            continue
        header = "".join(g[0])
        target = tansho if "単勝" in header else fukusho if "複勝" in header else None
        if target is None:
            continue
        for row in g[1:]:
            if row and re.fullmatch(r"[1-6]", row[0]):
                val = _num_or_range(row[-1])
                if val:
                    target[row[0]] = val
    return tansho, fukusho


def parse_block_matrix(html_text, table_idx, cols, sort_combo):
    """ブロック行列 (3連単/3連複/2連単) を {combo: (min,max)} にする.

    cols=3: ブロック先頭が1着(または最小艇)、行は (相手1, 相手2, オッズ)
    cols=2: ブロック先頭が1着、行は (相手, オッズ)
    """
    doc = _doc(html_text)
    tables = doc.xpath("//table")
    if len(tables) <= table_idx:
        return {}
    g = table_grid(tables[table_idx])
    if not g:
        return {}
    out = {}
    nblocks = len(g[0]) // cols
    for b in range(nblocks):
        head = g[0][b * cols]
        if not re.fullmatch(r"[1-6]", head or ""):
            continue
        first = int(head)
        for row in g[1:]:
            base = b * cols
            if len(row) <= base + cols - 1:
                continue
            parts = row[base:base + cols]
            if cols == 3:
                if not (re.fullmatch(r"[1-6]", parts[0] or "") and
                        re.fullmatch(r"[1-6]", parts[1] or "")):
                    continue
                combo = [first, int(parts[0]), int(parts[1])]
                val = _num_or_range(parts[2])
            else:
                if not re.fullmatch(r"[1-6]", parts[0] or ""):
                    continue
                combo = [first, int(parts[0])]
                val = _num_or_range(parts[1])
            if val is None:
                continue
            if sort_combo:
                key = "=".join(str(x) for x in sorted(combo))
            else:
                key = "-".join(str(x) for x in combo)
            out[key] = val
    return out


def parse_triangular(html_text, table_idx):
    """三角行列 (2連複/拡連複) を {'i=j': (min,max)} にする."""
    doc = _doc(html_text)
    tables = doc.xpath("//table")
    if len(tables) <= table_idx:
        return {}
    g = table_grid(tables[table_idx])
    out = {}
    for row in g[1:]:
        if not row or not re.fullmatch(r"[1-6]", row[0] or ""):
            continue
        j = int(row[0])
        vals = []
        for i in range(1, j):
            pos = 2 * (i - 1) + 1
            v = _num_or_range(row[pos]) if pos < len(row) else None
            vals.append(v)
        if any(v is None for v in vals):  # フォールバック: 値だけ順に拾う
            found = [x for x in (_num_or_range(c) for c in row[1:]) if x]
            if len(found) == j - 1:
                vals = found
        for i, v in enumerate(vals, start=1):
            if v is not None:
                out[f"{i}={j}"] = v
    return out


def parse_race_odds(pages):
    """取得したページ分のHTML dict -> オッズ dict と件数.

    pages に含まれるページ種別だけを対象にする (未取得の券種は記録しない)。
    """
    odds = {}
    if "tf" in pages:
        tansho, fukusho = parse_tf(pages["tf"])
        odds["tansho"] = tansho
        odds["fukusho"] = fukusho
    if "2tf" in pages:
        odds["rentan2"] = parse_block_matrix(pages["2tf"], 1, 2, sort_combo=False)
        odds["renfuku2"] = parse_triangular(pages["2tf"], 2)
    if "3t" in pages:
        odds["rentan3"] = parse_block_matrix(pages["3t"], 1, 3, sort_combo=False)
    if "3f" in pages:
        odds["renfuku3"] = parse_block_matrix(pages["3f"], 1, 3, sort_combo=True)
    if "k" in pages:
        odds["kakurenfuku"] = parse_triangular(pages["k"], 1)
    counts = {k: len(v) for k, v in odds.items()}
    return odds, counts


# ---------- storage ----------

def day_paths(hd):
    return {
        "jsonl": DATA_DIR / f"odds_{hd}.jsonl",
        "csv": DATA_DIR / f"odds_flat_{hd}.csv",
        "captured": DATA_DIR / f"captured_{hd}.json",
        "schedule": DATA_DIR / f"schedule_{hd}.json",
        "rawdir": DATA_DIR / f"raw_{hd}",
        "log": LOG_DIR / f"fetch_{hd}.log",
    }


def load_captured(hd):
    p = day_paths(hd)["captured"]
    if p.exists():
        return set(json.loads(p.read_text()))
    return set()


def save_captured(hd, s):
    day_paths(hd)["captured"].write_text(json.dumps(sorted(s)))


def log_event(hd, event):
    p = day_paths(hd)["log"]
    p.parent.mkdir(parents=True, exist_ok=True)
    event = {"ts": datetime.now(JST).isoformat(timespec="seconds"), **event}
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")
    print(json.dumps(event, ensure_ascii=False))


def append_record(hd, record):
    paths = day_paths(hd)
    paths["jsonl"].parent.mkdir(parents=True, exist_ok=True)
    with paths["jsonl"].open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    # フラットCSVを再生成 (1日分は最大でも数万行なので全量再生成で十分)
    rows = []
    for line in paths["jsonl"].read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        for bet, combos in rec["odds"].items():
            for combo, (lo, hi) in combos.items():
                rows.append({
                    "date": rec["date"], "jcd": rec["jcd"], "venue": rec["venue"],
                    "rno": rec["rno"], "deadline": rec["deadline"],
                    "fetched_at": rec["fetched_at"],
                    "minutes_before_deadline": rec["minutes_before_deadline"],
                    "snapshot_type": rec["snapshot_type"],
                    "bet_type": bet, "combo": combo,
                    "odds_min": lo, "odds_max": hi,
                })
    with paths["csv"].open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


# ---------- ブラウザ取り込み口 (第2経路) ----------

BROWSER_FILE_RE = re.compile(
    r"^(\d{2})_(\d{1,2})_(oddstf|odds2tf|odds3t|odds3f|oddsk)\.html$")
BROWSER_RACELIST_RE = re.compile(r"^(\d{2})_racelist\.html$")


def _schedule_cache_venues(hd):
    """スケジュールキャッシュ (取得済みファイル) から締切表を読む.

    ネットワークにはアクセスしない。キャッシュが無ければ空 dict。
    """
    p = day_paths(hd)["schedule"]
    if p.exists():
        return json.loads(p.read_text()).get("venues", {})
    return {}


def ingest_browser(hd, selected_pages=None):
    """browser_inbox/<hd>/ に置かれたHTMLを第1経路と同じ形式で記録する.

    実ブラウザの通常アクセスでオッズページを保存し、この取り込み口で
    パース・件数検証・JSONL追記までを行う分担 (DESIGN.md §11)。
    ネットワークには一切アクセスしないため、第1経路 (スクリプト) が
    403 で停止している状態でも独立に動作する。逆に本経路の失敗
    (締切不明・パース不能) はレース単位で記録して次へ進み、全体は止めない。

    インボックスの命名規則:
      {jcd}_{rno:02d}_{ページ種別}.html   例: 20_05_oddstf.html / 20_05_odds3t.html
      {jcd}_racelist.html                 任意。同梱があれば締切表はこちらを優先
    取得時刻 (fetched_at) はファイルの更新時刻 = ブラウザが保存した時刻とする。
    取得済み台帳にあるレースは二重記録を避けるためスキップする。
    """
    if selected_pages is None:
        selected_pages = ODDS_PAGES
    wanted_paths = {path for path, _ in selected_pages}
    path_to_key = dict(ODDS_PAGES)
    inbox = INBOX_DIR / hd
    result = {"ingested": 0, "skipped_captured": 0, "failed": 0,
              "races_seen": 0}
    if not inbox.is_dir():
        log_event(hd, {"event": "browser_ingest_empty",
                       "reason": "no inbox dir"})
        return result
    venues = _schedule_cache_venues(hd)
    race_files = {}
    for f in sorted(inbox.iterdir()):
        m = BROWSER_RACELIST_RE.match(f.name)
        if m:
            dl = parse_deadlines(
                f.read_text(encoding="utf-8", errors="replace"))
            if dl:
                venues[m.group(1)] = {str(k): v for k, v in dl.items()}
            continue
        m = BROWSER_FILE_RE.match(f.name)
        if m and m.group(3) in wanted_paths:
            race_files.setdefault((m.group(1), int(m.group(2))), {})[
                m.group(3)] = f
    captured = load_captured(hd)
    date = datetime.strptime(hd, "%Y%m%d").replace(tzinfo=JST)
    for (jcd, rno), files in sorted(race_files.items()):
        result["races_seen"] += 1
        key = f"{jcd}-{rno}"
        if key in captured:
            result["skipped_captured"] += 1
            log_event(hd, {"event": "browser_ingest_skip", "jcd": jcd,
                           "rno": rno, "reason": "already_captured"})
            continue
        deadline_str = venues.get(jcd, {}).get(str(rno))
        if not deadline_str:
            result["failed"] += 1
            log_event(hd, {"event": "browser_ingest_failed", "jcd": jcd,
                           "rno": rno, "reason": "deadline_unknown"})
            continue
        pages, urls = {}, []
        fetched_at = None
        for path_key, f in files.items():
            pages[path_to_key[path_key]] = f.read_text(
                encoding="utf-8", errors="replace")
            urls.append(f"{BASE}/{path_key}?rno={rno}&jcd={jcd}&hd={hd}")
            mt = datetime.fromtimestamp(f.stat().st_mtime, JST)
            fetched_at = mt if fetched_at is None else max(fetched_at, mt)
        odds, counts = parse_race_odds(pages)
        expected = {bet: EXPECTED_COUNTS[bet]
                    for path_key in files
                    for bet in PAGE_BET_TYPES[path_to_key[path_key]]}
        bad = {k: (counts.get(k), v) for k, v in expected.items()
               if counts.get(k) != v}
        dl = datetime.strptime(deadline_str, "%H:%M").replace(
            year=date.year, month=date.month, day=date.day, tzinfo=JST)
        mins = round((dl - fetched_at).total_seconds() / 60, 1)
        record = {
            "date": hd, "jcd": jcd, "venue": VENUES.get(jcd, "?"),
            "rno": rno, "deadline": deadline_str,
            "fetched_at": fetched_at.isoformat(timespec="seconds"),
            "minutes_before_deadline": mins,
            "snapshot_type": "pre" if mins >= 0 else "post_grace",
            "source_route": "browser",
            "odds": {bt: {c: list(v) for c, v in combos.items()}
                     for bt, combos in odds.items()},
            "counts": counts, "count_check_ok": not bad,
            "source_urls": urls,
            "browser_files": sorted(f.name for f in files.values()),
        }
        # 生HTMLをgzipで保存 (第1経路と同じ監査形式)
        paths = day_paths(hd)
        paths["rawdir"].mkdir(parents=True, exist_ok=True)
        raw_path = paths["rawdir"] / f"{jcd}_{rno:02d}.html.gz"
        with gzip.open(raw_path, "wt", encoding="utf-8") as fp:
            for pkey, page in pages.items():
                fp.write(f"\n<!-- ===== {pkey} ===== -->\n")
                fp.write(page)
        append_record(hd, record)
        captured.add(key)
        save_captured(hd, captured)
        result["ingested"] += 1
        log_event(hd, {
            "event": "browser_ingested", "jcd": jcd, "rno": rno,
            "deadline": deadline_str,
            "minutes_before_deadline": mins,
            "snapshot_type": record["snapshot_type"],
            "counts": counts, "count_check_ok": not bad,
            "count_mismatch": bad or None,
        })
    log_event(hd, {"event": "browser_ingest_done", **result})
    return result


# ---------- core actions ----------

def get_schedule(http, hd, max_age_min=30):
    """当日の {jcd: {rno: 'HH:MM'}} を返す。キャッシュが新しければ再利用."""
    p = day_paths(hd)["schedule"]
    if p.exists():
        cached = json.loads(p.read_text())
        age = (datetime.now(JST) -
               datetime.fromisoformat(cached["fetched_at"])).total_seconds()
        if age < max_age_min * 60:
            return cached["venues"]
    index = http.get(f"{BASE}/index")
    jcds = sorted(set(re.findall(r"jcd=(\d{2})", index)))
    venues = {}
    for jcd in jcds:
        page = http.get(f"{BASE}/racelist?rno=1&jcd={jcd}&hd={hd}")
        dl = parse_deadlines(page)
        if dl:
            venues[jcd] = {str(k): v for k, v in dl.items()}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(
        {"fetched_at": datetime.now(JST).isoformat(timespec="seconds"),
         "venues": venues}, ensure_ascii=False, indent=1))
    return venues


def capture_race(http, hd, jcd, rno, deadline_str, selected_pages=None):
    if selected_pages is None:
        selected_pages = ODDS_PAGES
    now = datetime.now(JST)
    date = datetime.strptime(hd, "%Y%m%d").replace(tzinfo=JST)
    dl = datetime.strptime(deadline_str, "%H:%M").replace(
        year=date.year, month=date.month, day=date.day, tzinfo=JST)
    pages, urls = {}, []
    for path_key, key in selected_pages:
        url = f"{BASE}/{path_key}?rno={rno}&jcd={jcd}&hd={hd}"
        pages[key] = http.get(url)
        urls.append(url)
    odds, counts = parse_race_odds(pages)
    expected = {bet: EXPECTED_COUNTS[bet]
                for _, key in selected_pages
                for bet in PAGE_BET_TYPES[key]}
    bad = {k: (counts.get(k), v) for k, v in expected.items()
           if counts.get(k) != v}
    mins = round((dl - now).total_seconds() / 60, 1)
    record = {
        "date": hd, "jcd": jcd, "venue": VENUES.get(jcd, "?"), "rno": rno,
        "deadline": deadline_str, "fetched_at": now.isoformat(timespec="seconds"),
        "minutes_before_deadline": mins,
        "snapshot_type": "pre" if mins >= 0 else "post_grace",
        "source_route": "script",
        "odds": {bt: {c: list(v) for c, v in combos.items()}
                 for bt, combos in odds.items()},
        "counts": counts, "count_check_ok": not bad,
        "source_urls": urls,
    }
    # 生HTMLをgzipで保存 (監査用)
    paths = day_paths(hd)
    paths["rawdir"].mkdir(parents=True, exist_ok=True)
    raw_path = paths["rawdir"] / f"{jcd}_{rno:02d}.html.gz"
    with gzip.open(raw_path, "wt", encoding="utf-8") as f:
        for key, page in pages.items():
            f.write(f"\n<!-- ===== {key} ===== -->\n")
            f.write(page)
    append_record(hd, record)
    return record, bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["poll", "capture", "schedule",
                                       "ingest"],
                    default="poll")
    ap.add_argument("--hd", default=datetime.now(JST).strftime("%Y%m%d"))
    ap.add_argument("--jcd")
    ap.add_argument("--rno", type=int)
    ap.add_argument("--lead-minutes", type=float, default=4.0,
                    help="締切の何分前から取得窓を開くか")
    ap.add_argument("--grace-minutes", type=float, default=10.0,
                    help="締切後もこの分数までは未取得なら拾う")
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--pages", default=None,
                    help="取得するオッズページをURLパス名のカンマ区切りで限定 "
                         "(例: oddstf,odds3t)。未指定時は全5ページ")
    args = ap.parse_args()
    try:
        selected_pages = select_odds_pages(args.pages)
    except ValueError as e:
        ap.error(str(e))

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # poll / ingest の多重起動防止 (取得・追記に数分かかる場合があるため)
    lock_path = DATA_DIR / ".poll.lock"
    lock_fh = None
    if args.mode in ("poll", "ingest"):
        import fcntl
        lock_fh = lock_path.open("w")
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another poll run is active; exiting")
            return
    http = Http(interval=args.interval)
    hd = args.hd
    if args.mode == "ingest":
        # 第2経路 (ブラウザ取り込み口) はネットワークを使わないため、
        # 第1経路の停止状態と無関係にここで完結する。
        ingest_browser(hd, selected_pages=selected_pages)
        return
    try:
        venues = get_schedule(http, hd)
        if args.mode == "schedule":
            total = sum(len(v) for v in venues.values())
            print(f"venues={len(venues)} races={total}")
            for jcd, races in venues.items():
                times = [races[str(r)] for r in sorted(races, key=int)]
                print(f"  {jcd} {VENUES.get(jcd,'?')}: {len(races)}R "
                      f"{times[0]}-{times[-1]}")
            return
        captured = load_captured(hd)
        targets = []
        if args.mode == "capture":
            dl = venues.get(args.jcd, {}).get(str(args.rno))
            if not dl:
                print("deadline unknown for target race", file=sys.stderr)
                sys.exit(2)
            targets = [(args.jcd, args.rno, dl)]
        else:  # poll
            now = datetime.now(JST)
            date = datetime.strptime(hd, "%Y%m%d").replace(tzinfo=JST)
            for jcd, races in venues.items():
                for rno_s, dl_s in races.items():
                    key = f"{jcd}-{rno_s}"
                    if key in captured:
                        continue
                    dl = datetime.strptime(dl_s, "%H:%M").replace(
                        year=date.year, month=date.month, day=date.day,
                        tzinfo=JST)
                    delta = (dl - now).total_seconds() / 60
                    if -args.grace_minutes <= delta <= args.lead_minutes:
                        targets.append((jcd, int(rno_s), dl_s))
            log_event(hd, {"event": "poll_start", "targets": len(targets),
                           "already_captured": len(captured)})
        ok = ng = 0
        for jcd, rno, dl_s in sorted(targets):
            try:
                rec, bad = capture_race(http, hd, jcd, rno, dl_s,
                                        selected_pages=selected_pages)
                captured.add(f"{jcd}-{rno}")
                save_captured(hd, captured)
                ok += 1
                log_event(hd, {
                    "event": "captured", "jcd": jcd, "rno": rno,
                    "deadline": dl_s,
                    "minutes_before_deadline": rec["minutes_before_deadline"],
                    "snapshot_type": rec["snapshot_type"],
                    "counts": rec["counts"],
                    "count_check_ok": rec["count_check_ok"],
                    "count_mismatch": bad or None,
                })
            except FetchStopped:
                raise
            except Exception as e:  # 個別レースの失敗は記録して次へ
                ng += 1
                log_event(hd, {"event": "capture_failed", "jcd": jcd,
                               "rno": rno, "error": str(e)[:300]})
        log_event(hd, {"event": "run_done", "mode": args.mode, "ok": ok,
                       "ng": ng, "http_ok": http.n_ok, "http_ng": http.n_ng})
    except FetchStopped as e:
        # 停止は第1経路 (スクリプト) のみ。第2経路 (ブラウザ取り込み口) は
        # 独立に継続できるため、その旨をログに残す。
        log_event(hd, {"event": "stopped", "route": "script",
                       "reason": str(e),
                       "fallback_route": "browser_ingest"})
        sys.exit(3)


if __name__ == "__main__":
    main()
