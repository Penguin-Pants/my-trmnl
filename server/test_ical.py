import os
import time
import tracemalloc
import unittest
from datetime import date

import ical


def text_of(*events):
    body = "\r\n".join("BEGIN:VEVENT\r\n" + "\r\n".join(event) + "\r\nEND:VEVENT" for event in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}\r\nEND:VCALENDAR\r\n"


class IcalTest(unittest.TestCase):
    def setUp(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Berlin"
        time.tzset()

        def back():
            os.environ.pop("TZ") if old is None else os.environ.update(TZ=old)
            time.tzset()
        self.addCleanup(back)

    def read(self, *events, first=date(2027, 1, 1), last=date(2027, 12, 31)):
        return ical.read_events(text_of(*events), first, last)

    def starts(self, start, rule, *more, **limits):
        return [entry[0] for entry in self.read((f"DTSTART{start}", f"RRULE:{rule}", "SUMMARY:x", *more), **limits)]

    def test_kinds_of_time(self):
        events = self.read(
            ("DTSTART:20270115T130000Z", "DTEND:20270115T140000Z", "SUMMARY:UTC"),
            ("DTSTART;TZID=America/New_York:20270116T080000", "DURATION:PT1H30M", "SUMMARY:New York"),
            ("DTSTART;TZID=W. Europe Standard Time:20270117T080000", "SUMMARY:Unknown zone"),
            ("DTSTART:20270118T080000", "SUMMARY:No zone"),
            ("DTSTART;VALUE=DATE:20270119", "SUMMARY:Day"),
            ("DTSTART;VALUE=DATE:20270120", "DTEND;VALUE=DATE:20270123", "SUMMARY:Three days"))
        self.assertEqual(events, [
            ["2027-01-15T14:00:00", "2027-01-15T15:00:00", False, "UTC"],
            ["2027-01-16T14:00:00", "2027-01-16T15:30:00", False, "New York"],
            ["2027-01-17T08:00:00", "2027-01-17T08:00:00", False, "Unknown zone"],
            ["2027-01-18T08:00:00", "2027-01-18T08:00:00", False, "No zone"],
            ["2027-01-19", "2027-01-20", True, "Day"],
            ["2027-01-20", "2027-01-23", True, "Three days"]])

    def test_texts(self):
        events = self.read(
            ("DTSTART;VALUE=DATE:20270119", "SUMMARY;LANGUAGE=de:Essen\\, Trinken\\n und ", " mehr\\; Spaß",
             "BEGIN:VALARM", "SUMMARY:Alarm", "END:VALARM"),
            ("DTSTART;VALUE=DATE:20270120",))
        self.assertEqual([event[3] for event in events], ["Essen, Trinken und mehr; Spaß", "Busy"])

    def test_broken_input(self):
        for text in ("", "<html>", "BEGIN:VEVENT"):
            with self.assertRaises(ValueError):
                ical.read_events(text, date(2027, 1, 1), date(2027, 2, 1))
        good = ("DTSTART;VALUE=DATE:20270119", "SUMMARY:Good")
        for bad in (("SUMMARY:x",), ("DTSTART:nonsense",), ("DTSTART:20270140T000000Z",),
                    ("DTSTART;VALUE=DATE:20270119", "DTEND:20270119T100000Z"), ("DTSTART;VALUE=DATE:18990101", "RRULE:FREQ=DAILY"),
                    ("DTSTART;VALUE=DATE:20270119", "RRULE:FREQ=WEEKLY;BYDAY=XX"),
                    ("DTSTART;VALUE=DATE:20270119", "RRULE:FREQ=DAILY;INTERVAL=x"),
                    ("DTSTART;VALUE=DATE:20270119", "DURATION:later")):
            self.assertEqual([event[3] for event in self.read(bad, good)], ["Good"], bad)

    def test_only_the_wanted_days(self):
        def titles(first, last):
            return [event[3] for event in self.read(
                ("DTSTART;VALUE=DATE:20270110", "DTEND;VALUE=DATE:20270112", "SUMMARY:a"),
                ("DTSTART:20270115T080000", "SUMMARY:b"), first=date(2027, 1, first), last=date(2027, 1, last))]
        self.assertEqual((titles(1, 9), titles(1, 10), titles(11, 14), titles(13, 14), titles(13, 15)),
                         ([], ["a"], ["a"], [], ["b"]))

    def test_weekly_keeps_the_clock_time_in_summer(self):
        starts = self.starts(";TZID=Europe/Berlin:20270322T170000", "FREQ=WEEKLY;UNTIL=20270405T150000Z")
        self.assertEqual(starts, ["2027-03-22T17:00:00", "2027-03-29T17:00:00", "2027-04-05T17:00:00"])
        self.assertEqual(self.starts(";TZID=Unknown:20270322T170000", "FREQ=WEEKLY;UNTIL=20270405T150000Z"), starts)

    def test_end_in_the_nights_of_the_clock_change(self):
        for day in ("20270328", "20271031"):
            [event] = self.read((f"DTSTART;TZID=Europe/Berlin:{day}T013000", f"DTEND;TZID=Europe/Berlin:{day}T043000"))
            self.assertEqual((event[0][11:], event[1][11:]), ("01:30:00", "04:30:00"), day)

    def test_many_series_do_not_fill_the_memory(self):
        series = [("DTSTART;VALUE=DATE:20270101", "RRULE:FREQ=DAILY", f"SUMMARY:{number:03}") for number in range(300)]
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        events = self.read(*series)
        self.assertLess(tracemalloc.get_traced_memory()[1], 8_000_000)
        self.assertEqual(len(events), ical.MAX_EVENTS)
        self.assertEqual((events[0][0], events[-1][0], events[-1][3]), ("2027-01-01", "2027-01-10", "299"))

    def test_rules(self):
        day = ";VALUE=DATE:"
        for start, rule, wanted in (
                ("20270101", "FREQ=DAILY;INTERVAL=2;COUNT=3", ["01-01", "01-03", "01-05"]),
                ("20270101", "FREQ=DAILY;UNTIL=20270103", ["01-01", "01-02", "01-03"]),
                ("20270104", "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,TH;COUNT=4", ["01-04", "01-07", "01-18", "01-21"]),
                ("20270131", "FREQ=MONTHLY;COUNT=3", ["01-31", "03-31", "05-31"]),
                ("20270112", "FREQ=MONTHLY;BYDAY=2TU;COUNT=3", ["01-12", "02-09", "03-09"]),
                ("20270129", "FREQ=MONTHLY;BYDAY=-1FR;COUNT=2", ["01-29", "02-26"]),
                ("20270131", "FREQ=MONTHLY;BYMONTHDAY=-1;COUNT=3", ["01-31", "02-28", "03-31"]),
                ("20270129", "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1;COUNT=2", ["01-29", "02-26"]),
                ("20270201", "FREQ=YEARLY;BYMONTH=2,5;COUNT=2", ["02-01", "05-01"]),
                ("20270509", "FREQ=YEARLY;BYMONTH=5;BYDAY=2SU", ["05-09"]),
                ("20270201", "FREQ=DAILY;BYMONTH=2;BYDAY=MO;COUNT=2", ["02-01", "02-08"]),
                ("20270201", "FREQ=YEARLY;BYWEEKNO=20", ["02-01"])):
            self.assertEqual([start[5:] for start in self.starts(day + start, rule)], wanted, rule)

    def test_old_series(self):
        self.assertEqual(self.starts(";VALUE=DATE:19500314", "FREQ=YEARLY"), ["2027-03-14"])
        self.assertEqual(self.starts(";VALUE=DATE:20000229", "FREQ=YEARLY", last=date(2028, 12, 31)), ["2028-02-29"])
        self.assertEqual(self.starts(";VALUE=DATE:20200101", "FREQ=WEEKLY;COUNT=367"), ["2027-01-06"])
        week = self.starts(";VALUE=DATE:20200106", "FREQ=WEEKLY;INTERVAL=3", last=date(2027, 2, 28))
        self.assertEqual(week, ["2027-01-11", "2027-02-01", "2027-02-22"])
        self.assertEqual(self.starts(";VALUE=DATE:19000101", "FREQ=MONTHLY;INTERVAL=1", last=date(2027, 2, 28)),
                         ["2027-01-01", "2027-02-01"])

    def test_exceptions_of_a_series(self):
        series = ("UID:1", "DTSTART;TZID=Europe/Berlin:20270104T170000", "RRULE:FREQ=WEEKLY;COUNT=5", "SUMMARY:Swimming",
                  "EXDATE;TZID=Europe/Berlin:20270111T170000", "RDATE;TZID=Europe/Berlin:20270106T170000")
        moved = ("UID:1", "RECURRENCE-ID:20270118T160000Z", "DTSTART:20270119T160000Z", "SUMMARY:Swimming, moved")
        cancelled = ("UID:1", "RECURRENCE-ID:20270125T160000Z", "DTSTART:20270125T160000Z", "STATUS:CANCELLED")
        bare = ("UID:1", "RECURRENCE-ID:20270125T160000Z", "STATUS:CANCELLED")  # a cancelled day needs no start
        self.assertEqual(self.read(series, moved, bare), self.read(series, moved, cancelled))
        self.assertEqual([(event[0][5:13], event[3]) for event in self.read(series, moved, cancelled)],
                         [("01-04T17", "Swimming"), ("01-06T17", "Swimming"), ("01-19T17", "Swimming, moved"),
                          ("02-01T17", "Swimming")])

    def test_large_calendar_is_cut(self):
        events = self.read(*[("DTSTART;VALUE=DATE:20270101", "RRULE:FREQ=DAILY", f"SUMMARY:{n}") for n in range(10)])
        self.assertEqual(len(events), ical.MAX_EVENTS)


if __name__ == "__main__":
    unittest.main()
