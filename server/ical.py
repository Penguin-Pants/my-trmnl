"""Reads the events of an iCalendar file (RFC 5545), as Google Calendar and the city of Stuttgart send it."""
import calendar
import heapq
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
MAX_EVENTS = 3000  # what is kept of one calendar
OLDEST = date(1900, 1, 1)
# parts of a rule that are not supported: such an event is shown on its first day only
UNKNOWN = {"BYWEEKNO", "BYYEARDAY", "BYHOUR", "BYMINUTE", "BYSECOND"}


def read_events(text, first, last):
    """[start, end, whole day, title] of each event between two days, in local time, sorted by start.

    A whole-day event ends on the day after its last day. Raises ValueError if the text is no calendar."""
    found, changed = [], {}
    if "BEGIN:VCALENDAR" not in text[:1000].upper():
        raise ValueError("no calendar")
    for event in events_of(text):
        number = event["UID"][0][1] if "UID" in event else ""
        if "RECURRENCE-ID" in event:  # one day of a series that was moved, renamed or cancelled
            try:
                changed.setdefault(number, set()).update(moments(event["RECURRENCE-ID"]))
            except ValueError:
                pass
        try:
            start, length = span(event)
        except (KeyError, ValueError, OverflowError):
            continue  # one broken event must not hide the others
        if (start.date() if isinstance(start, datetime) else start) < OLDEST:
            continue
        found.append((number, event, start, length))
    # only the earliest ones stay in memory: a small file can repeat many events every day
    return heapq.nsmallest(MAX_EVENTS, days_of(found, changed, first, last), key=lambda entry: (entry[0], entry[3]))


def days_of(found, changed, first, last):
    for number, event, start, length in found:
        if event.get("STATUS", [({}, "")])[0][1].upper() == "CANCELLED":
            continue
        title = " ".join(plain(event["SUMMARY"][0][1]).split())[:200] if "SUMMARY" in event else ""
        single = "RECURRENCE-ID" in event
        try:
            left_out = set() if single else moments(event.get("EXDATE", [])) | changed.get(number, set())
            starts = [start] if single else repeats(event, start, first - timedelta(days=length.days + 2), last)
            for moment in starts:
                if left_out & {instant(moment), day_of(moment)}:
                    continue
                begin, end = local(moment), local(instant(moment) + length)  # real hours, also when the clock changes
                if day_of(end) >= first and day_of(begin) <= last:
                    yield [begin.isoformat(), end.isoformat(), not isinstance(start, datetime), title or "Busy"]
        except (ValueError, OverflowError):
            continue


def events_of(text):
    """{name: [(parameters, value)]} of each event."""
    event, inside = None, 0
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        match = re.match(r'([A-Za-z0-9-]+)((?:;[^=:;]+=(?:"[^"]*"|[^";:]*))*):(.*)', line)
        if not match:
            continue
        name, more, value = match[1].upper(), match[2], match[3].strip()
        if name == "BEGIN":
            if value.upper() == "VEVENT":
                event, inside = {}, 0
            else:
                inside += 1  # for example an alarm, which has its own texts
        elif name == "END":
            if value.upper() == "VEVENT" and event is not None:
                yield event
                event = None
            else:
                inside -= 1
        elif event is not None and not inside:
            parameters = {key.upper(): text.strip('"') for key, text in re.findall(r';([^=]+)=("[^"]*"|[^;]*)', more)}
            event.setdefault(name, []).append((parameters, value))


def plain(text):
    return re.sub(r"\\(.)", lambda match: " " if match[1] in "nN" else match[1], text)


def moment_of(parameters, value):
    """A date, or a datetime. One without a time zone is in local time."""
    if re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d").date()
    moment = datetime.strptime(value.rstrip("Zz"), "%Y%m%dT%H%M%S")
    if value[-1] in "Zz":
        return moment.replace(tzinfo=timezone.utc)
    try:
        return moment.replace(tzinfo=ZoneInfo(parameters["TZID"]))
    except (KeyError, ValueError, OSError):  # no zone, or a name that only one program knows
        return moment  # local time


def moments(entries):
    return {instant(moment_of(parameters, value.strip())) for parameters, values in entries for value in values.split(",")}


def instant(moment):
    return moment.astimezone(timezone.utc) if isinstance(moment, datetime) else moment


def day_of(moment):
    return moment.date() if isinstance(moment, datetime) else moment


def local(moment):
    return moment.astimezone().replace(tzinfo=None) if isinstance(moment, datetime) else moment


def span(event):
    start = moment_of(*event["DTSTART"][0])
    timed = isinstance(start, datetime)
    if "DTEND" in event:
        end = moment_of(*event["DTEND"][0])
        if isinstance(end, datetime) != timed:
            raise ValueError("start and end do not match")
        length = instant(end) - instant(start)
    elif "DURATION" in event:
        parts = re.fullmatch(r"\+?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", event["DURATION"][0][1])
        if not parts:
            raise ValueError("unknown duration")
        weeks, days, hours, minutes, seconds = (int(part or 0) for part in parts.groups())
        length = timedelta(days=days, weeks=weeks, hours=hours, minutes=minutes, seconds=seconds)
    else:
        length = timedelta(0) if timed else timedelta(days=1)
    return start, max(length, timedelta(0) if timed else timedelta(days=1))


def repeats(event, start, first, last):
    """Every start of the event from "first" to "last". It can also return some earlier ones."""
    extra = [moment_of(parameters, value) for parameters, values in event.get("RDATE", [])
             if parameters.get("VALUE") != "PERIOD" for value in values.split(",")]
    extra = [moment for moment in extra if isinstance(moment, datetime) == isinstance(start, datetime)]
    starts = {instant(moment): moment for moment in (*extra, start)}
    if "RRULE" in event:
        rule = dict(part.split("=", 1) for part in event["RRULE"][0][1].upper().split(";") if "=" in part)
        for moment in by_rule(rule, start, first, last):
            starts.setdefault(instant(moment), moment)
    return list(starts.values())


def by_rule(rule, start, first, last):
    kind, every = rule.get("FREQ"), int(rule.get("INTERVAL", 1))
    if kind not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY") or every < 1 or UNKNOWN & rule.keys():
        return
    begin, left = day_of(start), int(rule["COUNT"]) if "COUNT" in rule else None
    until = moment_of({}, rule["UNTIL"]) if "UNTIL" in rule else None
    months = {int(month) for month in rule["BYMONTH"].split(",")} if "BYMONTH" in rule else None
    places = [int(place) for place in rule["BYSETPOS"].split(",")] if "BYSETPOS" in rule else None
    week_start = WEEKDAYS.index(rule.get("WKST", "MO"))
    step = 0
    if left is None and first > begin:  # nothing to count, so the years before can be left out
        days = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 31, "YEARLY": 366}[kind] * every
        step = max(0, (first - begin).days // days - 1)
    while True:
        opening, days = period(kind, every * step, begin, rule, week_start)
        step += 1
        if opening > last or (left is not None and left <= 0):
            return
        days = sorted(day for day in set(days) if months is None or day.month in months)
        if places:
            days = sorted({days[place - (place > 0)] for place in places if place and -len(days) <= place <= len(days)})
        for day in days:
            if day < begin or day > last or (left is not None and left <= 0):
                continue
            # the clock time stays the same in summer and winter
            moment = datetime.combine(day, start.time(), start.tzinfo) if isinstance(start, datetime) else day
            if until is not None and past(moment, until):
                return
            if left is not None:
                left -= 1
            yield moment


def past(moment, until):
    if isinstance(moment, datetime) and isinstance(until, datetime):
        return instant(moment) > instant(until)
    return day_of(moment) > day_of(until)


def period(kind, away, begin, rule, week_start):
    """(first day, the days that the rule names) of the day, week, month or year that is "away" from the first one."""
    wanted = [re.fullmatch(r"([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)", part) for part in rule["BYDAY"].split(",")] if "BYDAY" in rule else []
    if None in wanted:
        raise ValueError("unknown weekday")
    wanted = [(int(part[1] or 0), WEEKDAYS.index(part[2])) for part in wanted]
    names, numbers = {weekday for _, weekday in wanted}, [int(day) for day in rule["BYMONTHDAY"].split(",")] if "BYMONTHDAY" in rule else []
    if kind == "DAILY":
        day = begin + timedelta(days=away)
        length = calendar.monthrange(day.year, day.month)[1]
        fits = (not names or day.weekday() in names) and (not numbers or {day.day, day.day - length - 1} & set(numbers))
        return day, [day] if fits else []
    if kind == "WEEKLY":
        opening = begin - timedelta(days=(begin.weekday() - week_start) % 7) + timedelta(weeks=away)
        return opening, [day for day in (opening + timedelta(days=n) for n in range(7))
                         if day.weekday() in (names or {begin.weekday()})]
    if kind == "MONTHLY":
        year, month = divmod(begin.year * 12 + begin.month - 1 + away, 12)
        opening, spans = date(year, month + 1, 1), [(year, month + 1)]
    else:
        year = begin.year + away
        named = [int(month) for month in rule["BYMONTH"].split(",")] if "BYMONTH" in rule else []
        opening = date(year, 1, 1)
        spans = [(year, month) for month in named or (range(1, 13) if wanted or numbers else [begin.month])]
        if wanted and not named and not numbers:  # "the 20th Monday of the year"
            return opening, by_weekday([opening + timedelta(days=n) for n in range(365 + calendar.isleap(year))], wanted)
    days = []
    for year, month in spans:
        whole = [date(year, month, day + 1) for day in range(calendar.monthrange(year, month)[1])]
        if numbers:
            here = [whole[number - (number > 0)] for number in numbers if number and -len(whole) <= number <= len(whole)]
            days += [day for day in here if not names or day.weekday() in names]
        elif wanted:
            days += by_weekday(whole, wanted)
        elif begin.day <= len(whole):  # a 31st or 29 February is left out where it does not exist
            days.append(whole[begin.day - 1])
    return opening, days


def by_weekday(days, wanted):
    found = []
    for place, weekday in wanted:
        same = [day for day in days if day.weekday() == weekday]
        found += same if not place else [same[place - (place > 0)]] if -len(same) <= place <= len(same) else []
    return found
