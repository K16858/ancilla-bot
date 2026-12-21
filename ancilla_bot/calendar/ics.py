"""ICS（iCalendar）の最小パーサ。VEVENT だけを読み、指定した期間に掛かる予定を返す。

# ponytail: 未対応 = RDATE、VTIMEZONE の独自定義（TZID は zoneinfo と下の表で引き、引けなければ端末のローカル時刻扱い）、
# VALARM・参加者・添付。繰り返しは RRULE + EXDATE + RECURRENCE-ID の上書きまで。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from dateutil.tz import gettz, tzlocal

MAX_INSTANCES = 5000  # 1つの繰り返しから取り出す上限（暴走防止）

# Windows / Exchange の TZID。zoneinfo で引けない名前のうち、よく出るものだけ
_WINDOWS_TZ = {
    "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul",
    "China Standard Time": "Asia/Shanghai",
    "Singapore Standard Time": "Asia/Singapore",
    "India Standard Time": "Asia/Kolkata",
    "UTC": "UTC",
    "GMT Standard Time": "Europe/London",
    "W. Europe Standard Time": "Europe/Berlin",
    "Romance Standard Time": "Europe/Paris",
    "Central Europe Standard Time": "Europe/Budapest",
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
    "AUS Eastern Standard Time": "Australia/Sydney",
}

_DUR = re.compile(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def _unescape(v: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _parse_line(line: str) -> tuple[str, dict[str, str], str] | None:
    """'NAME;P=V:value' -> (NAME, {P: V}, value)。引用符の中の ':' は区切りにしない。"""
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif ch == ":" and not quoted:
            head, value = line[:i], line[i + 1:]
            break
    else:
        return None
    name, *ps = head.split(";")
    params = {}
    for p in ps:
        k, _, v = p.partition("=")
        params[k.upper()] = v.strip('"')
    return name.upper(), params, value


def _zone(tzid: str | None, local: tzinfo) -> tzinfo:
    if not tzid:
        return local
    for cand in (tzid, _WINDOWS_TZ.get(tzid)):
        if cand:
            try:
                return ZoneInfo(cand)
            except Exception:  # Windows は tzdata が無いことが多い。dateutil の同梱データで引き直す
                if z := gettz(cand):
                    return z
    return local


def _dt(value: str, params: dict[str, str], local: tzinfo) -> tuple[datetime, bool]:
    """(aware な datetime, 終日か)。"""
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        d = datetime.strptime(value[:8], "%Y%m%d")
        return d.replace(tzinfo=local), True
    if value.endswith("Z"):
        return datetime.strptime(value[:-1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc), False
    return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=_zone(params.get("TZID"), local)), False


def _duration(v: str) -> timedelta:
    m = _DUR.match(v.strip())
    if not m:
        raise ValueError("duration")
    sign, w, d, h, mi, s = m.groups()
    td = timedelta(weeks=int(w or 0), days=int(d or 0), hours=int(h or 0), minutes=int(mi or 0), seconds=int(s or 0))
    return -td if sign == "-" else td


def _events(text: str) -> list[list[tuple[str, dict[str, str], str]]]:
    text = re.sub(r"\n[ \t]", "", text.replace("\r\n", "\n").replace("\r", "\n"))  # 折り返しを戻す
    out, cur, depth = [], None, 0
    for raw in text.split("\n"):
        line = raw.strip()
        if line.upper() == "BEGIN:VEVENT":
            cur, depth = [], 0
        elif line.upper() == "END:VEVENT":
            if cur is not None:
                out.append(cur)
            cur = None
        elif cur is not None:
            if line.upper().startswith("BEGIN:"):  # VALARM など入れ子は読み飛ばす
                depth += 1
            elif line.upper().startswith("END:"):
                depth -= 1
            elif depth == 0 and (p := _parse_line(line)):
                cur.append(p)
    return out


def calendar_name(text: str) -> str:
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw.upper().startswith("X-WR-CALNAME") and (p := _parse_line(raw.strip())):
            return _unescape(p[2]).strip()
    return ""


def _one(props, win_start: datetime, win_end: datetime, local: tzinfo):
    """1つの VEVENT -> (uid, recurrence_id or None, cancelled, [(start, end, all_day)], title, location)。"""
    first = lambda n: next(((p, v) for k, p, v in props if k == n), None)  # noqa: E731
    ds = first("DTSTART")
    if ds is None:
        raise ValueError("DTSTART")
    start, all_day = _dt(ds[1], ds[0], local)
    if (de := first("DTEND")) is not None:
        end = _dt(de[1], de[0], local)[0]
    elif (du := first("DURATION")) is not None:
        end = start + _duration(du[1])
    else:
        end = start + (timedelta(days=1) if all_day else timedelta(0))
    length = max(end - start, timedelta(0))
    uid = (first("UID") or ({}, ""))[1]
    rid = first("RECURRENCE-ID")
    rec_id = _dt(rid[1], rid[0], local)[0] if rid else None
    status = (first("STATUS") or ({}, ""))[1].strip().upper()
    title = _unescape((first("SUMMARY") or ({}, ""))[1]).strip()
    loc = _unescape((first("LOCATION") or ({}, ""))[1]).strip()

    spans = []
    rule = first("RRULE")
    if rule is not None and rec_id is None:
        ex = set()
        for k, p, v in props:
            if k == "EXDATE":
                for part in v.split(","):
                    try:
                        ex.add(_dt(part, p, local)[0])
                    except ValueError:
                        pass
        # 終日の UNTIL は日付だけなので naive で展開し、あとでローカルを付ける
        naive = all_day
        rr = rrulestr(rule[1], dtstart=start.replace(tzinfo=None) if naive else start)
        for n, s in enumerate(rr):
            if naive:
                s = s.replace(tzinfo=local)
            if s >= win_end or n >= MAX_INSTANCES:
                break
            if s + length >= win_start and s not in ex:
                spans.append((s, s + length))
    else:
        spans.append((start, end))
    return uid, rec_id, status == "CANCELLED", spans, title, loc, all_day


def parse_ics(text: str, win_start: datetime, win_end: datetime, local: tzinfo | None = None) -> list[dict]:
    """期間 [win_start, win_end) に掛かる予定。win_* は aware。壊れた予定は読み飛ばす。"""
    local = local or tzlocal()
    parsed, overridden = [], set()
    for props in _events(text):
        try:
            uid, rec_id, cancelled, spans, title, loc, all_day = _one(props, win_start, win_end, local)
        except Exception:
            continue
        if rec_id is not None:
            overridden.add((uid, rec_id))
        parsed.append((uid, rec_id, cancelled, spans, title, loc, all_day))
    out = []
    for uid, rec_id, cancelled, spans, title, loc, all_day in parsed:
        if cancelled:
            continue
        for s, e in spans:
            if rec_id is None and (uid, s) in overridden:
                continue  # 上書きされた回
            # 終日・0分の予定も含めるため、終わりが窓の始まり「より後」か、始まりと同時刻のものだけ通す
            if s >= win_end or (e <= win_start and not (s == e and s >= win_start)):
                continue
            out.append({"title": title, "start": s.astimezone(local).isoformat(), "end": e.astimezone(local).isoformat(), "all_day": all_day,
                        "location": loc, "_s": s})
    out.sort(key=lambda d: d["_s"])
    for d in out:
        del d["_s"]
    return out
