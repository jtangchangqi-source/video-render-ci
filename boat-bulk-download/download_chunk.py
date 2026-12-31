#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ボートレース公式 日次LZH 一括取得 (GitHub Actions チャンク実行用)

download_serial.py の配置規則・URL規則をそのまま使い、半月単位チャンクを
1ジョブで逐次取得する。ペースはオーナー指示 (2026-12-31) により
間隔1秒・チャンク並行 (Actions マトリクス) で最大化する。

ポリシー:
  - チャンク内は逐次アクセス、リクエスト開始間隔は最低1秒
  - HTTP 401/403/429 を受けたらそのチャンクだけ即停止し、状態を残して
    終了コード3で終わる (全体は止めない。止まったチャンクは後で再実行)
  - HTTP 404 は欠けとして記録して継続
  - 取得した LZH は展開可能性で完全性を検証する (lhafile が使えない
    環境では LZH ヘッダの method 標識で代替し verify=header と記録。
    最終の完全検証は回収後にローカルで行う)
  - 状態は state_<chunk>.json に1ファイルごとに原子的に書き出す
  - 成果物は out/raw/<era>/<filename> に置き、最後に bulk_<chunk>.tar.gz 化

使い方:
  python3 download_chunk.py --keys-csv boat_bulk_keys.csv \
      --chunk 2007-03-H1 --interval 1.0 --work-dir work
  --state-in に前回状態を渡すと ok/missing404 を引き継いで再開する。
"""
import argparse
import csv
import json
import os
import sys
import tarfile
import time
import urllib.request
import urllib.error

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
MIN_INTERVAL = 1.0
MAX_CONSECUTIVE_FAILURES = 10

try:
    import lhafile
    HAVE_LHA = True
except Exception:
    HAVE_LHA = False


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def chunk_of(date_iso):
    y, m, d = date_iso.split("-")
    return f"{y}-{m}-{'H1' if int(d) <= 15 else 'H2'}"


def verify_lzh(path):
    """(ok, method) を返す。method: lha=展開確認済 / header=標識のみ。"""
    if HAVE_LHA:
        try:
            lha = lhafile.Lhafile(path)
            infos = lha.infolist()
            if not infos:
                return False, "lha-empty"
            # 先頭エントリを実際に読み切って CRC 的な破損を検出する
            data = lha.read(infos[0].filename)
            if data is None:
                return False, "lha-read"
            return True, "lha"
        except Exception:
            return False, "lha-error"
    try:
        with open(path, "rb") as f:
            head = f.read(64)
        # LZH ヘッダ: 先頭1バイト=ヘッダ長, 2バイト目から method ("-lh5-" 等)
        if len(head) > 7 and head[2:3] == b"-" and head[3:5] == b"lh":
            return True, "header"
        return False, "header-ng"
    except Exception:
        return False, "header-error"


def save_state(path, state):
    state["updated_at"] = now_str()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--keys-csv", required=True)
    ap.add_argument("--chunk", required=True, help="例: 2007-03-H1")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--work-dir", default="work")
    ap.add_argument("--state-in", default="",
                    help="前回の state_<chunk>.json (再実行時の引き継ぎ)")
    args = ap.parse_args()
    if args.interval < MIN_INTERVAL:
        ap.error(f"--interval は最低 {MIN_INTERVAL} 秒")

    out_dir = os.path.join(args.work_dir, "out")
    raw_root = os.path.join(out_dir, "raw")
    os.makedirs(raw_root, exist_ok=True)
    state_path = os.path.join(out_dir, f"state_{args.chunk}.json")

    state = {"chunk": args.chunk, "created_at": now_str(), "updated_at": "",
             "status": "RUNNING", "ok": [], "missing404": [], "failed": [],
             "blocked": None, "sizes": {}}
    if args.state_in and os.path.exists(args.state_in):
        with open(args.state_in, encoding="utf-8") as f:
            prev = json.load(f)
        for k in ("ok", "missing404"):
            state[k] = list(prev.get(k, []))
        state["sizes"] = dict(prev.get("sizes", {}))
        print(f"resume: prev ok={len(state['ok'])} "
              f"missing404={len(state['missing404'])}", flush=True)
    done = set(state["ok"]) | set(state["missing404"])

    with open(args.keys_csv, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f)
                if chunk_of(r["date"]) == args.chunk
                and r["status"] == "remaining" and r["key"] not in done]
    rows.sort(key=lambda r: (r["date"], r["kind"]))
    print(f"chunk {args.chunk}: targets={len(rows)} interval={args.interval}",
          flush=True)
    save_state(state_path, state)

    last_request_at = 0.0
    consecutive_failures = 0
    exit_code = 0
    for r in rows:
        raw = os.path.join(raw_root, r["era"], r["filename"])
        os.makedirs(os.path.dirname(raw), exist_ok=True)
        if os.path.exists(raw) and os.path.getsize(raw) > 0:
            state["ok"].append(r["key"])
            state["sizes"][r["key"]] = os.path.getsize(raw)
            save_state(state_path, state)
            continue
        wait = args.interval - (time.time() - last_request_at)
        if last_request_at and wait > 0:
            time.sleep(wait)
        last_request_at = time.time()
        req = urllib.request.Request(r["url"], headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            tmp = raw + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, raw)
            ok, method = verify_lzh(raw)
            if not ok:
                os.remove(raw)
                consecutive_failures += 1
                state["failed"].append(
                    {"key": r["key"], "reason": f"verify:{method}",
                     "at": now_str()})
                print(f"FAIL {r['key']} verify={method}", flush=True)
            else:
                state["ok"].append(r["key"])
                state["sizes"][r["key"]] = len(data)
                consecutive_failures = 0
                print(f"OK {r['key']} {len(data)}B verify={method}",
                      flush=True)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                state["missing404"].append(r["key"])
                consecutive_failures = 0
                print(f"MISSING404 {r['key']}", flush=True)
            elif e.code in (401, 403, 429):
                state["blocked"] = {"at": now_str(), "epoch": time.time(),
                                     "status": e.code, "url": r["url"],
                                     "key": r["key"]}
                state["status"] = "BLOCKED"
                save_state(state_path, state)
                print(f"BLOCKED: HTTP {e.code} at {r['key']} — チャンク停止",
                      flush=True)
                exit_code = 3
                break
            else:
                consecutive_failures += 1
                state["failed"].append({"key": r["key"],
                                        "reason": f"HTTP {e.code}",
                                        "at": now_str()})
                print(f"FAIL {r['key']} HTTP {e.code}", flush=True)
        except Exception as e:
            consecutive_failures += 1
            state["failed"].append({"key": r["key"],
                                    "reason": str(e)[:200], "at": now_str()})
            print(f"FAIL {r['key']} {e}", flush=True)
        save_state(state_path, state)
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            state["status"] = "STOPPED_FAILURES"
            save_state(state_path, state)
            print("STOPPED: 連続失敗上限でチャンク停止", flush=True)
            exit_code = 4
            break
    else:
        state["status"] = "COMPLETED"

    if exit_code == 0 and state["status"] == "RUNNING":
        state["status"] = "COMPLETED"
    save_state(state_path, state)

    tar_path = os.path.join(out_dir, f"bulk_{args.chunk}.tar.gz")
    with tarfile.open(tar_path, "w:gz") as tar:
        if os.path.isdir(raw_root):
            tar.add(raw_root, arcname="raw")
    print(f"DONE chunk={args.chunk} ok={len(state['ok'])} "
          f"missing404={len(state['missing404'])} "
          f"failed={len(state['failed'])} status={state['status']} "
          f"exit={exit_code}", flush=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
