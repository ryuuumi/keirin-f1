"""グレード開催（G1・G2・G3 のうち4日制以上と、3日制のGPシリーズ）の取り込み。F1 の分析（races/）とは分けて grade/ に保存する。

Kドリームスのページ（2026/12 時点で確認）:
  開催一覧（日付）  : /kaisai/YYYY/MM/DD/        … icon_grade が gr1(F2)・gr2(F1) 以外の行がグレード候補。行に /{場}/raceprogram/{10桁}/ のリンク
  レースプログラム  : /{場}/raceprogram/{10桁}/  … 題名「G3 オランダ王国友好杯」、見出し「初日(2026年12月03日)」… で日数と日付
  あっせん情報      : /{場}/assen/{10桁}/        … table.assen_s：級班の見出し行（SS/S1/S2）と、地区・選手名・期・府県の3つ組
  日ごとの出走表一覧: /{場}/racecard/{10桁+日目2桁+00}/
  10桁 = 場コード2 + 初日YYYYMMDD

保存：
  grade/{10桁}.json            … 取り込んだ開催（結果の出たレースは取り直さない）
  site/data/grade-{10桁}.json  … ページ用
  site/data/meta.json の grades … 開催の一覧（当日予想の開催ボタンに出す）
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

from bs4 import BeautifulSoup

import analysis as an
import kd_scraper as kd

ROOT = Path(__file__).parent
CACHE = ROOT / "grade"
DAY_RE = re.compile(r"(初日|\d+日目|最終日)\((\d{4})年(\d{2})月(\d{2})日\)")

# 一次予選がポイント制の開催（前の競輪祭版と同じ得点表。落車・途中欠場など＝1点、失格＝0点）
POINTS_R1 = [10, 9, 8, 7, 6, 5, 4, 3, 2]   # 一次予選1
POINTS_R2 = [13, 11, 9, 7, 6, 5, 4, 3, 2]  # 一次予選2
POINT_EVENTS = {
    # 区切り：[上から何位まで, 名前]。高松宮記念杯は東日本・西日本で別々に順位を付ける
    # （番組表：東西それぞれ 1〜9位＝青龍賞（東）・白虎賞（西）、10〜36位＝二次予選、37〜54位＝選抜。名前の「東|西」はページで出し分ける）
    # border＝二次予選Bに届く累計点の目安（2026年の競輪祭は12点）。ボーダー（必要な着）の計算に使う。高松宮記念杯は目安が分からないので出さない
    "競輪祭": dict(split=False, border=12, zones=[[9, "ダイヤモンドレース"], [36, "二次予選A"], [63, "二次予選B"]]),
    "高松宮記念杯": dict(split=True, border=None, zones=[[9, "青龍賞|白虎賞"], [36, "二次予選"], [54, "選抜"]]),
}


def point_rule(title: str) -> dict | None:
    for k, v in POINT_EVENTS.items():
        if k in title:
            return {"name": k, **v, "p1": POINTS_R1, "p2": POINTS_R2}
    return None


def nkey(name: str) -> str:
    """名前から作る選手キー（あっせん情報と出走表をつなぐ）。空白・全角をそろえる"""
    return "nm" + re.sub(r"\s+", "", kd.nfkc(name))


# ---------------------------------------------------------------- 開催を探す
def find_meetings(today: date, ahead: int = 7, log=print) -> list[tuple[str, str, str]]:
    """今日から ahead 日先までの開催一覧から、グレード候補の (場, 10桁, 競輪場名) を集める（開催中のものも含まれる）"""
    if kd.down():  # Kドリームスがメンテナンス中は予備（ウィンチケット）の開催一覧
        import wt_scraper
        try:
            return wt_scraper.find_meetings(today, ahead)
        except Exception as e:
            log(f"予備の開催一覧を読めませんでした: {e}")
            return []
    found: dict[str, tuple[str, str, str]] = {}
    for i in range(ahead + 1):
        d = today + timedelta(days=i)
        try:
            html = kd.fetch(f"{kd.BASE}/kaisai/{d:%Y/%m/%d}/")
        except Exception as e:
            log(f"開催一覧を読めませんでした {d}: {e}")
            continue
        soup = BeautifulSoup(html, "lxml")
        for sp in soup.find_all("span", class_=re.compile("icon_grade")):
            cls = [c for c in sp.get("class", []) if c.startswith("gr")]
            if not cls or cls[0] in ("gr1", "gr2"):
                continue
            row = sp.find_parent("tr") or sp.find_parent("li") or sp.find_parent("div")
            m = re.search(r"/([a-z]+)/raceprogram/(\d{10})/", str(row)) if row else None
            if m:
                name = kd.nfkc(row.get_text(" ")).split(" ")[0].replace("競輪", "")
                found[m.group(2)] = (m.group(1), m.group(2), name)
    return list(found.values())


def read_program(slug: str, mid: str) -> dict | None:
    if kd.down():
        import wt_scraper
        return wt_scraper.read_program(slug, mid)
    html = kd.fetch(f"{kd.BASE}/{slug}/raceprogram/{mid}/")
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    t = soup.find("p", class_="raceinfo_contents-title")
    title = kd.nfkc(t.get_text()) if t else ""
    grade = title.split(" ")[0] if title else ""
    days = []
    for h in soup.find_all(["h2", "h3", "h4", "h5"]):
        m = DAY_RE.search(kd.nfkc(h.get_text()))
        if m:
            days.append(dict(no=len(days) + 1, label=m.group(1), date=f"{m.group(2)}-{m.group(3)}-{m.group(4)}"))
    venue = ""
    return dict(grade=grade, title=title.split(" ", 1)[1] if " " in title else title, days=days, venue=venue)


def read_assen(slug: str, mid: str) -> list[dict]:
    """あっせん情報（出場予定）。S級（SS・S1・S2）だけ"""
    if kd.down():
        import wt_scraper
        return wt_scraper.read_assen(slug, mid, an.area_of)
    html = kd.fetch(f"{kd.BASE}/{slug}/assen/{mid}/")
    if not html:
        return []
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for tb in soup.find_all("table", class_=re.compile("assen")):
        klass, area = "", ""
        for tr in tb.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            texts = [kd.nfkc(c.get_text()) for c in cells]
            if texts and texts[0] in ("SS", "S1", "S2", "A1", "A2", "A3", "L1") and "選手名" in texts:
                klass = texts[0]
                continue
            if not klass.startswith("S"):
                continue
            a = tr.find("td", class_="area")
            if a:
                area = kd.nfkc(a.get_text())
            tds = [c for c in tr.find_all("td") if "area" not in (c.get("class") or [])]
            for i in range(0, len(tds) - 2, 3):
                raw = kd.nfkc(tds[i].get_text())
                out_mark = "欠" in raw  # 欠場の印はその選手のセルだけで見る
                name = re.sub(r"[（(]?欠[）)]?", "", raw).strip()
                if not name:
                    continue
                k = nkey(name)
                if k in seen:
                    continue
                seen.add(k)
                ki = kd.nfkc(tds[i + 1].get_text())
                pref = kd.nfkc(tds[i + 2].get_text())
                out.append(dict(nkey=k, name=name, klass=klass, kd_area=area, area=an.area_of(pref) or area,
                                pref=pref, term=int(ki) if ki.isdigit() else None, out=out_mark))
    return out


def load_name_keys(out: Path | None) -> dict[str, str]:
    """F1 のページ用の選手一覧（riders.json）から「名前キー → nk キー」を作る。グレード画面と選手画面・S評価をつなぐため"""
    m: dict[str, str] = {}
    try:
        rows = json.loads((out / "data" / "riders.json").read_text(encoding="utf-8")) if out else []
    except Exception:
        rows = []
    for r in rows:
        if r and str(r[0]).startswith("nk"):
            m[nkey(r[1])] = r[0]
    return m


# ---------------------------------------------------------------- レース
def rider_row(x: "kd.Rider", names: dict[str, str], old: dict | None = None) -> dict:
    n = x.nk or {}
    old = old or {}
    k = an.rider_key(dict(nk=n, name=x.name))
    if not k.startswith("nk"):  # netkeirin の値がないときは、前に取った値 → F1 の選手一覧の順で nk キーを探す
        k = old.get("key") if str(old.get("key", "")).startswith("nk") else names.get(nkey(x.name), k)
    st = [n.get(q) for q in ("s", "h", "b", "nige", "makuri", "sashi", "mark")] if n else old.get("st")
    return dict(car=x.car, name=x.name, key=k, nkey=nkey(x.name),
                pref=x.pref or n.get("pref", ""), area=an.area_of(x.pref or n.get("pref", "")),
                age=x.age, term=x.term or n.get("term"), klass=x.klass, style=x.style, score=x.score, mark=x.mark,
                st=st, type=an.leader_type(n) if n else old.get("type"), rank=x.rank, rank_text=x.rank_text,
                agari=x.agari or old.get("agari", ""), kim=x.kimarite or old.get("kim", ""))  # 上がりタイム・決まり手（結果が出たら）


def race_row(r: "kd.Race", names: dict[str, str], old_r: dict | None = None) -> dict:
    raw = r.category_raw
    ew = "東" if "東日本" in raw else "西" if "西日本" in raw else ""
    prev = {x["car"]: x for x in (old_r or {}).get("riders", [])}
    row = dict(rid=r.race_id, no=r.race_no, day=r.day_no, date=r.date, cat_raw=raw, cat=r.category,
               ew=ew, lines=r.lines or (old_r or {}).get("lines", []), has_result=r.has_result,
               riders=[rider_row(x, names, prev.get(x.car)) for x in r.riders])
    if r.src:
        row["src"] = r.src  # 予備（ウィンチケット）から取ったレース
    return row


NOT_S = ("ガールズ", "A級", "チャレンジ")


def update_meeting(slug: str, mid: str, today: date, log=print, venue: str = "", names: dict | None = None) -> dict | None:
    names = names or {}
    prog = read_program(slug, mid)
    if prog and not prog["venue"]:
        prog["venue"] = venue
    if not prog or not prog["grade"].startswith("G") or len(prog["days"]) < (3 if prog["grade"] == "GP" else 4):  # GPシリーズは3日間
        return None
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"{mid}.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if prog.get("src") == "wt" and old.get("title") and re.search(r"競輪\s*(GP|G\d|F\d)$", prog["title"]):
        prog["title"] = old["title"]  # 予備の開催名は、開催が近いうちは「川崎競輪 G3」のような仮の名前なので、前に取った名前を使う
    down = kd.down()
    races: dict[str, dict] = {x["rid"]: x for x in old.get("races", [])}
    entrants = read_assen(slug, mid) or old.get("entrants", [])
    try:
        import nk_scraper as nk
    except Exception:
        nk = None
    for d in prog["days"]:
        dday = date.fromisoformat(d["date"])
        if dday > today + timedelta(days=1):
            continue
        day_id = f"{mid}{d['no']:02d}00"
        try:
            cls = kd.meeting_classes(slug, day_id, "racecard")
        except Exception as e:
            log(f"{prog['title']} {d['label']} の出走表一覧を読めませんでした: {e}")
            continue
        for rid, cname in sorted(cls.items()):
            # ダイヤモンドレース・青龍賞など「S級」が付かない名前のレースもあるので、ガールズ・A級・チャレンジだけを外す
            if kd.normalize_category(cname)[0] in NOT_S:
                continue
            old_r = races.get(rid)
            if old_r and old_r.get("src") and not down:
                old_r = None  # 予備から取ったレースは、Kドリームスが戻ったら取り直す（印を記者の印にそろえる）
            if old_r and old_r.get("has_result") and any("agari" in x for x in old_r.get("riders", [])):
                continue  # 結果まで取り込み済み（上がりタイムを持っていない前の形のものは1回だけ取り直す）
            want_result = dday <= today
            if old_r and not want_result and old_r.get("lines"):
                continue  # 明日の出走表は取り込み済み
            if old_r and dday < today and old_r.get("retried"):
                continue  # 前の日以前で結果が出なかったレース（中止など）は1回だけ取り直す
            try:
                r = kd.fetch_race(rid, slug, result=want_result)
            except Exception as e:
                log(f"skip {rid}: {e}")
                continue
            if not r or r.cls in NOT_S:
                continue
            if nk and dday >= today and not r.has_result:
                try:
                    nk.enrich(r)
                except Exception:
                    pass
            row = race_row(r, names, old_r)
            if not row["has_result"] and dday < today:
                row["retried"] = True
            races[rid] = row
    # 出走表に出たのに、あっせん情報に載っていない選手（補充など）を足す
    have = {e["nkey"] for e in entrants}
    for rr in sorted(races.values(), key=lambda x: (x["day"], x["no"])):
        for x in rr["riders"]:
            if x["nkey"] not in have:
                have.add(x["nkey"])
                entrants.append(dict(nkey=x["nkey"], name=x["name"], klass=x.get("klass", ""), kd_area="", area=x.get("area", ""),
                                     pref=x.get("pref", ""), term=x.get("term"), out=False, added=True))
    for e in entrants:
        e["key"] = names.get(e["nkey"], e.get("key") or e["nkey"])
    data = dict(id=mid, slug=slug, venue=prog["venue"], bank=an.bank_of(prog["venue"]) if prog["venue"] else "",
                grade=prog["grade"], title=prog["title"], days=prog["days"], entrants=entrants,
                points=point_rule(prog["title"]),
                races=sorted(races.values(), key=lambda x: (x["day"], x["no"])))
    if any(x.get("src") for x in data["races"]):
        data["src"] = "wt"
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return data


def build(out: Path, today: date, log=print) -> list[dict]:
    """開催を探して取り込み、ページ用のファイルと meta の一覧を書く。
    取り込みに失敗した開催も、前に取り込んだ分（grade/）があればそこから書き出す（ボタンが消えないように）"""
    names = load_name_keys(out)
    datas: dict[str, dict] = {}
    for slug, mid, vname in find_meetings(today, log=log):
        try:
            data = update_meeting(slug, mid, today, log=log, venue=vname, names=names)
        except Exception as e:
            log(f"グレード開催 {mid} を取り込めませんでした（前の分を使います）: {e}")
            data = None
        if data:
            datas[mid] = data
    # 開催一覧が読めなかった日の開催なども、キャッシュにあって終わっていなければ使う
    for f in CACHE.glob("*.json") if CACHE.exists() else []:
        if f.stem in datas:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("days") and d["days"][-1]["date"] >= today.isoformat() and d["days"][0]["date"] <= (today + timedelta(days=7)).isoformat():
            datas[f.stem] = d
        elif d.get("days") and d["days"][-1]["date"] < (today - timedelta(days=30)).isoformat():
            f.unlink()  # 終わって30日たった開催の保存分は消す
    metas = []
    (out / "data").mkdir(parents=True, exist_ok=True)
    for mid, data in datas.items():
        last = data["days"][-1]["date"]
        if last < today.isoformat():
            continue
        (out / "data" / f"grade-{mid}.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        metas.append(dict(id=mid, venue=data["venue"], grade=data["grade"], title=data["title"],
                          start=data["days"][0]["date"], end=last, ndays=len(data["days"])))
        log(f"グレード開催 {data['grade']} {data['title']}（{data['venue']}）を書き出しました")
    for f in (out / "data").glob("grade-*.json"):  # 終わった開催のファイルは消す
        if f.stem[6:] not in {m["id"] for m in metas}:
            f.unlink()
    meta_p = out / "data" / "meta.json"
    if meta_p.exists():
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
        meta["grades"] = sorted(metas, key=lambda m: m["start"])
        meta_p.write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return metas


def refresh(today: date, log=print) -> list[str]:
    """ページの「結果と翌日の出走表を更新」ボタン用（GitHub Actions の「グレードの更新」）。
    開催中・これからの開催の結果と翌日の出走表だけを取り込み、grade/ に保存する（ページの書き出しはしない。
    ページは合言葉があれば GitHub の grade/{10桁}.json を直接読む）"""
    names: dict[str, str] = {}
    try:  # 選手キーのつなぎ：前に取り込んだ分のキーを使う
        for f in CACHE.glob("*.json") if CACHE.exists() else []:
            d = json.loads(f.read_text(encoding="utf-8"))
            for e in d.get("entrants", []):
                if str(e.get("key", "")).startswith("nk"):
                    names[e["nkey"]] = e["key"]
    except Exception:
        pass
    todo: dict[str, tuple[str, str]] = {}
    for f in CACHE.glob("*.json") if CACHE.exists() else []:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("days") and d["days"][-1]["date"] >= (today - timedelta(days=1)).isoformat() \
                and d["days"][0]["date"] <= (today + timedelta(days=2)).isoformat():
            todo[f.stem] = (d["slug"], d.get("venue", ""))
    # 明日までに始まる開催（まだ取り込んでいないもの）も開催一覧から探す（ページ2枚だけ）
    for slug, mid, vname in find_meetings(today, ahead=1, log=log):
        todo.setdefault(mid, (slug, vname))
    done = []
    for mid, (slug, vname) in todo.items():
        try:
            if update_meeting(slug, mid, today, log=log, venue=vname, names=names):
                done.append(mid)
                log(f"グレード開催 {mid} を更新しました")
        except Exception as e:
            log(f"グレード開催 {mid} を更新できませんでした: {e}")
    return done


if __name__ == "__main__":
    import sys
    from datetime import datetime, timezone
    t = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else datetime.now(timezone(timedelta(hours=9))).date()
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "site"
    print(build(out, t))
