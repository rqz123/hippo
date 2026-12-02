import json
import os
import re
from datetime import date, datetime, timedelta, timezone

import pytz
from croniter import croniter
from services import ai_client


def get_client():
    """Local (Earshot's Qwen) or cloud (OpenAI), per Hippo's AI setting (services/ai_client.py)."""
    return ai_client.client()


REMINDER_SCHEMA = {
    "name": "parse_reminder",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "body": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "type": {"type": "string", "enum": ["once", "recurring", "event"]},
            "fireAt": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "cronExpression": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "confidence": {"type": "number"},
            "rawInterpretation": {"type": "string"},
        },
        "required": [
            "title", "body", "type", "fireAt",
            "cronExpression", "confidence", "rawInterpretation",
        ],
        "additionalProperties": False,
    },
}


def compute_next_fire(cron_expr: str, tz_name: str) -> str | None:
    try:
        tz = pytz.timezone(tz_name)
        # Normalize: croniter uses 5-field cron; strip a leading seconds field if present
        parts = cron_expr.strip().split()
        if len(parts) == 6:
            cron_expr = " ".join(parts[1:])  # drop seconds field
        now = datetime.now(tz)
        it = croniter(cron_expr, now)
        next_dt = it.get_next(datetime)
        # Always store in UTC so SQLite string comparison works correctly
        return next_dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
           "半": 0.5}
_RELATIVE = re.compile(
    r"(?:(?P<n>\d+(?:\.\d+)?|[零一二两三四五六七八九十]{1,3}|半)\s*(?:个)?\s*(?P<u>分钟|分|小时|钟头|秒)\s*(?:以后|之后|后)"
    r"|in\s+(?P<en>\d+(?:\.\d+)?|an?|one|half an?)\s+(?P<eu>minutes?|mins?|hours?|hrs?|seconds?|secs?))",
    re.IGNORECASE)
_LEADING = re.compile(r"^(?:请|麻烦)?(?:在)?\s*|^(?:please\s+)?(?:remind\s+me\s+(?:to\s+)?)", re.IGNORECASE)


def _cn_number(text: str) -> float | None:
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    if text in _CN_NUM:
        return _CN_NUM[text]
    if "十" in text:  # 十五, 二十, 二十五
        tens, _, ones = text.partition("十")
        return (_CN_NUM.get(tens, 1) if tens else 1) * 10 + (_CN_NUM.get(ones, 0) if ones else 0)
    return None


def parse_relative(input_text: str, now: datetime) -> dict | None:
    """'两分钟后提醒我喝水' / 'in 10 minutes call mom' → a once-reminder computed exactly (no LLM:
    small local models get relative times wrong)."""
    m = _RELATIVE.search(input_text)
    if not m:
        return None
    if m.group("n"):
        n, unit = _cn_number(m.group("n")), m.group("u")
        seconds = {"秒": 1, "分": 60, "分钟": 60, "小时": 3600, "钟头": 3600}[unit]
    else:
        raw = m.group("en").lower()
        n = 1 if raw in ("a", "an", "one") else 0.5 if raw.startswith("half") else float(raw)
        unit = m.group("eu").lower()
        seconds = 1 if unit.startswith("sec") else 3600 if unit.startswith(("hour", "hr")) else 60
    if not n:
        return None
    fire = now + timedelta(seconds=n * seconds)
    title = (input_text[:m.start()] + input_text[m.end():]).strip(" ，,。.")
    title = re.sub(r"^(?:提醒我|提醒|叫我|告诉我)\s*|(?:提醒我|提醒)\s*", "", title).strip(" ，,。.")
    title = _LEADING.sub("", title).strip(" ，,。.") or input_text.strip()
    return {"title": title, "body": None, "type": "once", "fireAt": fire.astimezone(timezone.utc).isoformat(),
            "cronExpression": None, "confidence": 0.95, "rawInterpretation": f"{title} at {fire.isoformat()}"}


_DAY = {"今天": 0, "今晚": 0, "明天": 1, "明早": 1, "明晚": 1, "后天": 2, "大后天": 3}
_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "1": 0, "2": 1, "3": 2,
            "4": 3, "5": 4, "6": 5, "7": 6}
_ABS = re.compile(
    r"(?P<every>每天|每日|每个?工作日|每(?:周|星期|礼拜)(?P<ewd>[一二三四五六日天1-7]))?"
    r"(?P<day>大后天|后天|明天|明早|明晚|今天|今晚)?"
    r"(?:(?P<next>下个?)?(?:周|星期|礼拜)(?P<wd>[一二三四五六日天1-7]))?"
    r"\s*(?P<period>凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|夜里)?\s*"
    r"(?:(?P<h>\d{1,2}|[零一二两三四五六七八九十]{1,3})\s*(?:点|:|：|时)\s*"
    r"(?:(?P<half>半)|(?P<m>\d{1,2}|[零一二三四五六七八九十]{1,3})\s*分?)?)")


_VAGUE = re.compile(r"(?P<d>今晚|今天晚上|明晚|明天晚上|明早|明天早上|tonight|tomorrow morning|this evening)", re.IGNORECASE)
_VAGUE_AT = {"今晚": (0, 20), "今天晚上": (0, 20), "tonight": (0, 20), "this evening": (0, 20),
             "明晚": (1, 20), "明天晚上": (1, 20), "明早": (1, 8), "明天早上": (1, 8), "tomorrow morning": (1, 8)}


def parse_vague(input_text: str, now: datetime) -> dict | None:
    """'今晚提醒我锁门', 'tomorrow morning call mom' — a day part without an hour: 20:00 for the
    evening, 08:00 for the morning (only when no hour is given; the other rules run first)."""
    m = _VAGUE.search(input_text)
    if not m:
        return None
    days, hour = _VAGUE_AT[m.group("d").lower()]
    fire = now.replace(hour=hour, minute=0, second=0, microsecond=0) + timedelta(days=days)
    if fire <= now:
        fire = now + timedelta(minutes=30) if days == 0 and now.hour < 23 else fire + timedelta(days=1)
    title = (input_text[:m.start()] + input_text[m.end():]).strip(" ，,。.")
    title = re.sub(r"(?:提醒我|提醒|叫我|告诉我)\s*", "", title).strip(" ，,。.的")
    title = _LEADING.sub("", title).strip(" ，,。.") or input_text.strip()
    return {"title": title, "body": None, "type": "once", "fireAt": fire.astimezone(timezone.utc).isoformat(),
            "cronExpression": None, "confidence": 0.8, "rawInterpretation": f"{title} at {fire.isoformat()}"}


def parse_absolute(input_text: str, now: datetime) -> dict | None:
    """'明天早上9点提醒我交水费', '下午3点半开会', '每周一早上8点开周会', '每天晚上10点吃药' → exact
    fireAt / cron in the user's timezone (no LLM: small local models get these wrong)."""
    m = _ABS.search(input_text)
    if not m or not m.group("h"):
        return None
    if not (m.group("every") or m.group("day") or m.group("wd") or m.group("period")) and "点" not in m.group(0):
        return None  # a bare "9:30" without any time word: leave it to the model
    h = _cn_number(m.group("h"))
    minute = 30 if m.group("half") else (_cn_number(m.group("m")) if m.group("m") else 0)
    if h is None or minute is None or h > 24 or minute > 59:
        return None
    h, minute = int(h), int(minute)
    period = m.group("period") or ("早上" if m.group("day") == "明早" else "晚上" if m.group("day") in ("今晚", "明晚") else None)
    if period in ("下午", "傍晚", "晚上", "夜里") and h < 12:
        h += 12
    elif period == "中午" and h < 11:
        h += 12
    elif period == "凌晨" and h == 12:
        h = 0
    elif period is None and h < 12 and now.hour >= 12 and not m.group("every"):
        h += 12 if (now.replace(hour=h + 12, minute=minute) > now) else 0  # same half of the day as now
    h %= 24
    title = (input_text[:m.start()] + input_text[m.end():]).strip(" ，,。.")
    title = re.sub(r"(?:提醒我|提醒|叫我|告诉我)\s*", "", title).strip(" ，,。.的") or input_text.strip()
    if m.group("every"):
        every = m.group("every")
        dow = "*" if every in ("每天", "每日") else "1-5" if "工作日" in every else str((_WEEKDAY[m.group("ewd")] + 1) % 7)
        cron = f"{minute} {h} * * {dow}"
        return {"title": title, "body": None, "type": "recurring", "fireAt": None, "cronExpression": cron,
                "confidence": 0.95, "rawInterpretation": f"{title}: cron {cron}"}
    fire = now.replace(hour=h, minute=minute, second=0, microsecond=0)
    if m.group("day"):
        fire += timedelta(days=_DAY[m.group("day")])
    elif m.group("wd"):
        wd = _WEEKDAY[m.group("wd")]
        if m.group("next"):  # 下周X: that day in the week (Mon–Sun) after this one
            ahead = 7 - now.weekday() + wd
        else:
            ahead = (wd - now.weekday()) % 7
            if ahead == 0 and fire <= now:
                ahead = 7
        fire += timedelta(days=ahead)
    elif fire <= now:
        fire += timedelta(days=1)
    return {"title": title, "body": None, "type": "once", "fireAt": fire.astimezone(timezone.utc).isoformat(),
            "cronExpression": None, "confidence": 0.95, "rawInterpretation": f"{title} at {fire.isoformat()}"}


_EN_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_EN_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_EN_TIME = re.compile(
    r"(?:\bat\s+)?\b(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)(?![a-z])"
    r"|\bat\s+(?P<h2>\d{1,2})(?::(?P<m2>\d{2}))?\b(?!\s*(?:min|hour|day|%))"
    r"|\b(?:at\s+)?(?P<word>noon|midday|midnight)\b", re.IGNORECASE)
_EN_EVERY = re.compile(r"\bevery\s+(?P<e>day|weekday|morning|evening|night|"
                       r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.IGNORECASE)
_EN_DAY = re.compile(r"\b(?P<d>today|tonight|tomorrow|this\s+(?:morning|afternoon|evening))\b", re.IGNORECASE)
_EN_WEEKDAY = re.compile(r"\b(?P<next>next\s+|on\s+|this\s+)?(?P<wd>monday|tuesday|wednesday|thursday|friday|"
                         r"saturday|sunday)\b", re.IGNORECASE)
_EN_DATE = re.compile(r"\b(?:on\s+)?(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
                      r"(?P<dd>\d{1,2})(?:st|nd|rd|th)?\b", re.IGNORECASE)
_EN_LEADING = re.compile(r"^(?:please\s+)?(?:remind\s+me\s+(?:to\s+|about\s+)?|set\s+(?:an?\s+)?(?:alarm|reminder)"
                         r"(?:\s+to|\s+for)?\s*|wake\s+me(?:\s+up)?\s*)", re.IGNORECASE)


def parse_english(input_text: str, now: datetime) -> dict | None:
    """'remind me to take medication tomorrow at 8am', 'set an alarm at 7:30am', 'every Monday
    at 8am', 'June 15th at 3pm', 'tomorrow at noon' → exact fireAt / cron (no LLM)."""
    t = _EN_TIME.search(input_text)
    if not t:
        return None
    if t.group("word"):
        h, minute = (0, 0) if t.group("word").lower() == "midnight" else (12, 0)
    else:
        h = int(t.group("h") or t.group("h2"))
        minute = int(t.group("m") or t.group("m2") or 0)
        ap = (t.group("ap") or "").lower().replace(".", "")
        if h > 23 or minute > 59 or (ap and not 1 <= h <= 12):
            return None
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
    spans = [t.span()]
    every, day, wd, date = (_EN_EVERY.search(input_text), _EN_DAY.search(input_text),
                            _EN_WEEKDAY.search(input_text), _EN_DATE.search(input_text))
    if not (t.group("ap") or t.group("word")):  # "at 7": take the evening if the words say so
        words = (day.group("d") if day else "").lower() + (every.group("e") if every else "").lower()
        if any(w in words for w in ("tonight", "evening", "night", "afternoon")) and h < 12:
            h += 12
    for m in (every, day, wd, date):
        if m:
            spans.append(m.span())
    keep = [not any(a <= i < b for a, b in spans) for i in range(len(input_text))]  # spans may overlap
    title = "".join(c if k else " " for c, k in zip(input_text, keep))
    title = re.sub(r"\s+", " ", _EN_LEADING.sub("", title.strip()))
    title = re.sub(r"\s+(?:for|on|at|in|by)$", "", title.strip(" ,.;:-"), flags=re.IGNORECASE).strip(" ,.;:-")
    title = title or ("Alarm" if "alarm" in input_text.lower() else "Reminder")
    if every:
        e = every.group("e").lower()
        dow = "1-5" if e == "weekday" else str((_EN_DAYS.index(e) + 1) % 7) if e in _EN_DAYS else "*"
        cron = f"{minute} {h} * * {dow}"
        return {"title": title, "body": None, "type": "recurring", "fireAt": None, "cronExpression": cron,
                "confidence": 0.95, "rawInterpretation": f"{title}: cron {cron}"}
    today = now.date()

    def at(d):  # local wall time on day d, with that day's UTC offset (DST)
        naive = datetime(d.year, d.month, d.day, h, minute)
        zone = getattr(now.tzinfo, "zone", None)
        return pytz.timezone(zone).localize(naive) if zone else naive.replace(tzinfo=now.tzinfo)

    if date:
        month = _EN_MONTHS.index(date.group("mon").lower()[:3]) + 1
        try:
            fire = at(today.replace(month=month, day=int(date.group("dd"))))
            if fire <= now:
                fire = at(today.replace(year=today.year + 1, month=month, day=int(date.group("dd"))))
        except ValueError:
            return None
    elif day and day.group("d").lower() == "tomorrow":
        fire = at(today + timedelta(days=1))
    elif wd:
        target = _EN_DAYS.index(wd.group("wd").lower())
        ahead = (target - now.weekday()) % 7
        if ahead == 0 and ((wd.group("next") or "").strip().lower() == "next" or at(today) <= now):
            ahead = 7
        fire = at(today + timedelta(days=ahead))
    else:
        fire = at(today)
        if fire <= now:
            fire = at(today + timedelta(days=1))
    return {"title": title, "body": None, "type": "once", "fireAt": fire.astimezone(timezone.utc).isoformat(),
            "cronExpression": None, "confidence": 0.9, "rawInterpretation": f"{title} at {fire.isoformat()}"}


def _normalize(result: dict, input_text: str) -> dict:
    """Fill what a (small, local) model left out; drop a fireAt that is not a date."""
    out = dict(result or {})
    fire = out.get("fireAt")
    if fire:
        try:
            datetime.fromisoformat(str(fire).replace("Z", "+00:00"))
        except ValueError:
            out["fireAt"] = None
    if out.get("type") not in ("once", "recurring", "event"):
        out["type"] = "recurring" if out.get("cronExpression") else "once"
    out["title"] = (out.get("title") or "").strip() or input_text.strip()
    try:
        out["confidence"] = float(out.get("confidence"))
    except (TypeError, ValueError):
        out["confidence"] = 0.6
    out.setdefault("rawInterpretation", out["title"])
    out["rawInterpretation"] = out["rawInterpretation"] or out["title"]
    return out


async def parse_reminder(input_text: str, timezone_name: str) -> dict:
    try:
        tz = pytz.timezone(timezone_name)
    except Exception:
        tz = pytz.UTC

    now = datetime.now(tz)
    exact = (parse_relative(input_text, now) or parse_absolute(input_text, now) or parse_english(input_text, now)
             or parse_vague(input_text, now))
    if exact:
        return {"reminder": {k: exact[k] for k in ("title", "body", "type", "fireAt", "cronExpression")}
                | {"timezone": timezone_name},
                "confidence": exact["confidence"], "rawInterpretation": exact["rawInterpretation"],
                "nextFireAt": compute_next_fire(exact["cronExpression"], timezone_name) if exact["cronExpression"] else None}

    current_dt = datetime.now(tz).isoformat()

    system_prompt = (
        "You are a reminder parser. Given a natural language reminder description "
        "and the user's current date/time and timezone, extract the structured reminder fields.\n"
        f"Current date and time: {current_dt}. User timezone: {timezone_name}.\n\n"
        "Title rules:\n"
        "- Set title to the core subject/activity from the input (e.g. 'meet friends', 'call John', 'take medicine').\n"
        "- Never use generic words like 'Reminder', 'Alarm', or 'Alert' as the title unless that is literally all the user said.\n"
        "- Strip time/date phrases from the title; those go into fireAt or cronExpression.\n\n"
        "Chinese time-period markers (ALWAYS treat as explicit, never ambiguous):\n"
        "- 上午 (shàngwǔ) = morning = AM\n"
        "- 下午 (xiàwǔ) = afternoon = PM\n"
        "- 晚上 / 傍晚 (wǎnshang) = evening = PM\n"
        "- 早上 / 早晨 (zǎoshang) = early morning = AM\n"
        "- 凌晨 (língchén) = after midnight = AM (0:00–5:00)\n"
        "If any of these markers appear, they override the AM/PM ambiguity rule below — do NOT apply the default-to-same-period rule.\n\n"
        "AM/PM ambiguity rule:\n"
        "- If the user gives a time without specifying AM or PM (e.g. '11:12', '9点', '3 o'clock'), "
        "default to the SAME period (AM or PM) as the current time shown above.\n"
        "- If that time in the same period has already passed today, use TOMORROW at that time in the same period.\n\n"
        "Date defaulting rules (apply in order):\n"
        "1. If the user specifies a full date+time, use it exactly.\n"
        "2. If the user says 'tonight' or 'this evening', always use TODAY's date — "
        "   never move it to tomorrow regardless of the current time.\n"
        "3. If only a time is given (no date, no weekday, and no 'tonight'/'this evening'), assume TODAY. "
        "   If that time has already passed today, assume TOMORROW instead.\n"
        "4. If a weekday is given without a date, use the next upcoming occurrence of that weekday.\n"
        "5. Only return fireAt=null if no time whatsoever can be inferred.\n\n"
        "Return valid cron expressions for recurring reminders (use numeric weekdays, e.g. 1=Monday)."
    )

    response = await get_client().chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": input_text},
        ],
        response_format={
            "type": "json_schema",
            "json_schema": REMINDER_SCHEMA,
        },
    )

    result = _normalize(json.loads(response.choices[0].message.content), input_text)

    # Compute nextFireAt if cron
    next_fire = None
    if result.get("cronExpression"):
        next_fire = compute_next_fire(result["cronExpression"], timezone_name)

    return {
        "reminder": {
            "title": result["title"],
            "body": result.get("body"),
            "type": result["type"],
            "fireAt": result.get("fireAt"),
            "cronExpression": result.get("cronExpression"),
            "timezone": timezone_name,
        },
        "confidence": result["confidence"],
        "rawInterpretation": result["rawInterpretation"],
        "nextFireAt": next_fire,
    }


# ── A date without a time ("下周四", "12月10号", "12/10", "next Friday", "Dec 10") ─────────────

_CN_NUMS = "零一二两三四五六七八九十"
_D_MD_CN = re.compile(rf"(?P<m>\d{{1,2}}|[{_CN_NUMS}]{{1,3}})\s*月\s*(?P<d>\d{{1,2}}|[{_CN_NUMS}]{{1,3}})\s*[日号號]")
_D_MD_NUM = re.compile(r"(?<![\d/])(?P<m>1[0-2]|0?[1-9])/(?P<d>3[01]|[12]\d|0?[1-9])(?![\d/])")
_D_WEEKDAY_CN = re.compile(r"(?P<next>下个?|这个?|本)?(?:周|星期|礼拜)(?P<wd>[一二三四五六日天1-7])")
_D_DAY_CN = re.compile(r"大后天|后天|明天|明早|明晚|今天|今晚")
_D_DAY_EN = re.compile(r"\b(?P<d>today|tonight|tomorrow|the day after tomorrow)\b", re.IGNORECASE)


def parse_date_only(text: str, now: datetime) -> date | None:
    """The day a message talks about, by rules; an explicit date wins over a weekday ("下周四，也就是
    12/10号" = Dec 10). A month/day already past this year means next year. None: no day named."""
    today = now.date()

    def upcoming(month: int, day: int) -> date | None:
        try:
            d = date(today.year, month, day)
            return d if d >= today else date(today.year + 1, month, day)
        except ValueError:
            return None

    m = _D_MD_CN.search(text)
    if m:
        mo, dd = _cn_number(m.group("m")), _cn_number(m.group("d"))
        if mo and dd:
            found = upcoming(int(mo), int(dd))
            if found:
                return found
    m = _D_MD_NUM.search(text) or None
    if m:
        found = upcoming(int(m.group("m")), int(m.group("d")))
        if found:
            return found
    m = _EN_DATE.search(text)
    if m:
        found = upcoming(_EN_MONTHS.index(m.group("mon").lower()[:3]) + 1, int(m.group("dd")))
        if found:
            return found
    m = _D_WEEKDAY_CN.search(text)
    if m:
        wd = _WEEKDAY[m.group("wd")]
        if (m.group("next") or "").startswith("下"):
            return today + timedelta(days=7 - today.weekday() + wd)
        return today + timedelta(days=(wd - today.weekday()) % 7)
    m = _EN_WEEKDAY.search(text)
    if m:
        wd = _EN_DAYS.index(m.group("wd").lower())
        ahead = (wd - today.weekday()) % 7
        if (m.group("next") or "").strip().lower() == "next" and ahead == 0:
            ahead = 7
        return today + timedelta(days=ahead)
    m = _D_DAY_CN.search(text)
    if m:
        return today + timedelta(days=_DAY[m.group(0)])
    m = _D_DAY_EN.search(text)
    if m:
        return today + timedelta(days={"today": 0, "tonight": 0, "tomorrow": 1}.get(m.group("d").lower(), 2))
    return None
