"""GitHub Actions（またはPC）で動かす更新処理。

  python run_update.py daily            … 直近の結果を取り込み、今日・明日のページを書き出す
  python run_update.py grade            … グレード開催の結果と翌日の出走表だけ（ページの更新ボタン用）
  python run_update.py backfill --minutes 300 --since 2025-12-01
                                        … 過去の結果をさかのぼって取り込む（時間で区切って続きから）
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date, datetime, timedelta, timezone

import analysis as an
import kd_scraper as kd
import site_builder
import store

JST = timezone(timedelta(hours=9))


def today_jst() -> date:
    return datetime.now(JST).date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["daily", "backfill", "site", "grade"])
    ap.add_argument("--minutes", type=float, default=300)
    ap.add_argument("--since", default=None, help="backfill でさかのぼる最古の日 YYYY-MM-DD")
    a = ap.parse_args()

    if a.mode == "grade":  # ページの更新ボタン：グレード開催の結果と翌日の出走表だけ（数分で終わる）
        import grade
        print(grade.refresh(today_jst()))
        return

    con = store.connect()
    n = store.load_jsonl(con)
    print(f"保存済み {n} レースを読み込み")
    deadline = time.time() + a.minutes * 60
    today = today_jst()

    if a.mode == "daily":
        last = store.last_day(con)
        start = date.fromisoformat(last) - timedelta(days=1) if last else today - timedelta(days=7)
        # 予備（ウィンチケット）から取った日は、Kドリームスが戻ったら取り直す（30日前まで）
        wt = store.wt_first_day(con)
        if wt and not kd.down() and date.fromisoformat(wt) >= today - timedelta(days=30):
            start = min(start, date.fromisoformat(wt))
            print(f"予備から取った {wt} 以降のレースを Kドリームスから取り直します")
        store.collect(start, today, con, grades=("F1", "G"), log=print, deadline=deadline)
        try:  # 次の特別競輪（GP・GⅠ）を探す。失敗しても毎日の更新は止めない
            import special
            special.update(today)
        except Exception as e:
            print(f"特別競輪の確認でエラー：{e}")
        days = {r["date"] for r in store.load_races(con) if r["date"] >= start.isoformat()}
        store.dump_jsonl(con, days)
        n_added = store.progress.added
        try:  # 特別競輪の場の5年分がまだなら、ここでも集める（30分まで。残りは過去データの取り込みで続ける）
            before = {r["race_id"] for r in store.load_races(con)}
            special.collect_past(con, today, min(deadline, time.time() + 30 * 60))
        except Exception as e:
            print(f"特別競輪の場のさかのぼりでエラー：{e}")
        store.dump_jsonl(con, {r["date"] for r in store.load_races(con) if r["race_id"] not in before})
        print(f"{n_added} レース追加")
        mode_site = True
    elif a.mode == "backfill":
        since = date.fromisoformat(a.since) if a.since else today - timedelta(days=365)
        first = store.first_day(con)
        # 最古の日は途中で止まっている可能性があるので含めて見直す（取得済みは飛ばす）
        end = date.fromisoformat(first) if first else today - timedelta(days=1)
        # まず取り込み済みのレースに netkeirin の値（H・B回数、選手ID）を足す
        # （グレード開催のさかのぼりの時間を残すため、使うのは半分まで）
        enriched = store.enrich_missing(con, deadline=time.time() + a.minutes * 30)
        store.dump_jsonl(con, enriched)
        before = {r["race_id"] for r in store.load_races(con)}
        try:  # 特別競輪の場の5年分を先に（残り時間の半分まで）。終わればすぐ次へ
            import special
            special.collect_past(con, today, time.time() + (deadline - time.time()) / 2)
        except Exception as e:
            print(f"特別競輪の場のさかのぼりでエラー：{e}")
        if kd.down():  # 過去のレースは予備（ウィンチケット）からは取らない（印が記者の印にならないため）。戻ってから続ける
            print("Kドリームスがメンテナンス中のため、さかのぼりはお休みします")
            since = end + timedelta(days=1)
            deadline = time.time()
        if end < since:
            print("F1 は、さかのぼる日はもうありません")
        # グレード開催（9車立て）は F1 とは別に、どこまでさかのぼったかを races/grade_backfill.json に残す
        gstate = store.RACES_DIR / "grade_backfill.json"
        gs = json.loads(gstate.read_text(encoding="utf-8")) if gstate.exists() else {}
        gend = date.fromisoformat(gs["oldest"]) - timedelta(days=1) if gs.get("oldest") else today - timedelta(days=1)
        # グレードがまだ残っているときは、F1 に使うのは残り時間の半分まで（両方が少しずつ進むように）
        f1_deadline = time.time() + (deadline - time.time()) / 2 if gend >= since else deadline
        # 新しい日から古い日へ。開催一覧の確認も時間内に収める
        chunk_start = max(since, end - timedelta(days=30))
        while time.time() < f1_deadline and end >= since:
            store.collect(chunk_start, end, con, log=print, deadline=f1_deadline, newest_first=True)
            if time.time() >= f1_deadline:
                break
            end = chunk_start - timedelta(days=1)
            chunk_start = max(since, end - timedelta(days=30))
        while time.time() < deadline and gend >= since:
            gstart = max(since, gend - timedelta(days=14))
            store.collect(gstart, gend, con, grades=("G",), log=print, deadline=deadline, newest_first=True)
            if time.time() >= deadline:
                break  # 途中で止まった区間は次の回にもう一度見る（取り込み済みのレースは飛ばす）
            gs["oldest"] = gstart.isoformat()
            gstate.parent.mkdir(parents=True, exist_ok=True)
            gstate.write_text(json.dumps(gs, ensure_ascii=False), encoding="utf-8")
            print(f"グレード開催：{gstart} までさかのぼりました")
            gend = gstart - timedelta(days=1)
        if gend < since:
            print("グレード開催も、さかのぼる日はもうありません")
        new_days = {r["date"] for r in store.load_races(con) if r["race_id"] not in before}
        store.dump_jsonl(con, new_days)
        print(f"{len(new_days)} 日分を追加")
        mode_site = False
    else:
        mode_site = True

    if mode_site:
        raw = store.load_races(con)
        ds = an.derive_all(raw)  # F1 とグレード（9車）の両方。当日予想の照合は F1 だけを使う（site_builder.race_item）
        site_builder.build_site(ds, [today, today + timedelta(days=1)], races_raw={r["race_id"]: r for r in raw})
        print("ページを書き出しました")
        try:
            import special
            special.write_site(site_builder.ROOT / "site", ds, {r["race_id"]: r for r in raw})
        except Exception as e:
            print(f"特別競輪のデータでエラー：{e}")
        # グレード開催（4日制以上のG1・G2・G3）。F1 の分析とは別に grade/ に保存する。失敗してもページの公開は止めない
        try:
            import grade
            grade.build(site_builder.ROOT / "site", today)
        except Exception as e:
            print(f"グレード開催の取り込みでエラー（ページの公開は続けます）：{e}")


if __name__ == "__main__":
    main()
