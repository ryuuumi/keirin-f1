"""特別競輪（GP・GⅠ）の予習用。

- 次の特別競輪を月ごとの開催一覧から探して races/special.json に残す（毎日の更新）
- その場のグレード開催（GP・GⅠ・GⅡ・GⅢ）のS級の結果を5年分さかのぼって取り込む（毎日の更新・過去データの取り込み）
  開催の日付は月ごとの開催一覧で先に調べ、その日だけKドリームスから読む
- 月ごとの開催一覧は、Kドリームスの「注目開催レース」（/kaisai/feature-race/YYYY/MM/。GⅢ以上が全部入っている）。
  ウィンチケットは GitHub からは読めないことがあるので、Kドリームスがメンテナンス中のときだけ使う
- ページ用に site/data/special.json を書き出す
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta

from bs4 import BeautifulSoup

import kd_scraper as kd
import store
import wt_scraper as wt

STATE = store.RACES_DIR / "special.json"
YEARS = 5
GRADE_NAME = {3: "GⅢ", 4: "GⅡ", 5: "GⅠ", 6: "GP"}


def _load() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(s: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")


def _d(s: str) -> date:
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def _months(a: date, b: date):
    """a の月から b の月まで、各月の1日（一覧は「その月」の開催が入っている）"""
    m = date(a.year, a.month, 1)
    while m <= b:
        yield m
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)


def _name(c: dict) -> str:
    """開催名。直前まで「いわき平競輪 GP」のような仮の名前のことがあるので、GPはシリーズの名前にする"""
    n = (c.get("name") or "").strip()
    if re.search(r"競輪\s*(GP|G\d|F\d)$", n) or not n:
        return "KEIRINグランプリ シリーズ" if c.get("grade") == 6 else n or "特別競輪"
    return n


_listed: dict[str, list[dict]] = {}


def cups_month(m: date) -> list[dict]:
    """その月のグレード開催（GⅢ以上）の [{id, name, grade, venueId, startDate, endDate}]（形はウィンチケットの一覧と同じ）"""
    if kd.down():
        return wt.cups_listed(m)
    k = f"{m:%Y/%m}"
    if k not in _listed:
        html = kd.fetch(f"{kd.BASE}/kaisai/feature-race/{k}/")
        if "注目開催レース" not in html:
            raise RuntimeError(f"開催一覧を読めませんでした（{k}）")
        out = []
        for li in BeautifulSoup(html, "lxml").select("li.pickup_race"):
            g = next((int(c[2:]) for c in li.get("class") if re.fullmatch(r"gr\d", c)), 0)  # gr3=GⅢ gr4=GⅡ gr5=GⅠ gr6=GP
            i = re.search(r"/kaisai/[a-z-]+/(\d{2})(\d{8})/", str(li))
            t, dd = li.select_one("h3.title"), li.select_one("dl.date dd")
            e = re.search(r"~\s*(\d+)/(\d+)", kd.nfkc(dd.get_text()).replace("～", "~").replace("〜", "~")) if dd else None
            if not (g and i and e):
                continue
            start = i.group(2)
            mm, d2 = int(e.group(1)), int(e.group(2))
            year = int(start[:4]) + (mm < int(start[4:6]))  # 年をまたぐ開催
            out.append(dict(id=start + i.group(1), name=kd.nfkc(t.get_text()) if t else "", grade=g, venueId=i.group(1),
                            startDate=start, endDate=f"{year}{mm:02d}{d2:02d}"))
        _listed[k] = out
    return _listed[k]


def find_next(today: date, months: int = 6) -> dict | None:
    """今日から months か月先までで、いちばん近い GP・GⅠ（開催中も含む。ガールズだけの開催は除く）"""
    best = None
    for m in _months(today, today + timedelta(days=31 * months)):
        for c in cups_month(m):
            if (c.get("grade") or 0) >= 5 and c["endDate"] >= wt._ymd(today) and "ガールズ" not in (c.get("name") or ""):
                if not best or c["startDate"] < best["startDate"]:
                    best = c
        if best:
            break  # 近い月で見つかったら、その先は見ない
    return best


def update(today: date, log=print) -> dict:
    """毎日の更新から呼ぶ：次の特別競輪が変わっていたら記録し直す（さかのぼりはやり直し）"""
    s = _load()
    cur = s.get("next") or {}
    live = bool(cur) and cur.get("end", "") >= today.strftime("%Y%m%d")
    try:  # 終わっていなくても毎回探し直す（開催名の変更と、もっと近い開催があとから一覧に出たとき）
        c = find_next(today)
    except Exception as e:
        log(f"特別競輪を探せませんでした：{e}")
        return s
    if live and (not c or c["startDate"] > cur["start"]):  # いま出している開催のほうが近い：そのまま
        return s
    if not c:
        log("この先6か月に特別競輪（GP・GⅠ）が見つかりません")
        return s
    slug, venue = wt._venue(c["venueId"])
    nxt = dict(cid=c["id"], name=_name(c), grade=GRADE_NAME.get(c.get("grade"), ""), venue=venue, slug=slug,
               venue_id=c["venueId"], start=c["startDate"], end=c["endDate"])
    log(f"次の特別競輪：{nxt['name']}（{venue} {nxt['start']}〜{nxt['end']}）")
    past = s.get("past") or {}
    if past.get("slug") != slug:  # 場が変わったら、その場の5年分を集め直す（前の場のレースは races/ に残る）
        past = dict(slug=slug, venue=venue, venue_id=c["venueId"], since=(today - timedelta(days=365 * YEARS)).isoformat(),
                    meetings=None, done=[])
    s.update(next=nxt, past=past)
    _save(s)
    return s


def _meetings(p: dict, today: date, log=print) -> tuple[list[list[str]], bool]:
    """その場のグレード開催（GⅢ以上・終わったもの）の [初日, 最終日, 開催名, 格]（新しい順）と、全部の月を読めたか。
    読めない月は飛ばす（4か月読めなければ、サイトの不調とみてやめる）"""
    out, bad = {}, 0
    for m in _months(date.fromisoformat(p["since"]), today):
        try:
            cs = cups_month(m)
        except Exception as e:
            bad += 1
            log(str(e))
            if bad >= 4:
                raise
            continue
        for c in cs:
            if c["venueId"] == p["venue_id"] and (c.get("grade") or 0) >= 3 and c["endDate"] < today.strftime("%Y%m%d") \
                    and c["startDate"] >= p["since"].replace("-", ""):
                out[c["id"]] = [c["startDate"], c["endDate"], _name(c), GRADE_NAME.get(c.get("grade"), "")]
    return sorted(out.values(), reverse=True), not bad


def _count(con, slug: str, a: str, b: str) -> int:
    """取り込み済みの、その場・その期間のレースの数"""
    f = lambda s: f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return con.execute("SELECT COUNT(*) FROM races WHERE venue_slug=? AND date BETWEEN ? AND ?", (slug, f(a), f(b))).fetchone()[0]


def collect_past(con, today: date, deadline: float, log=print) -> int:
    """過去データの取り込みから呼ぶ：特別競輪の場の5年分を、新しい開催から順に。終わった開催は done に残す"""
    s = _load()
    if not s.get("past"):  # 毎日の更新より先に動いたとき
        s = update(today, log)
    p = s.get("past")
    if not p:
        return 0
    if kd.down():
        log("Kドリームスがメンテナンス中のため、特別競輪の場のさかのぼりはお休みします")
        return 0
    # 開催一覧は30日ごとに作り直す（そのあとに開かれた開催も入れる。5年前の起点も進める。済んだ開催はそのまま）
    if p.get("meetings") is None or p.get("listed", "") < (today - timedelta(days=30)).isoformat():
        try:
            p["since"] = (today - timedelta(days=365 * YEARS)).isoformat()
            ms, ok = _meetings(p, today, log)
            if ok or p.get("meetings") is None:
                p["meetings"] = ms
            if ok:  # 読めない月があったときは、次の回に一覧を作り直す
                p["listed"] = today.isoformat()
        except Exception as e:
            log(f"{p['venue']}の開催一覧を読めませんでした：{e}")
            if p.get("meetings") is None:
                return 0
        _save(s)
        log(f"{p['venue']}のグレード開催 {len(p['meetings'])}回（{p['since']}から）")
    added = 0
    tries = p.setdefault("tries", {})
    for m in p["meetings"]:
        a, b = m[0], m[1]
        if a in p["done"]:
            continue
        if time.time() >= deadline:
            break
        added += store.collect(_d(a), _d(b), con, grades=("G",), log=log, deadline=deadline, venues={p["slug"]})
        if time.time() >= deadline:
            break  # 途中で止まった開催は次の回にもう一度（取り込み済みのレースは飛ばす）
        # 1レースも入らなかった開催（途中でメンテナンスに入った・読めなかった）は済みにしない。3回続けて0なら済みにする
        if not _count(con, p["slug"], a, b):
            tries[a] = tries.get(a, 0) + 1
            _save(s)
            if tries[a] < 3:
                log(f"{p['venue']}：{a[:4]}/{a[4:6]}の開催はレースを読めませんでした（次の回にもう一度）")
                continue
        p["done"].append(a)
        _save(s)
        log(f"{p['venue']}：{a[:4]}/{a[4:6]}/{a[6:]}の開催を取り込みました（{len(p['done'])}/{len(p['meetings'])}）")
    return added


HP = (10000, 30000, 100000)  # 高配当の基準（3連単）


def _race_row(d: dict, r: dict | None) -> dict:
    """決まり方でまとめる欄の1レース：並び・3着までの車番と位置・決まり手・3連単・出走表"""
    pos = {}
    for l in d["L"]:
        for i, c in enumerate(l["cars"]):
            pos[c] = "単騎" if l["size"] == 1 else ["先頭", "番手", "3番手"][i] if i < 3 else f"{i + 1}番手"
    rk = d["cars"]["rank"]
    top = [c for _, c in sorted((int(v), int(c)) for c, v in rk.items() if str(v).isdigit() and int(v) >= 1)][:3]  # 着の早い順に3人（同着は車番順）
    rs = [[x["car"], x.get("name") or "", x.get("pref") or "", x.get("term") or "", x.get("klass") or "", x.get("style") or "",
           x.get("mark") or "", x.get("rank_text") or "", pos.get(x["car"], "")] for x in sorted((r or {}).get("riders") or [], key=lambda x: x["car"])]
    return dict(d=d["date"], day=d.get("day_no") or 0, no=d["race_no"], cat=d["category"], L=[l["cars"] for l in d["L"]], top=top,
                pos=[pos.get(c, "") for c in top], k=d.get("kimarite") or "", y=d.get("tri_yen") or 0, u=d.get("url") or "", rs=rs)


def _flags(x: dict) -> dict:
    p = x["pos"]
    return dict(bb=len(p) >= 2 and p[0] == "番手" and p[1] == "番手", b3="3番手" in p, ng=x["k"] == "逃")


def write_site(out, ds=None, raw=None) -> None:
    """ページ用：次の特別競輪と、さかのぼりの進み具合・開催の一覧。ds（analysis.derive_all）があれば、
    その場の9車立て（5年分）の1レースずつと、全国のグレード（9車）の決まり方の数も入れる"""
    s = _load()
    if not s.get("next"):
        return
    p = s.get("past") or {}
    ms = p.get("meetings")
    dn = set(p.get("done") or [])
    data = dict(next=s["next"], past=dict(venue=p.get("venue"), since=p.get("since"),
                                         total=None if ms is None else len(ms), done=sum(m[0] in dn for m in ms or []),
                                         meetings=[dict(start=m[0], end=m[1], name=m[2] if len(m) > 2 else "",
                                                        grade=m[3] if len(m) > 3 else "", done=m[0] in dn) for m in ms or []]))
    if ds is not None and p.get("venue"):
        import analysis as an
        raw = raw or {}
        g9 = [d for d in ds if d.get("n_cars") == 9 and d.get("cls") == "S級" and an.race_kind(d.get("grade")) == "G" and d["L"]]
        meet = lambda day: next((m[2] for m in ms or [] if len(m) > 2 and m[0] <= day.replace("-", "") <= m[1]), "")
        rows = []
        st = _d(s["next"]["start"]).isoformat()  # 予習用なので、今回の開催のレースは入れない
        for d in sorted((d for d in g9 if d["venue"] == p["venue"] and (p.get("since") or "") <= d["date"] < st), key=lambda d: d["id"], reverse=True):
            x = _race_row(d, raw.get(d["id"]))
            x["m"] = meet(d["date"])
            rows.append(x)
        last = max((d["date"] for d in g9), default="")
        y1 = f"{int(last[:4]) - 1}{last[4:]}" if last else ""
        nat = [_race_row(d, None) for d in g9 if d["date"] >= y1]  # 全国は直近1年（その場の5年分が混ざって偏らないように）
        f = [_flags(x) for x in nat]
        data["races"] = rows
        data["nat"] = dict(n=len(nat), bb=sum(x["bb"] for x in f), b3=sum(x["b3"] for x in f), ng=sum(x["ng"] for x in f),
                           hp={str(t): sum(x["y"] >= t for x in nat) for t in HP})
    (out / "data").mkdir(parents=True, exist_ok=True)
    (out / "data" / "special.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
