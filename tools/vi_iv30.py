# -*- coding: utf-8 -*-
"""日経VIの終値と、残存30日に換算したATM IVを突き合わせる(検証用)。

【なぜ作ったか】
2026年12月1日の記事で、日経VIの終値とオプションのATM IVを並べ、
「終値が当日の安値ちょうどの日だけ日経VIが低く出る」と書いた。
ところが手前の限月をそのまま使っていたため、残存日数が7〜39日まで動いており、
12月18日に数え直したところ残15〜24日の帯では符号が逆になった。
2つのグループで残存日数の分布そのものが違い、現象の差ではなく
残存日数の構成の差を見ていた。訂正済み。

そこで残存日数をそろえる。JPXはウィークリーも清算値段を出しているので、
どの営業日も残30日を前後から挟める。

【やり方】
  1. 限月ごとに、現値にいちばん近い行使価格のコールとプットのIVを平均してATM IVとする
  2. 分散(σ^2 × T)に直す。Tは残存日数/365
  3. 30日を挟む2つの限月の分散を線形補間し、σ30 = sqrt(v30 / (30/365)) に戻す
  4. 日経VIの終値から引く

【読むときの注意】
  日経VIはスキューを含む計算(OTMプットの値段が効く)なので、
  ATM IVより高く出るのがふつう。水準の差そのものには意味がない。
  見るのは「その差が日によってどう動くか」だけ。

【入力】
  data/settle_YYYYMMDD.csv  と、日経の公式CSV(日経平均・日経VI)

【使い方】
  python tools/vi_iv30.py              計算して private/vi_iv30_history.csv に書く
  python tools/vi_iv30.py --quiet      明細を出さない
"""
from __future__ import annotations

import argparse
import csv
import glob
import io
import os
import re
import statistics as st
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(ROOT, "private", "vi_iv30_history.csv")
TARGET_DAYS = 30
NK_URL = "https://indexes.nikkei.co.jp/nkave/historical/nikkei_stock_average_daily_jp.csv"
VI_URL = "https://indexes.nikkei.co.jp/nkave/historical/nikkei_stock_average_vi_daily_jp.csv"


def fetch_nikkei(url: str) -> dict[str, tuple[float, float, float, float]]:
    """日経の公式CSV(Shift_JIS)を {YYYYMMDD: (終値, 始値, 高値, 安値)} で返す。"""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        text = r.read().decode("shift_jis", "ignore")
    out = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 5:
            continue
        try:
            out[row[0].replace("/", "")] = (float(row[1]), float(row[2]),
                                            float(row[3]), float(row[4]))
        except ValueError:
            continue
    return out


def atm_iv(rows: list[dict], spot: float) -> float | None:
    """現値にいちばん近い行使価格の、コールとプットのIVの平均(%)。"""
    ivs = []
    for t in ("C", "P"):
        side = [r for r in rows if r["type"] == t and r.get("iv")]
        if not side:
            return None
        near = min(side, key=lambda r: abs(float(r["strike"]) - spot))
        ivs.append(float(near["iv"]) * 100)
    return sum(ivs) / len(ivs)


def iv30_of(path: str, spot: float, min_quotes: int = 40) -> tuple[float, int, int] | None:
    """残存30日に換算したATM IV。戻り値 (IV30, 手前の残日数, 後ろの残日数)。"""
    rows = [r for r in csv.DictReader(open(path, encoding="utf-8")) if r.get("iv")]
    if not rows:
        return None
    by_exp: dict[str, list[dict]] = {}
    for r in rows:
        by_exp.setdefault(r["expiry"], []).append(r)

    pts = []   # (残日数, ATM IV)
    for exp, sub in by_exp.items():
        try:
            d = int(sub[0]["days"])
        except (ValueError, KeyError):
            continue
        # 残り数日は値がはねるので使わない。銘柄数が少ない限月も外す。
        if d < 5 or len(sub) < min_quotes:
            continue
        v = atm_iv(sub, spot)
        if v is not None and 1.0 < v < 300.0:
            pts.append((d, v))
    if not pts:
        return None
    # 同じ残日数に複数(ラージとウィークリーが同日)あるときは平均する
    merged: dict[int, list[float]] = {}
    for d, v in pts:
        merged.setdefault(d, []).append(v)
    pts = sorted((d, sum(vs) / len(vs)) for d, vs in merged.items())

    lo = [p for p in pts if p[0] <= TARGET_DAYS]
    hi = [p for p in pts if p[0] >= TARGET_DAYS]
    if not lo or not hi:
        return None
    d1, v1 = lo[-1]
    d2, v2 = hi[0]
    if d1 == d2:
        return v1, d1, d2
    # 分散(σ^2 T)で線形補間する
    t1, t2, tt = d1 / 365.0, d2 / 365.0, TARGET_DAYS / 365.0
    var1, var2 = (v1 / 100) ** 2 * t1, (v2 / 100) ** 2 * t2
    var = var1 + (var2 - var1) * (tt - t1) / (t2 - t1)
    if var <= 0:
        return None
    return (var / tt) ** 0.5 * 100, d1, d2


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    nk = fetch_nikkei(NK_URL)
    vi = fetch_nikkei(VI_URL)

    out = []
    for path in sorted(glob.glob(os.path.join(DATA, "settle_*.csv"))):
        d = re.search(r"settle_(\d{8})", path).group(1)
        if d not in nk or d not in vi:
            continue
        got = iv30_of(path, nk[d][0])
        if got is None:
            continue
        iv30, d1, d2 = got
        close, _o, _h, low = vi[d]
        out.append({"date": d, "spot": round(nk[d][0], 2),
                    "vi_close": close, "iv30": round(iv30, 2),
                    "spread": round(close - iv30, 2),
                    "near_days": d1, "far_days": d2,
                    "close_eq_low": int(close == low)})
    if not out:
        print("計算できる日がありませんでした。")
        return

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()))
        w.writeheader()
        w.writerows(out)

    sp = [r["spread"] for r in out]
    print(f"対象 {len(out)}営業日 ({out[0]['date']} 〜 {out[-1]['date']})")
    print(f"日経VI終値 - 30日換算ATM IV   中央値 {st.median(sp):+.2f} / "
          f"平均 {st.mean(sp):+.2f} / 最大 {max(sp):+.2f} / 最小 {min(sp):+.2f}")
    print("※日経VIはスキューを含むぶん高く出る。水準そのものではなく、日による動きを見る。")

    eq = [r["spread"] for r in out if r["close_eq_low"]]
    ne = [r["spread"] for r in out if not r["close_eq_low"]]
    print()
    if eq and ne:
        print(f"終値が当日の安値ちょうど  n={len(eq):3d}  中央値 {st.median(eq):+.2f}")
        print(f"それ以外                  n={len(ne):3d}  中央値 {st.median(ne):+.2f}")
        print(f"差 {st.median(eq) - st.median(ne):+.2f} ポイント")
        d_eq = [r["near_days"] for r in out if r["close_eq_low"]]
        d_ne = [r["near_days"] for r in out if not r["close_eq_low"]]
        print(f"(補間に使った手前の残日数の中央値: {st.median(d_eq):.0f}日 と "
              f"{st.median(d_ne):.0f}日 — 30日に換算済みなので、"
              f"ここが違っていても比較は成り立つ)")

    if not args.quiet:
        print("\n 日付      日経VI  IV30   差    補間に使った残日数  終値=安値")
        for r in out:
            print("  %s  %5.2f  %5.2f  %+6.2f   %2d日と%2d日       %s"
                  % (r["date"], r["vi_close"], r["iv30"], r["spread"],
                     r["near_days"], r["far_days"], "★" if r["close_eq_low"] else ""))
    print(f"\n出力: {OUT}")


if __name__ == "__main__":
    main()
