"""予備のデータ元：ウィンチケット（www.winticket.jp）。Kドリームスがメンテナンス中のときだけ使う。

kd_scraper の list_day / meeting_classes / fetch_race と同じ形（MeetingDay・Race）で返すので、
呼ぶ側（store.collect・site_builder.build_day・grade.py）はそのまま使える。
レースIDも Kドリームスと同じ16桁（場コード2 + 初日YYYYMMDD + 日目2 + 00 + レース番号2）にそろえる。

ウィンチケットの画面が中で読んでいるデータ（2026/12 時点で確認。公式に公開されたものではないので、形が変わることがある）:
  /api/v1/keirin/cups?date=YYYYMMDD                     … その週・その月の開催（cups: id・name・grade・startDate・duration・venueId）
  /api/v1/keirin/cups/{開催ID}                          … 開催の日程（schedules: index・date）・全レース（races: class・raceType・number）・選手
  /api/v1/keirin/cups/{開催ID}/schedules/{日}/races/{R} … 1レース：出走（entries）・選手（players）・成績（records）・
                                                          並び予想（linePrediction）・結果（results）・払戻（trifecta など＋WinningOddsIds）
  開催ID = 初日YYYYMMDD + 場コード2（場コードは Kドリームスと同じ）

項目の対応（Kドリームス・netkeirin と同じレースで照らし合わせて確認）:
  grade 1=F2 2=F1 3=G3 4=G2 5=G1 6=GP
  選手の級班 class 1=S級（group 0=SS）2=A級 4=L級
  印 predictionMark 1=◎本命 2=○対抗 3=▲単穴 4=△連下（ウィンチケットのAI予想。×・注はない）
  records の standing/home/back = S/H/B、frontRunner=逃げ、deepCloser=まくり、stalker=差し、marker=マーク、
  first/second/third/others = 1着/2着/3着/着外（netkeirin の直近4か月の回数と同じ値）
  選手ID（6桁）の先頭の0を取ると netkeirin の選手ID（＝選手登録番号）
  決まり手 'マ' は Kドリームスでは 'ク'
"""
from __future__ import annotations

import time
from datetime import date, timedelta

import requests

import kd_scraper as kd

BASE = "https://www.winticket.jp/api/v1/keirin"
PAGE = "https://www.winticket.jp/keirin"
WAIT_SEC = 1.0
GRADE = {1: "F2", 2: "F1", 3: "G3", 4: "G2", 5: "G1", 6: "GP"}
MARK = {1: "◎", 2: "○", 3: "▲", 4: "△"}
# 場コード → Kドリームスの場の名前（ページのリンク・保存済みのデータとそろえる）
KD_SLUG = {
    "11": ("hakodate", "函館"), "12": ("aomori", "青森"), "13": ("iwakitaira", "いわき平"), "21": ("yahiko", "弥彦"),
    "22": ("maebashi", "前橋"), "23": ("toride", "取手"), "24": ("utsunomiya", "宇都宮"), "25": ("omiya", "大宮"),
    "26": ("seibuen", "西武園"), "27": ("keiokaku", "京王閣"), "28": ("tachikawa", "立川"), "31": ("matsudo", "松戸"),
    "34": ("kawasaki", "川崎"), "35": ("hiratsuka", "平塚"), "36": ("odawara", "小田原"), "37": ("ito", "伊東"),
    "38": ("shizuoka", "静岡"), "42": ("nagoya", "名古屋"), "43": ("gifu", "岐阜"), "44": ("ogaki", "大垣"),
    "45": ("toyohashi", "豊橋"), "46": ("toyama", "富山"), "47": ("matsusaka", "松阪"), "48": ("yokkaichi", "四日市"),
    "51": ("fukui", "福井"), "53": ("nara", "奈良"), "55": ("wakayama", "和歌山"), "56": ("kishiwada", "岸和田"),
    "61": ("tamano", "玉野"), "62": ("hiroshima", "広島"), "63": ("hofu", "防府"), "73": ("komatsushima", "小松島"),
    "74": ("kochi", "高知"), "75": ("matsuyama", "松山"), "81": ("kokura", "小倉"), "83": ("kurume", "久留米"),
    "84": ("takeo", "武雄"), "85": ("sasebo", "佐世保"), "86": ("beppu", "別府"), "87": ("kumamoto", "熊本"),
}

_s = requests.Session()
_s.headers.update({"User-Agent": kd.HEADERS["User-Agent"], "Accept": "application/json", "Accept-Language": "ja"})
_last = 0.0
_cups: dict[str, dict] = {}        # 開催ID → 開催の中身（1回の実行の間だけ覚える）
_lists: dict[str, list[dict]] = {}  # 日付 → その日に開催中の開催


def get(path: str) -> dict | None:
    """404 は None。それ以外の失敗は3回まで取り直してから RuntimeError"""
    global _last
    wait = WAIT_SEC - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    for i in range(3):
        try:
            r = _s.get(BASE + path, timeout=30)
            _last = time.time()
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 404):
                return None
        except (requests.RequestException, ValueError):
            pass
        time.sleep(3 * (i + 1))
    raise RuntimeError(f"ウィンチケットから取得できませんでした: {path}")


def _ymd(d: date) -> str:
    return f"{d:%Y%m%d}"


def _iso(s: str) -> str:
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def cups_listed(d: date) -> list[dict]:
    """その日の一覧（その週・その月の開催）"""
    k = _ymd(d)
    if k not in _lists:
        j = get(f"/cups?date={k}") or {}
        seen, out = set(), []
        for part in ("week", "month"):
            for c in (j.get(part) or {}).get("cups") or []:
                if c["id"] not in seen:
                    seen.add(c["id"])
                    out.append(c)
        _lists[k] = out
    return _lists[k]


def cups_on(d: date) -> list[dict]:
    """その日に開催中の開催（初日 ≦ d ≦ 最終日）"""
    k = _ymd(d)
    return [c for c in cups_listed(d) if c["startDate"] <= k <= c["endDate"]]


def cup(cid: str) -> dict:
    if cid not in _cups:
        _cups[cid] = get(f"/cups/{cid}") or {}
    return _cups[cid]


def _cup_id(rid: str) -> str:
    return rid[2:10] + rid[:2]


def _rid(cid: str, index: int, no: int) -> str:
    return f"{cid[-2:]}{cid[:8]}{index:02d}00{no:02d}"


def _venue(code: str, fallback: str = "") -> tuple[str, str]:
    return KD_SLUG.get(code, (fallback or code, fallback or code))


# ---------------------------------------------------------------- kd_scraper と同じ形で返す
def list_day(d: date, kind: str = "raceresult") -> list[kd.MeetingDay]:
    """その日のレースの一覧（kind は形をそろえるためだけ。出走表も結果も同じ一覧）"""
    out = []
    for c in cups_on(d):
        j = cup(c["id"])
        sch = next((s for s in j.get("schedules") or [] if s.get("date") == _ymd(d)), None)
        if not sch:
            continue
        races = [r for r in j.get("races") or [] if r.get("scheduleId") == sch["id"] and not r.get("cancel")]
        if not races:
            continue
        code = c["venueId"]
        slug, venue = _venue(code, next((v.get("name", "") for v in j.get("venues") or [] if v.get("id") == code), ""))
        grade = GRADE.get(c.get("grade"), "")
        rids = sorted(_rid(c["id"], sch["index"], r["number"]) for r in races)
        out.append(kd.MeetingDay(slug, venue, grade if grade in ("F1", "F2") else "other", rids[0][:14], rids))
    return out


def meeting_classes(slug: str, day_id: str, kind: str = "raceresult") -> dict[str, str]:
    """{レースID: 種別名（例 'S級一予選'）}"""
    cid, index = _cup_id(day_id), int(day_id[10:12])
    j = cup(cid)
    sch = next((s for s in j.get("schedules") or [] if s.get("index") == index), None)
    if not sch:
        return {}
    return {_rid(cid, index, r["number"]): (r.get("class") or "") + (r.get("raceType") or "")
            for r in j.get("races") or [] if r.get("scheduleId") == sch["id"]}


def _klass(cls: int, group: int) -> str:
    if cls == 1:
        return "SS" if group == 0 else f"S{group}"
    if cls == 2:
        return f"A{group}"
    if cls == 4:
        return f"L{group or 1}"
    return ""


def _combo(key: list, sep: str) -> str:
    return sep.join(str(k) for k in key)


def fetch_race(race_id: str, venue_slug: str = "", result: bool = True) -> kd.Race | None:
    cid, index, no = _cup_id(race_id), int(race_id[10:12]), int(race_id[14:16])
    j = get(f"/cups/{cid}/schedules/{index}/races/{no}")
    if not j or not j.get("race") or not j.get("entries"):
        return None  # 出走表がまだ出ていない（ウィンチケットは前日の夕方ごろに出る）
    rc, sch = j["race"], j.get("schedule") or {}
    cu = next((c for c in j.get("cups") or [] if c.get("id") == cid), None) or (j.get("cups") or [{}])[0]
    vs = j.get("venues") or []  # ほかの場も入っていることがあるので、場コードで選ぶ
    vn = next((v for v in vs if str(v.get("id")) == race_id[:2]), {})
    slug, venue = _venue(race_id[:2], vn.get("name", ""))
    raw = kd.nfkc((rc.get("class") or "") + (rc.get("raceType") or ""))
    cls, cat = kd.normalize_category(raw)
    race = kd.Race(race_id=race_id, venue_slug=slug, venue=venue, date=_iso(sch.get("date") or cid[:8]),
                   day_no=index, race_no=no, grade=GRADE.get(cu.get("grade"), ""), cls=cls, category=cat,
                   category_raw=raw, title="", bank=vn.get("trackDistance"))
    race.src = "wt"
    race.src_url = f"{PAGE}/{vn.get('slug') or slug}/racecard/{cid}/{index}/{no}"
    players = {p["id"]: p for p in j.get("players") or []}
    recs = {r["playerId"]: r for r in j.get("records") or []}
    ress = {r["playerId"]: r for r in j.get("results") or []}
    riders = []
    for e in sorted(j.get("entries") or [], key=lambda e: e["number"]):
        p = players.get(e["playerId"], {})
        rc_ = recs.get(e["playerId"], {})
        name = kd.nfkc(f"{p.get('lastName', '')} {p.get('firstName', '')}") or kd.nfkc(p.get("name", ""))
        x = kd.Rider(car=e["number"], name=name, score=rc_.get("racePoint") or None,
                     mark=MARK.get(rc_.get("predictionMark"), ""), style=rc_.get("style") or "",
                     pref=p.get("prefecture") or "", age=p.get("age"), term=p.get("term"),
                     klass=_klass(e.get("playerCurrentTermClass", p.get("class")), e.get("playerCurrentTermGroup", p.get("group"))))
        if rc_:
            x.nk = dict(s=rc_.get("standing", 0), h=rc_.get("home", 0), b=rc_.get("back", 0),
                        nige=rc_.get("frontRunner", 0), makuri=rc_.get("deepCloser", 0), sashi=rc_.get("stalker", 0),
                        mark=rc_.get("marker", 0), r1=rc_.get("first", 0), r2=rc_.get("second", 0),
                        r3=rc_.get("third", 0), rx=rc_.get("others", 0),
                        nk_id=str(int(e["playerId"])) if str(e["playerId"]).isdigit() else None,
                        pref=x.pref, term=x.term)
        rs = ress.get(e["playerId"])
        if rs:
            if rs.get("hasAccident") or not rs.get("order"):
                x.rank, x.rank_text = None, rs.get("accident") or ""
            else:
                x.rank, x.rank_text = rs["order"], str(rs["order"])
            k = rs.get("factor") or ""
            x.kimarite = "ク" if k == "マ" else k
            x.sb = ("S" if rs.get("standing") else "") + ("B" if rs.get("back") else "")
            ag = rs.get("finalHalfRecord") or ""
            x.agari = "" if ag in ("", "0", "0.0") else ag
        elif e.get("absent"):
            x.rank_text = "欠"
        riders.append(x)
    race.riders = riders
    race.lines = [[n for ent in ln.get("entries") or [] for n in ent.get("numbers") or []]
                  for ln in (j.get("linePrediction") or {}).get("lines") or []]
    race.lines = [l for l in race.lines if l]
    # 払戻まで決まってから結果とする（着だけ出て払戻がまだのときに保存すると、取り直されないため）
    race.has_result = any(x.rank for x in riders) and bool(rc.get("decidedAt"))
    if race.has_result:
        pay: dict = {}
        for t, name, sep in (("bracketQuinella", "2枠複", "="), ("quinella", "2車複", "="), ("trio", "3連複", "="),
                             ("bracketExacta", "2枠単", "-"), ("exacta", "2車単", "-"), ("trifecta", "3連単", "-"),
                             ("quinellaPlace", "ワイド", "=")):
            ids = set(j.get(t + "WinningOddsIds") or [])
            hits = [{"combo": _combo(o["key"], sep), "yen": o.get("payoffUnitPrice"), "pop": o.get("popularityOrder")}
                    for o in j.get(t) or [] if o.get("id") in ids and o.get("payoffUnitPrice")]
            if hits:
                pay[name] = hits if name == "ワイド" else hits[0]
        race.payouts = pay
    return race


# ---------------------------------------------------------------- グレード開催（grade.py 用）
def find_meetings(today: date, ahead: int = 7) -> list[tuple[str, str, str]]:
    """今日から ahead 日先までにかかるグレード開催（G3以上）の (場, 10桁, 競輪場名)"""
    found: dict[str, tuple[str, str, str]] = {}
    last = _ymd(today + timedelta(days=ahead))
    for d in sorted({today, today + timedelta(days=ahead)}):  # 一覧はその週とその月の分が入っている
        for c in cups_listed(d):
            if (c.get("grade") or 0) >= 3 and c["endDate"] >= _ymd(today) and c["startDate"] <= last:
                slug, venue = _venue(c["venueId"])
                mid = c["venueId"] + c["startDate"]
                found[mid] = (slug, mid, venue)
    return list(found.values())


def read_program(slug: str, mid: str) -> dict | None:
    j = cup(mid[2:] + mid[:2])
    c = j.get("cup")
    if not c:
        return None
    sch = sorted(j.get("schedules") or [], key=lambda s: s["index"])
    n = len(sch)
    days = [dict(no=s["index"], label="初日" if s["index"] == 1 else "最終日" if s["index"] == n else f"{s['index']}日目",
                 date=_iso(s["date"])) for s in sch]
    return dict(grade=GRADE.get(c.get("grade"), ""), title=kd.nfkc(c.get("name", "")), days=days,
                venue=_venue(mid[:2])[1], src="wt")


def read_assen(slug: str, mid: str, area_of) -> list[dict]:
    """出場予定の S級（SS・S1・S2）選手"""
    import grade as g
    j = cup(mid[2:] + mid[:2])
    out, seen = [], set()
    for p in j.get("players") or []:
        if p.get("class") != 1:
            continue
        name = kd.nfkc(f"{p.get('lastName', '')} {p.get('firstName', '')}") or kd.nfkc(p.get("name", ""))
        k = g.nkey(name)
        if k in seen:
            continue
        seen.add(k)
        pref = p.get("prefecture") or ""
        out.append(dict(nkey=k, name=name, klass=_klass(1, p.get("group")), kd_area="", area=area_of(pref),
                        pref=pref, term=p.get("term"), out=False))
    return out
