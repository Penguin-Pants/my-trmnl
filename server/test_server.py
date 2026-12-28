import base64
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import unittest
import unittest.mock
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image

import server

TESTS_LOOK, WEATHER_LOOK, DEPARTURES_LOOK = server.TESTS_LOOK, server.WEATHER_LOOK, server.DEPARTURES_LOOK


def hours_from(start, count):
    return [(start + timedelta(hours=number)).strftime("%Y-%m-%dT%H:%M") for number in range(count)]


# shape of an Open-Meteo answer, from its documentation
TODAY = datetime.now(timezone.utc).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
DAYS = [(TODAY + timedelta(number)).date().isoformat() for number in range(5)]
FORECAST = {
    "utc_offset_seconds": 0,
    "current": {"time": f"{DAYS[0]}T00:15", "temperature_2m": 5.2, "weather_code": 3, "apparent_temperature": 2.4,
                "wind_speed_10m": 14.4, "is_day": 1},
    "hourly": {"time": hours_from(TODAY, 120), "temperature_2m": [number % 9 for number in range(120)],
               "precipitation_probability": [number % 100 for number in range(119)] + [None],
               "weather_code": [61] * 120, "is_day": [1] * 120},
    "daily": {"time": DAYS, "weather_code": [61, 61, 71, 3, 0],
              "temperature_2m_max": [7.6, 10.1, 8.7, 8.1, 7.0], "temperature_2m_min": [4.6, 5.3, 4.7, 4.7, 2.0],
              "precipitation_probability_max": [55, 85, 18, None, 0],
              "sunrise": [f"{day}T08:15" for day in DAYS], "sunset": [f"{day}T16:33" for day in DAYS]},
}
CITY = {"results": [{"name": "Tübingen", "admin1": "Baden-Württemberg", "country": "Deutschland",
                     "latitude": 48.52, "longitude": 9.06}]}


# shape of the VVS answers, from the EFA JSON documentation. The stop and the lines are invented.
STOP = {"id": "de:00000:1", "name": "Musterplatz"}
STOPS = {"locations": [
    {"id": "de:00000:2", "name": "Musterstadt, Musterweg", "type": "stop", "matchQuality": 500},
    {"id": "de:00000:1", "name": "Musterstadt, Musterplatz", "disassembledName": "Musterplatz", "type": "stop",
     "matchQuality": 900, "isBest": True},
    {"id": "street:1", "name": "Musterstraße", "type": "street", "matchQuality": 950}]}


def ride(minutes, line="U92", to="Messe", late=None, **changes):
    def moment(more):
        return (datetime.now(timezone.utc) + timedelta(minutes=more, seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    event = {"departureTimePlanned": moment(minutes),
             "transportation": {"name": f"Stadtbahn {line}", "number": line, "destination": {"name": to}}}
    return event | ({} if late is None else {"departureTimeEstimated": moment(minutes + late)}) | changes


# shape of the Coinbase answer, from its documentation. The prices are invented.
RATES = {"data": {"currency": "BTC", "rates": {"AED": "300000.5", "EUR": "81234.56", "USD": "95432.10"}}}


def fake_fetch(url):
    if isinstance(url, Request):
        return RATES
    if "XML_STOPFINDER" in url:
        return STOPS
    if "XML_DM" in url:
        return {"stopEvents": [ride(5), ride(15), ride(8, "U91", "Nordstadt", late=3)]}
    return CITY if "geocoding" in url else FORECAST


def picture_bytes(size=(800, 480), color="white", kind="PNG", black_box=None, mode="RGB", **options):
    image = Image.new(mode, size, color)
    if black_box:
        image.paste("black", black_box)
    out = io.BytesIO()
    image.save(out, kind, **options)
    return out.getvalue()


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.make_server(0)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        server.DB_PATH = Path(folder.name) / "test.db"
        patcher = unittest.mock.patch.object(server, "fetch_json", side_effect=fake_fetch)
        self.web = patcher.start()  # tests never use the network
        self.addCleanup(patcher.stop)
        server.board_tried.clear()
        # most tests start with one text slide
        self.save(slides=[self.text_slide(1)], kids=[], tests=[])

    def fetch(self, path, headers={}, body=None):
        with urlopen(Request(self.base + path, data=body, headers=headers)) as r:
            return r.headers, r.read()

    def post(self, path, data, headers={}):
        return json.loads(self.fetch(path, headers, json.dumps(data).encode())[1])

    def save(self, headers={}, **changes):
        return self.post("/save", server.document() | changes, headers)

    def refused(self, code, path, body, headers={}):
        with self.assertRaises(HTTPError) as caught:
            self.fetch(path, headers, body if isinstance(body, bytes) else json.dumps(body).encode())
        self.assertEqual(caught.exception.code, code)
        message = json.loads(caught.exception.read())["error"]
        caught.exception.close()
        return message

    def refused_save(self, code=400, **changes):
        return self.refused(code, "/save", server.document() | changes)

    def text_slide(self, number, text="Hallo", size="medium", **changes):
        item = {"id": 1, "kind": "text", "text": text, "size": size, "x": 400, "y": 220}
        return {"id": number, "type": "free", "hidden": False, "photo": None, "crop": 50, "items": [item]} | changes

    def photo_slide(self, number, photo, **changes):
        return self.text_slide(number, photo=photo, items=[]) | changes

    def school_slide(self, number=8, hidden=False, **look):
        return {"id": number, "type": "tests", "hidden": hidden, "look": TESTS_LOOK | look}

    def weather_slide(self, number=9, hidden=False, **look):
        return {"id": number, "type": "weather", "hidden": hidden, "look": WEATHER_LOOK | look}

    def art_slide(self, number=5, hidden=False, **look):
        return {"id": number, "type": "art", "hidden": hidden, "look": {"size": "whole", "name": True, "lang": "en"} | look}

    def mountain_slide(self, number=6, hidden=False, **look):
        return {"id": number, "type": "mountain", "hidden": hidden, "look": {"name": True, "lang": "en"} | look}

    def word_slide(self, number=4, hidden=False, **look):
        return {"id": number, "type": "word", "hidden": hidden, "look": {"example": True, "lang": "de"} | look}

    def departures_slide(self, number=7, hidden=False, **look):
        return {"id": number, "type": "departures", "hidden": hidden, "look": DEPARTURES_LOOK | {"stop": STOP} | look}

    def school_data(self, count=1, kids=1, **changes):
        names = [{"id": number, "name": f"Kid {number}"} for number in range(1, kids + 1)]
        tests = [{"id": number + 1, "kid": number % kids + 1, "subject": "Maths", "note": "",
                  "date": (date.today() + timedelta(number)).isoformat()} | changes for number in range(count)]
        return {"kids": names, "tests": tests}

    def draw(self, slide, kids=(), tests=(), portrait=False):
        return server.render(slide, list(kids), list(tests), portrait)

    def old_database(self, pictures=0, **settings):
        """A database of the page before slides."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        server.DB_PATH = Path(folder.name) / "old.db"
        (Path(folder.name) / "pictures").mkdir()
        with closing(sqlite3.connect(server.DB_PATH)) as db, db:
            db.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE pictures (id INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER)")
            db.execute("CREATE TABLE kids (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
            db.execute("CREATE TABLE tests (id INTEGER PRIMARY KEY AUTOINCREMENT, kid INTEGER,"
                       " subject TEXT, date TEXT, note TEXT)")
            db.executemany("INSERT INTO settings VALUES (?, ?)", settings.items())
            for number in range(1, pictures + 1):
                db.execute("INSERT INTO pictures (position) VALUES (?)", (number * 10,))
                server.picture_path(number).write_bytes(picture_bytes())
            db.execute("INSERT INTO kids (name) VALUES ('Kid A')")
            db.execute("INSERT INTO tests (kid, subject, date, note) VALUES (1, 'Maths', '2000-01-01', 'old')")
            db.execute("INSERT INTO tests (kid, subject, date, note) VALUES (1, 'Art', '2099-01-01', '')")

    # ---- data of the old page

    def test_old_data_becomes_slides(self):
        self.old_database(pictures=2, message="Hallo\nzwei", size="large", minutes="45", text_pos="3", picture_pos="1",
                          weather_pos="2", weather_on="0", tests_pos="4", current="picture", picture="2",
                          battery="4.02", city="Ulm")
        doc = server.document()
        slides = doc["slides"]
        self.assertEqual([(s["type"], s["hidden"], s.get("photo"), s.get("crop")) for s in slides],
                         [("free", False, 1, 10), ("free", False, 2, 20), ("weather", True, None, None),
                          ("free", False, None, 50), ("tests", False, None, None)])
        self.assertEqual((slides[3]["items"][0]["text"], slides[3]["items"][0]["size"]), ("Hallo\nzwei", "large"))
        self.assertEqual((doc["minutes"], doc["kids"]), (45, [{"id": 1, "name": "Kid A"}]))
        self.assertEqual([test["subject"] for test in doc["tests"]], ["Maths", "Art"])
        self.assertEqual(server.select(False)[0], slides[1])  # the device goes on where it was
        self.assertEqual((server.load()["battery"], server.load()["city"]), ("4.02", "Ulm"))
        self.assertEqual(server.document(), doc)  # once only
        self.save(slides=slides[1:])
        self.assertEqual(len(server.document()["slides"]), 4)
        self.assertEqual(server.load()["message"], "Hallo\nzwei")  # the old settings stay
        self.save(slides=server.document()["slides"])  # and what was converted can be saved again

    def test_old_data_with_nothing_to_show(self):
        self.old_database(message="", text_on="0", weather_on="0", tests_on="0")  # only pictures, but there are none
        slides = server.document()["slides"]
        self.assertEqual([slide["hidden"] for slide in slides], [False, True, True])
        self.assertEqual(slides[0]["items"], [])
        self.assertEqual(len(self.fetch("/image.raw")[1]), 48000)

    def test_longest_old_message_still_fits(self):
        self.old_database(message="W" * 1000, size="small")
        self.save(minutes=30)

    def test_old_database_is_converted_once_by_many_requests(self):
        self.old_database(pictures=3)
        threads = [threading.Thread(target=server.document) for _ in range(8)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual(len(server.document()["slides"]), 6)

    # ---- device

    def test_image_and_preview_are_the_same_picture(self):
        photo = self.upload(picture_bytes(color=(120, 120, 120)))["photo"]
        server.refresh_weather()
        slides = [self.text_slide(1), self.photo_slide(2, photo), self.weather_slide(), self.school_slide(),
                  self.art_slide(), self.mountain_slide(), self.word_slide()]
        self.save(slides=slides, **self.school_data(3))
        server.refresh_weather()
        for slide in slides[1:] + slides[:1]:
            _, ahead = self.fetch("/preview.png")  # the next timed update
            headers, raw = self.fetch("/image.raw", {"X-Wake": "timer"})
            self.assertEqual((headers["Content-Length"], headers["Content-Type"]), ("48000", "application/octet-stream"))
            _, saved = self.fetch(f"/preview.png?slide={slide['id']}")
            edited = base64.b64decode(self.post("/preview", self.school_data(3) | {"slide": slide})["png"])
            for png in (ahead, saved, edited):
                picture = Image.open(io.BytesIO(png))
                self.assertEqual(picture.size, (800, 480))
                # the minute in the footer may change between the requests, so compare above it
                self.assertEqual(picture.convert("1").tobytes()[: 460 * 100], raw[: 460 * 100], slide["type"])
            self.assertIn(0, [byte >> 7 for byte in raw[: 460 * 100]], slide["type"])

    def test_device_report_is_kept(self):
        self.fetch("/image.raw", {"X-Battery": "4.02", "X-Wake": "button"})
        self.fetch("/preview.png")
        self.fetch("/image.raw")
        for bad in ("abc", "nan", "99"):
            self.fetch("/image.raw", {"X-Battery": bad})
        self.assertEqual(server.load()["battery"], "4.02")
        state = json.loads(self.fetch("/state")[1])
        self.assertEqual((state["battery"], state["low"], bool(state["seen"])), (4.02, False, True))

    def test_low_battery_is_shown(self):
        normal = self.fetch("/image.raw", {"X-Battery": "4.0"})[1]
        low = self.fetch("/image.raw", {"X-Battery": "3.3"})[1]
        self.assertNotEqual(normal, low)
        self.assertTrue(json.loads(self.fetch("/state")[1])["low"])

    def test_battery_percent_follows_the_curve(self):
        self.assertEqual([server.battery_percent(volts) for volts in (0.5, 3.27, 3.49, 3.75, 3.88, 4.15, 4.3)],
                         [0, 0, 20, 50, 75, 100, 100])
        steps = [server.battery_percent(volts / 100) for volts in range(300, 450)]
        self.assertEqual(steps, sorted(steps))

    def test_battery_is_on_every_slide_in_both_directions(self):
        def corner(slide, portrait):
            image = server.render(slide, [], [], portrait)
            box = (image.width - 70, image.height - 19, image.width, image.height)
            return image.crop(box).convert("L").histogram()[0]  # number of black dots
        for slide in (self.text_slide(1), self.weather_slide(), self.school_slide(), self.art_slide(), self.mountain_slide(), self.word_slide()):
            for portrait in (False, True):
                dots = {}
                for volts in ("", "3.3", "3.6", "4.2"):
                    server.store(battery=volts)
                    dots[volts] = corner(slide, portrait)
                self.assertEqual(dots[""], 0)  # nothing before the first report
                self.assertTrue(0 < dots["3.6"] < dots["4.2"] < dots["3.3"], dots)  # low is white on black

    def wake(self, reason):
        self.fetch("/image.raw", {"X-Wake": reason} if reason else {})
        return int(server.load()["slide"])

    def test_only_timer_and_button_move_to_the_next_slide(self):
        self.save(slides=[self.text_slide(1), self.text_slide(2), self.text_slide(3, hidden=True), self.text_slide(4)])
        self.assertEqual(self.wake("power"), 1)
        self.fetch("/preview.png")
        self.fetch("/state")
        self.assertEqual([self.wake(reason) for reason in (None, "timer", "power", "button", "timer")], [1, 2, 2, 4, 1])
        self.assertEqual(self.fetch("/image.raw")[0]["X-Sleep-Seconds"], "3600")
        self.save(minutes=45)
        self.assertEqual(self.fetch("/image.raw")[0]["X-Sleep-Seconds"], "2700")

    def test_sleep_period_moves_the_next_update(self):
        def seconds(now, minutes=60, on=True, start="23:00", end="06:00"):
            doc = {"minutes": minutes, "quiet": {"on": on, "from": start, "to": end}}
            return server.sleep_seconds(doc, datetime.fromisoformat(f"2027-01-04T{now}"))
        hour = 3600
        self.assertEqual(seconds("21:59:59"), hour)  # wakes just before the period
        self.assertEqual(seconds("22:00:00"), 8 * hour)
        self.assertEqual(seconds("22:30:00"), 7.5 * hour)
        self.assertEqual(seconds("02:00:00"), 4 * hour)  # the button woke it at night
        self.assertEqual(seconds("05:30:00"), hour)
        self.assertEqual(seconds("05:00:00"), hour)
        self.assertEqual(seconds("22:30:00", on=False), hour)
        self.assertEqual(seconds("12:50:00", 15, start="13:00", end="14:30"), 100 * 60)  # by day
        self.assertEqual(seconds("14:20:00", 15, start="13:00", end="14:30"), 15 * 60)
        self.assertEqual(seconds("22:00:00", 1440), 24 * hour)
        self.assertEqual(seconds("23:30:00", 1440), 6.5 * hour)  # the device cannot sleep longer than a day
        self.save(minutes=7)
        self.assertEqual(self.fetch("/image.raw")[0]["X-Sleep-Seconds"], "420")
        quiet = {"on": True, "from": "00:00", "to": "23:59"}
        self.assertEqual(self.save(quiet=quiet)["quiet"], quiet)
        now = datetime.now()
        left = (now.replace(hour=23, minute=59, second=0, microsecond=0) - now).total_seconds()
        if left > 480:
            self.assertAlmostEqual(int(self.fetch("/image.raw")[0]["X-Sleep-Seconds"]), left, delta=5)
        for bad in ({"from": "24:00"}, {"to": "6:00"}, {"to": None}, {"from": "23:59"}):
            self.refused_save(quiet=quiet | bad)
        self.assertEqual(server.document()["quiet"], quiet)

    @unittest.skipUnless(hasattr(time, "tzset"), "Windows cannot change the time zone of a program")
    def test_summer_time_does_not_change_the_interval(self):
        def restore():
            os.environ.pop("TZ") if old is None else os.environ.update(TZ=old)
            time.tzset()
        old = os.environ.get("TZ")
        self.addCleanup(restore)
        os.environ["TZ"] = "CET-1CEST,M3.5.0,M10.5.0/3"  # Germany
        time.tzset()

        def seconds(now, on, minutes=120, fold=0, end="06:00"):
            doc = {"minutes": minutes, "quiet": {"on": on, "from": "23:00", "to": end}}
            return server.sleep_seconds(doc, datetime.fromisoformat(now).replace(fold=fold))
        for now, fold in (("2027-03-28T01:30", 0), ("2027-10-31T01:30", 0), ("2027-10-31T02:30", 1)):
            self.assertEqual(seconds(now, False, fold=fold), 7200)
        self.assertEqual(seconds("2027-03-27T22:00", True), 7 * 3600)  # one hour shorter
        self.assertEqual(seconds("2027-10-30T22:00", True), 9 * 3600)
        self.assertEqual(seconds("2027-10-31T02:10", True, 5, fold=1, end="02:30"), 20 * 60)
        self.assertEqual(seconds("2027-10-30T06:00", True, 1440), 24 * 3600)

    def test_night_slide_is_shown_from_the_start_to_the_end_of_the_sleep_period(self):
        night = self.text_slide(3, "Good night", night=True)
        self.save(slides=[self.text_slide(1), night, self.text_slide(2)], quiet={"on": True, "from": "23:00", "to": "06:00"})
        drawn, now = [], datetime(2027, 1, 4)
        real_render = server.render

        class Clock(datetime):
            @classmethod
            def now(cls, zone=None):
                return now

        def render(slide, *rest):
            drawn.append(slide["id"])
            return real_render(slide, *rest)

        def ask(clock, wake="timer"):
            nonlocal now
            now = datetime.fromisoformat(f"2027-01-04T{clock}")
            seconds = int(self.fetch("/image.raw", {"X-Wake": wake})[0]["X-Sleep-Seconds"])
            return drawn[-1], seconds, int(server.load()["slide"])
        hour = 3600
        with unittest.mock.patch.object(server, "datetime", Clock), unittest.mock.patch.object(server, "render", render):
            self.assertEqual(ask("21:00:00", "power"), (1, hour, 1))
            self.assertEqual(ask("22:00:00"), (2, hour, 2))
            self.assertEqual(ask("22:20:00"), (1, 40 * 60, 1))  # wakes at 23:00 for the night slide
            self.assertEqual(ask("22:54:59"), (2, 301, 2))
            self.assertEqual(ask("22:55:00"), (3, 7 * hour + 300, 2))  # the clock of the device was fast
            self.assertEqual(ask("23:00:10"), (3, 7 * hour - 10, 2))  # the place in the list stays
            self.assertEqual(ask("02:00:00", "power"), (3, 4 * hour, 2))
            self.assertEqual(ask("02:00:00", "button"), (1, hour, 1))  # then the night slide comes back
            self.assertEqual(ask("03:00:00"), (3, 3 * hour, 1))
            self.assertEqual(ask("05:30:00", "button"), (2, 30 * 60, 2))
            self.assertEqual(ask("05:54:59"), (3, 301, 2))
            self.assertEqual(ask("05:55:00"), (1, hour, 1))
            self.assertEqual(ask("06:00:00"), (2, hour, 2))
            self.save(minutes=1440)
            self.assertEqual(ask("06:00:00"), (1, 17 * hour, 1))
            self.save(quiet={"on": True, "from": "13:00", "to": "14:30"})  # by day
            self.assertEqual(ask("13:00:00"), (3, 1.5 * hour, 1))
            self.save(quiet={"on": False, "from": "13:00", "to": "14:30"}, minutes=60)
            self.assertEqual(ask("13:00:00"), (2, hour, 2))
            self.save(quiet={"on": True, "from": "13:00", "to": "14:30"},
                      slides=[self.text_slide(1), night | {"hidden": True}, self.text_slide(2)])
            self.assertEqual(ask("13:00:00"), (1, 1.5 * hour, 1))  # as without a night slide

    def test_a_slow_answer_does_not_move_the_end_of_the_night(self):
        self.save(slides=[self.text_slide(1), self.text_slide(2, night=True)], quiet={"on": True, "from": "23:00", "to": "06:00"})
        ticks = {"now": datetime(2027, 1, 4, 5, 54, 59)}

        class Clock(datetime):
            @classmethod
            def now(cls, zone=None):
                ticks["now"] += timedelta(seconds=0.4)  # the time goes on while the picture is drawn
                return ticks["now"]
        with unittest.mock.patch.object(server, "datetime", Clock):
            for start, seconds in (("05:54:59", 301), ("22:54:59", 301)):
                ticks["now"] = datetime.fromisoformat(f"2027-01-04T{start}")
                self.assertAlmostEqual(int(self.fetch("/image.raw", {"X-Wake": "timer"})[0]["X-Sleep-Seconds"]), seconds, delta=2)

    def test_night_slide_comes_back_and_only_one_is_allowed(self):
        day, night = self.text_slide(1), self.text_slide(2, night=True)
        self.save(slides=[day, night])
        self.assertEqual(server.document()["slides"], [day, night])
        self.assertEqual(json.loads(self.fetch("/state")[1])["next"], 1)
        for slides in ([night], [day | {"hidden": True}, night], [day, night, night | {"id": 3}]):
            self.assertTrue(self.refused_save(slides=slides))
        self.assertEqual(server.document()["slides"], [day, night])
        self.assertNotIn("night", server.check_slide(day | {"night": False}, set(), server.LANDSCAPE))

    def test_moved_hidden_and_deleted_slides_do_not_break_the_order(self):
        one, two, three = (self.text_slide(number) for number in (1, 2, 3))
        self.save(slides=[one, two, three])
        self.assertEqual([self.wake("power"), self.wake("timer")], [1, 2])
        self.save(slides=[one, three])  # 2 is on the device: 3 took its place and is next
        self.assertEqual(json.loads(self.fetch("/state")[1])["next"], 3)
        self.assertEqual(self.wake("timer"), 3)
        self.save(slides=[three, one, two])
        self.assertEqual(self.wake("timer"), 1)
        self.save(slides=[three, one | {"hidden": True}, two])
        self.assertEqual(self.wake("power"), 2)
        self.save(slides=[three])
        self.assertEqual([self.wake("timer"), self.wake("timer")], [3, 3])

    # ---- saving

    def test_saved_document_comes_back(self):
        text = 'Äpfel <b>"&\nzwei'
        photo = self.upload()["photo"]
        slides = [self.text_slide(5, text, "huge", photo=photo, crop=0), self.weather_slide(view="simple", show=["sun"]),
                  self.school_slide(style="table", gap="Large", rows="Wide", side=True, cols=["note", "date"])]
        slides[0]["items"].append({"id": 2, "kind": "symbol", "text": "★", "size": "small", "x": 0, "y": 480})
        data = self.school_data(2, 2)
        version = server.document()["version"]
        state = self.save(slides=slides, minutes=1440, **data)
        self.assertEqual(state["version"], version + 1)
        for source in (state, json.loads(self.fetch("/state")[1])):
            self.assertEqual({name: source[name] for name in ("slides", "minutes", "kids", "tests")},
                             {"slides": slides, "minutes": 1440, **data})
        self.assertEqual(state["photos"], {str(photo): [800, 480]})

    def test_bad_input_changes_nothing(self):
        self.save(slides=[self.text_slide(1), self.weather_slide(), self.school_slide()], **self.school_data(1))
        before = server.document()
        good = self.text_slide(1)
        item = good["items"][0]
        many = [item | {"id": number} for number in range(1, 32)]
        for bad in (good | {"id": 0}, good | {"id": "1"}, good | {"id": True}, good | {"id": 2**53},
                    good | {"type": "html"}, good | {"photo": 99}, good | {"photo": "../x"}, good | {"crop": 101},
                    good | {"crop": -1}, good | {"items": many}, good | {"items": [item, item]}, good | {"items": None},
                    good | {"hidden": True},
                    *(good | {"items": [item | change]} for change in (
                        {"x": 801}, {"x": -1}, {"y": 481}, {"x": 1.5}, {"size": "giant"}, {"kind": "link"},
                        {"text": "a" * 1001}, {"text": "a\n" * 200}, {"text": 5}, {"text": "\ud800"},
                        {"kind": "symbol", "text": "★★"}, {"kind": "symbol", "text": ""})),
                    self.weather_slide(view="x"), self.weather_slide(show=["x"]), self.weather_slide(show=["sun", "sun"]),
                    self.school_slide(cols=[]), self.school_slide(cols=["date", "date"]), self.school_slide(cols="date"),
                    self.school_slide(gap="Huge"), self.school_slide(rows=3),
                    self.school_slide(title="x" * 61), self.school_slide(title=None),
                    *(self.school_slide(moves=moves) for moves in (
                        None, {}, {"landscape": {}, "portrait": {"x": [0, 0]}}, {"landscape": {"1": [0, 801]}, "portrait": {}},
                        {"landscape": {"1": [0]}, "portrait": {}}, {"landscape": {"1": [0.5, 0]}, "portrait": {}},
                        {"landscape": {str(number): [0, 1] for number in range(1, 52)}, "portrait": {}})), {}, [], None, "x"):
            self.assertTrue(self.refused_save(slides=[bad]), bad)
        for bad in ([], [good, good], [self.weather_slide(1), self.weather_slide(2)],
                    [self.school_slide(1), self.school_slide(2)], [self.text_slide(n) for n in range(1, 62)]):
            self.refused_save(slides=bad)
        for minutes in (0, 1441, "60", None, 1.5):
            self.refused_save(minutes=minutes)
        for body in (b"", b"{", b"[]", b"null", b"\xff", b"[" * 5000):
            self.refused(400, "/save", body)
            self.refused(400, "/preview", body)
        self.refused(413, "/save", b" " * (server.MAX_BODY + 1))
        self.assertEqual(server.document(), before)
        self.save(slides=[self.text_slide(n) for n in range(1, 61)], minutes=1)  # exactly on the limits
        self.save(slides=[good | {"items": many[:30]}], minutes=1440)

    def test_bad_school_input_changes_nothing(self):
        good = self.school_data(1)
        self.save(**good)
        before = server.document()
        test, kid = good["tests"][0], good["kids"][0]
        for bad in ({"date": "2099-13-01"}, {"date": "x"}, {"date": None}, {"subject": "  "}, {"subject": "x" * 41},
                    {"note": "x" * 81}, {"kid": 999}, {"id": 0}, {"id": None}):
            self.refused_save(tests=[test | bad])
        self.refused_save(tests=[test, test])
        self.refused_save(tests=self.school_data(201)["tests"])
        for bad in ([{"id": 1, "name": " "}], [{"id": 1, "name": "x" * 31}], [kid, kid], self.school_data(0, 9)["kids"]):
            self.refused_save(kids=bad)
        self.refused_save(kids=[])  # the test would belong to nobody
        self.assertEqual(server.document(), before)
        self.save(**self.school_data(200, 8, subject="x" * 40, note="x" * 80))

    def test_two_pages_cannot_overwrite_each_other(self):
        first = second = server.document()
        self.post("/save", first | {"minutes": 10})
        self.refused(409, "/save", second | {"minutes": 20})
        self.assertEqual(server.document()["minutes"], 10)

    def test_answer_names_the_version_of_its_own_save(self):
        real_state, first = server.state, server.document()

        def other_page_saves_in_between():
            self.assertTrue(server.save(server.document() | {"minutes": 20}))
            return real_state()

        with unittest.mock.patch.object(server, "state", other_page_saves_in_between):
            answer = self.post("/save", first | {"minutes": 10})
        self.assertEqual(answer["version"], first["version"] + 1)
        self.refused(409, "/save", first | {"minutes": 30, "version": answer["version"]})
        self.assertEqual(server.document()["minutes"], 20)

    def test_other_websites_cannot_save(self):
        evil = {"Origin": "http://evil.example"}
        for path in ("/save", "/preview", "/city", "/upload", "/calendar", "/forget",
                     "/shopping/add", "/shopping/tick", "/shopping/say"):
            self.refused(403, path, server.document(), evil)
        self.save(headers={"Origin": self.base})

    def test_page_is_complete(self):
        page = self.fetch("/")[1].decode()
        for credit in ("https://open-meteo.com/", "https://creativecommons.org/licenses/by/4.0/", "https://www.geonames.org"):
            self.assertIn(credit, page)
        symbols = re.search(r"const SYMBOLS = \{(.*?)\n\};", page, re.S)[1]
        self.assertEqual("".join(re.findall(r'^  "(.)":', symbols, re.M)), server.SYMBOLS)
        self.assertNotRegex(page, r'(src|href)="https?://[^"]+\.(js|css|woff2?)')  # works without the internet

    # ---- texts and symbols

    def test_text_stays_on_the_screen(self):
        for size in server.SIZES:
            for text, x, y in (("W" * 300, 400, 220), ("Hallo", 0, 0), ("Hallo", 800, 480)):
                slide = self.text_slide(1, text, size)
                slide["items"][0].update(x=x, y=y)
                left, top, width, height = self.box(slide)
                self.assertTrue(left >= 0 and top >= 0 and left + width <= 800 and top + height <= 480, (size, x))
                image = self.draw(slide)
                for edge in (0, 799):
                    column = [image.getpixel((edge, line)) for line in range(460)]
                    self.assertNotIn(0, column, f"{size} touches x={edge}")  # white reads as 1 or 255
                self.assertEqual(image.crop((0, 0, 800, 460)).getextrema()[0], 0, "text is drawn")

    def box(self, slide):
        x, y, width, height = self.post("/preview", {"kids": [], "tests": [], "slide": slide})["boxes"]["1"]
        return x - width / 2, y - height / 2, width, height

    def test_symbols_are_drawn_in_their_box(self):
        for symbol in server.SYMBOLS:
            slide = self.text_slide(1, items=[{"id": 1, "kind": "symbol", "text": symbol, "size": "large", "x": 400, "y": 200}])
            left, top, right, bottom = Image.eval(self.draw(slide).convert("L").crop((0, 0, 800, 460)),
                                                  lambda value: 255 - value).getbbox()
            self.assertLessEqual(max(abs(left + right - 800), abs(top + bottom - 400)), 4, symbol)
            self.assertAlmostEqual(max(right - left, bottom - top), 80, delta=3, msg=symbol)

    def test_empty_text_and_text_on_a_photo(self):
        photo = self.upload(picture_bytes(color="black"))["photo"]
        plain = self.draw(self.photo_slide(1, photo))
        self.assertEqual(plain.tobytes()[: 460 * 100], self.draw(self.text_slide(1, " ", photo=photo)).tobytes()[: 460 * 100])
        image = self.draw(self.text_slide(1, "Hallo", photo=photo))
        self.assertEqual({image.getpixel((400, y)) > 0 for y in (100, 400)}, {False})
        left, top, width, _ = self.box(self.text_slide(1, "Hallo", photo=photo))
        self.assertTrue(image.getpixel((round(left + width / 2), round(top) + 2)))  # a white field behind the text

    def test_font_has_german_letters(self):
        font = server.load_font(40)
        missing = bytes(font.getmask("\uffff"))
        for letter in "ÄÖÜäöüß…°–" + server.SYMBOLS:
            self.assertNotEqual(bytes(font.getmask(letter)), missing, letter)

    # ---- photos

    def upload(self, data=None, headers={}):
        return json.loads(self.fetch("/upload", headers, data or picture_bytes())[1])

    def stored(self):
        with closing(server.connect()) as db:
            return server.picture_numbers(db)

    def test_phone_rotation_and_transparency(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # rotate 90 degrees clockwise to show
        answer = self.upload(picture_bytes((960, 480), kind="JPEG", black_box=(0, 0, 480, 480), exif=exif))
        self.assertEqual(answer["size"], [800, 1600])
        with Image.open(server.picture_path(answer["photo"])) as stored:
            self.assertEqual(stored.size, (800, 1600))
            self.assertLess(stored.getpixel((400, 100)), 20)
            self.assertGreater(stored.getpixel((400, 1500)), 235)
            self.assertFalse(stored.getexif())
        with Image.open(server.picture_path(self.upload(picture_bytes(color=(0, 0, 0, 0), mode="RGBA"))["photo"])) as stored:
            self.assertEqual(stored.getpixel((400, 240)), 255)

    def test_crop_moves_the_photo(self):
        photo = self.upload(picture_bytes((800, 1600), black_box=(0, 0, 800, 800)))["photo"]
        for crop, white in ((0, False), (100, True)):
            image = self.draw(self.photo_slide(1, photo, crop=crop))
            self.assertEqual(bool(image.getpixel((400, 100))), white)

    def test_lost_photo_file_does_not_stop_the_device(self):
        photo = self.upload()["photo"]
        self.save(slides=[self.photo_slide(1, photo)])
        server.picture_path(photo).unlink()
        self.assertEqual(len(self.fetch("/image.raw")[1]), 48000)
        self.fetch("/state")

    def test_bad_pictures_are_refused(self):
        for bad in (b"not a picture", picture_bytes((900, 100)), picture_bytes(kind="GIF"), picture_bytes()[:100]):
            self.refused(400, "/upload", bad)
        with unittest.mock.patch.object(server, "MAX_UPLOAD", 100):
            self.refused(413, "/upload", picture_bytes())
        with unittest.mock.patch.object(server, "MAX_PIXELS", 800 * 480 - 1):
            self.refused(400, "/upload", picture_bytes())
        self.assertEqual(self.stored(), set())

    def test_removed_photos_stay_for_undo_and_then_go(self):
        first, second = self.upload()["photo"], self.upload()["photo"]
        both = [self.photo_slide(1, first), self.photo_slide(2, second)]
        self.save(slides=both)
        for number in (first, second):
            os.utime(server.picture_path(number), (0, 0))  # uploaded long ago
        self.save(slides=both[:1])
        server.remove_unused_pictures()
        self.assertEqual(self.stored(), {first, second})
        self.save(slides=both)  # Undo
        self.save(slides=both[:1])
        os.utime(server.picture_path(second), (time.time() - server.PICTURE_GRACE - 1,) * 2)
        server.remove_unused_pictures()
        self.assertEqual(self.stored(), {first})
        self.assertFalse(server.picture_path(second).exists())
        self.refused_save(slides=both)

    def test_photo_limit_makes_room_first(self):
        with unittest.mock.patch.object(server, "MAX_PICTURES", 2):
            first, second = self.upload()["photo"], self.upload()["photo"]
            self.refused(400, "/upload", picture_bytes())  # both can be waiting for their slide
            self.save(slides=[self.photo_slide(1, first)])
            os.utime(server.picture_path(second), (0, 0))
            third = self.upload()["photo"]
            self.assertEqual(self.stored(), {first, third})

    # ---- weather

    def test_weather_slide_is_in_the_rotation_and_never_fetches(self):
        self.save(slides=[self.text_slide(1), self.weather_slide()])
        server.refresh_weather()
        self.web.reset_mock()
        self.assertEqual(self.wake("timer"), 9)
        self.assertEqual(len(self.fetch("/image.raw")[1]), 48000)
        self.fetch("/state")
        self.web.assert_not_called()

    def test_refresh_is_cached_and_a_failure_keeps_the_old_forecast(self):
        server.refresh_weather()
        self.save(slides=[self.text_slide(1), self.weather_slide(hidden=True)])
        server.refresh_weather()
        self.web.assert_not_called()  # nobody looks at it
        self.save(slides=[self.weather_slide()])
        server.refresh_weather()
        server.refresh_weather()
        self.assertEqual(self.web.call_count, 1)
        before = server.load()["forecast"]
        server.store(fetched="0")
        for failure in (OSError("no DNS"), ValueError("not JSON")):
            self.web.side_effect = failure
            server.refresh_weather()
        self.web.side_effect = lambda url: {"error": True}
        server.refresh_weather()
        self.assertEqual(server.load()["forecast"], before)

    def test_forecast_of_the_old_program_is_replaced(self):
        server.store(forecast=json.dumps({"time": "x", "now": 5, "code": 3, "days": [["2099-01-01", 3, 8, 4, 5]]}),
                     fetched=str(time.time()))
        self.save(slides=[self.weather_slide()])
        self.draw(self.weather_slide())
        server.refresh_weather()
        self.assertEqual(self.web.call_count, 1)
        self.assertIsNotNone(server.stored_forecast(server.load()))

    def test_every_weather_style_with_full_missing_and_late_data(self):
        empty = self.draw(self.weather_slide()).tobytes()
        full = server.parse_forecast(FORECAST)
        nothing = full | {"now": None, "code": None, "feels": None, "wind": None, "is_day": None,
                          "days": [[day[0]] + [None] * 6 for day in full["days"]],
                          "hours": [[hour[0]] + [None] * 4 for hour in full["hours"]]}
        for view in server.WEATHER_VIEWS:
            pictures = set()
            for forecast, age in ((full, 0), (nothing, 0), (full, server.WEATHER_LATE + 60)):
                server.store(forecast=json.dumps(forecast), fetched=str(time.time() - age))
                for show in ([], list(server.WEATHER_FACTS)):
                    image = self.draw(self.weather_slide(view=view, show=show))
                    pictures.add(image.tobytes())
                    self.assertNotIn(0, [image.getpixel((799, y)) for y in range(460)], view)
            self.assertEqual(len(pictures - {empty}), 6, view)
        server.store(fetched=str(time.time() - server.WEATHER_EXPIRED - 1))
        self.assertEqual(self.draw(self.weather_slide()).tobytes()[:46000], empty[:46000])

    def test_weather_details(self):
        forecast = server.parse_forecast(FORECAST)
        self.assertEqual([day[0] for day in server.upcoming(forecast, DAYS[1])], DAYS[1:])
        self.assertEqual([server.degrees(value) for value in (None, -0.4, 5.6)], ["?", "0°", "6°"])
        self.assertEqual((server.percent(None), server.percent(0)), ("?", "0%"))
        self.assertEqual(server.condition(1234), "Unknown")
        kinds = {0: "sun", 2: "part", 3: "cloud", 45: "fog", 61: "rain", 81: "rain", 75: "snow", 86: "snow", 95: "storm",
                 None: "cloud"}
        self.assertEqual({code: server.icon_kind(code) for code in kinds}, kinds)
        self.assertEqual([server.icon_kind(code, 0) for code in (0, 2, 3)], ["moon", "part-night", "cloud"])
        masks = {server.icon_mask(kind, 72).tobytes() for kind in {*kinds.values(), "moon", "part-night"}}
        self.assertEqual(len(masks), 9)

    def test_city_change(self):
        self.assertEqual(self.post("/city", {"city": "Tübingen"}),
                         {"city": "Tübingen", "place": "Tübingen, Baden-Württemberg, Deutschland"})
        settings = server.load()
        self.assertEqual((settings["city"], settings["lat"]), ("Tübingen", "48.52"))
        self.assertTrue(settings["forecast"])
        self.refused(400, "/city", {"city": " "})
        self.refused(400, "/city", {"city": "x" * 81})
        for answer, reason in ((lambda url: {}, "not found"), (OSError("offline"), "did not answer")):
            self.web.side_effect = answer
            self.assertIn(reason, self.refused(400, "/city", {"city": "Nowhere"}))
        self.assertEqual(server.load(), settings)

    # ---- school tests

    def test_past_tests_are_hidden_and_an_empty_slide_is_skipped(self):
        self.save(slides=[self.text_slide(1), self.school_slide()])
        self.assertEqual(self.wake("timer"), 1)
        data = self.school_data(3)
        for test, day, subject in zip(data["tests"], (9, -1, 0), ("Later", "Old", "Today")):
            test.update(date=(date.today() + timedelta(day)).isoformat(), subject=subject)
        self.save(**data)
        tests = server.document()["tests"]
        self.assertEqual([test["subject"] for test in server.upcoming_tests(tests)], ["Today", "Later"])
        self.assertEqual(self.wake("timer"), 8)
        self.assertEqual([server.days_left(n, str) for n in (0, 1, 9)], ["today", "tomorrow", "in 9 days"])
        self.save(slides=[self.school_slide()], tests=[])  # nothing else to show
        self.assertEqual(self.wake("timer"), 8)

    def test_school_text_is_one_line(self):
        data = self.school_data(1, note="line one\r\nline two " + "x" * 50)
        self.save(kids=[{"id": 1, "name": ' Jürgen  <"&>'}], tests=data["tests"])
        doc = server.document()
        self.assertEqual((doc["kids"][0]["name"], doc["tests"][0]["note"]), ('Jürgen <"&>', "line one line two " + "x" * 50))

    def test_every_tests_layout_stays_on_the_slide(self):
        data = self.school_data(30, 3, subject="W" * 40, note="W" * 80)
        for style in ("list", "table"):
            for rows in server.ROW_HEIGHTS:
                for gap in server.KID_GAPS:
                    for side in (False, True):
                        for cols in (["date", "days", "subject", "note"], ["kid", "subject", "date"], ["note"]):
                            look = TESTS_LOOK | {"style": style, "rows": rows, "gap": gap, "side": side, "cols": cols}
                            placed, more, end, _ = server.place_tests(data["kids"], data["tests"], look)
                            shown = sorted(test["id"] for _, tests, *_ in placed for test in tests)
                            self.assertEqual(shown, list(range(1, 31 - more)), look)  # the soonest ones
                            self.assertLessEqual(end + (server.row_height(look) if more else 0), 460, look)
                            image = self.draw({"type": "tests", "look": look}, **data)
                            dots = Image.eval(image.convert("L").crop((0, 0, 800, 462)), lambda value: 255 - value).getbbox()
                            self.assertTrue(dots[2] <= 786 and dots[3] <= 461, (look, dots))

    def test_spacing_moves_the_second_kid(self):
        data = self.school_data(4, 2)

        def second(**look):
            return server.place_tests(data["kids"], data["tests"], TESTS_LOOK | look)[0][1][2:4]

        self.assertEqual([second(gap=gap)[1] - second(gap="None")[1] for gap in server.KID_GAPS], [0, 12, 24, 48])
        self.assertEqual([second(rows=rows)[1] - second(rows="Tight")[1] for rows in server.ROW_HEIGHTS], [0, 12, 32, 56])
        self.assertEqual(second(side=True), (408, 10))

    def test_long_texts_give_way_before_dates(self):
        columns = ["date", "subject", "days", "note"]
        self.assertEqual(server.column_widths([130, 300, 110, 500], columns, 768), [130, 264, 110, 264])
        self.assertEqual(sum(server.column_widths([300, 60, 300, 60], columns, 376)), 376)

    def move(self, portrait=False, **moves):
        moves = {key.strip("_"): place for key, place in moves.items()}
        return {"landscape": {}, "portrait": {}} | {"portrait" if portrait else "landscape": moves}

    def parts(self, data, portrait=False, **look):
        """Left, top, width and height of every part, and the moves that count."""
        answer = self.post("/preview", data | {"slide": self.school_slide(**look), "portrait": portrait})
        return {key: (x - width / 2, y - height / 2, width, height)
                for key, (x, y, width, height) in answer["boxes"].items()}, answer["moves"]

    def test_title_pushes_the_tests_down(self):
        data = self.school_data(4, 2)
        for portrait in (False, True):
            without, _ = self.parts(data, portrait)
            for title in ("Upcoming Klassenarbeiten", "W" * 60):
                boxes, _ = self.parts(data, portrait, title=title)
                left, top, width, height = boxes["title"]
                self.assertEqual((left, top, boxes["1"][1]), (16, 10, 10 + height + 8))
                self.assertTrue(16 + width <= (464 if portrait else 784), title)
                self.assertEqual(boxes["2"][1] - boxes["1"][1], without["2"][1] - without["1"][1])
        self.assertNotIn("title", without)

    def test_kids_move_alone_or_together(self):
        data = self.school_data(4, 2)
        for portrait in (False, True):
            look = {"title": "Tests"}
            before, _ = self.parts(data, portrait, **look)

            def shift(**moves):
                boxes, _ = self.parts(data, portrait, moves=self.move(portrait, **moves), **look)
                return {key: (box[0] - before[key][0], box[1] - before[key][1]) for key, box in boxes.items()}

            self.assertEqual(shift(all=[0, 30]), {"title": (0, 0), "1": (0, 30), "2": (0, 30)})
            self.assertEqual(shift(_1=[0, 30]), {"title": (0, 0), "1": (0, 30), "2": (0, 0)})
            self.assertEqual(shift(all=[5, 10], _2=[20, 30], title=[40, 2]), {"title": (40, 2), "1": (5, 10), "2": (25, 40)})
        self.assertEqual(self.parts(data, False, moves=self.move(True, all=[0, 30])), self.parts(data))  # own places

    def test_moved_parts_stay_on_the_slide(self):
        data = self.school_data(30, 3, subject="W" * 40, note="W" * 80)
        for portrait, width, height in ((False, 800, 480), (True, 480, 800)):
            for far in ([800, 800], [-800, -800], [800, -800]):
                for moves in ({"all": far}, {"_1": far}, {"_3": far}, {"title": far}, {"all": far, "_1": far, "_2": far}):
                    for look in ({}, {"style": "table", "rows": "Extra wide"}, {"side": True}, {"cols": ["kid", "date"]}):
                        look = {"title": "W" * 60, "moves": self.move(portrait, **moves)} | look
                        boxes, _ = self.parts(data, portrait, **look)
                        self.assertTrue(len(boxes) > 1, look)
                        for left, top, wide, high in boxes.values():
                            self.assertTrue(left >= 4 and top >= 4 and left + wide <= width - 16 and top + high <= height - 20,
                                            (look, boxes))

    def test_a_low_kid_loses_only_its_own_tests(self):
        data = self.school_data(8, 2)
        placed, more, *_ = server.place_tests(data["kids"], data["tests"], TESTS_LOOK | {"moves": self.move(_1=[0, 300])})
        self.assertEqual([(key, len(tests)) for key, tests, *_ in placed], [(1, 2), (2, 4)])
        self.assertEqual(more, 2)

    def test_slide_from_before_the_title_still_works(self):
        data = self.school_data(2)
        self.save(slides=[self.school_slide()], **data)
        new = server.render(self.school_slide(), **data).tobytes()[:46000]
        slide = self.school_slide()
        slide["look"] = {key: value for key, value in slide["look"].items() if key not in ("title", "moves")}
        with closing(server.connect()) as db, db:
            server.write_slides(db, [slide])
        self.assertEqual(server.render(slide, **data).tobytes()[:46000], new)
        self.assertEqual(self.save()["slides"], [self.school_slide()])

    # ---- portrait

    def test_portrait_turns_every_slide_and_back(self):
        photo = self.upload(picture_bytes((1200, 900), black_box=(0, 0, 600, 900)))["photo"]
        slides = [self.text_slide(1), self.photo_slide(2, photo), self.weather_slide(), self.school_slide(),
                  self.departures_slide()]
        data = self.school_data(3)
        self.assertIs(server.document()["portrait"], False)  # also after an update of the program
        self.save(slides=slides, **data)
        server.refresh_weather()
        server.refresh_board(STOP["id"])
        landscape = [server.render(slide, **data).tobytes()[:46000] for slide in slides]
        self.assertIs(self.save(portrait=True)["portrait"], True)
        for slide in slides[1:] + slides[:1]:
            headers, raw = self.fetch("/image.raw", {"X-Wake": "timer"})
            self.assertEqual((headers["Content-Length"], headers["Content-Type"]), ("48000", "application/octet-stream"))
            seen = Image.frombytes("1", (800, 480), raw).transpose(Image.Transpose.ROTATE_270)  # device turned clockwise
            _, saved = self.fetch(f"/preview.png?slide={slide['id']}")
            edited = base64.b64decode(self.post("/preview", data | {"slide": slide, "portrait": True})["png"])
            for png in (saved, edited):
                picture = Image.open(io.BytesIO(png))
                self.assertEqual(picture.size, (480, 800))
                self.assertEqual(picture.convert("1").tobytes()[: 780 * 60], seen.tobytes()[: 780 * 60], slide["type"])
        self.assertEqual(self.save(portrait=False)["slides"], slides)
        self.assertEqual([server.render(slide, **data).tobytes()[:46000] for slide in slides], landscape)

    def test_page_without_the_portrait_setting_cannot_save(self):
        self.save(portrait=True)
        old = server.document()
        del old["portrait"]
        self.assertIn("Reload", self.refused(400, "/save", old))
        self.assertIs(server.document()["portrait"], True)

    def test_portrait_keeps_the_place_and_the_words(self):
        def box(text, size, x, y):
            item = {"id": 1, "kind": "text", "text": text, "size": size, "x": x, "y": y}
            return server.item_box(item, server.PORTRAIT)
        self.assertEqual(box("Hi", "small", 400, 240)[:2], (240, 400))
        for x, y in ((0, 0), (800, 480)):
            left, top, width, height = box("Geburtstag", "huge", x, y)
            self.assertTrue(left - width / 2 >= 0 and left + width / 2 <= 480 and top - height / 2 >= 0
                            and top + height / 2 <= 800)
        self.assertEqual(server.fit("Geburtstag morgen", "huge", server.PORTRAIT)[1], ("Geburtstag", "morgen"))
        self.assertTrue(server.fit("W" * 1000, "huge", server.PORTRAIT)[3])

    def ink_box(self, image):
        """The box of the black dots above the footer."""
        return server.ImageOps.invert(image.crop((0, 0, 480, 780)).convert("L")).getbbox()

    def test_portrait_slides_stay_on_the_screen(self):
        data = self.school_data(30, 3, subject="W" * 40, note="W" * 80)
        for style in ("list", "table"):
            for rows in server.ROW_HEIGHTS:
                for side in (False, True):
                    for cols in (["date", "days", "subject", "note"], ["kid", "subject", "date"], ["note"], ["date"]):
                        slide = self.school_slide(style=style, rows=rows, side=side, cols=cols)
                        box = self.ink_box(server.render(slide, **data, portrait=True))
                        self.assertTrue(box[0] >= 14 and box[2] <= 466 and box[3] <= 780, (slide, box))
        full = [ride(number, f"U{80 + number % 19}", "Sehr lange Richtung " * 4, late=number) for number in range(1, 90)]
        for events, age in (([], 0), (full, 0), (full, 600), (full[:1], 100000)):
            self.board(*events, age=age)
            for view in server.DEPARTURE_VIEWS:
                slide = self.departures_slide(view=view, stop=STOP | {"name": "Sehr langer Name " * 5})
                box = self.ink_box(server.render(slide, [], [], True))
                self.assertTrue(box[0] >= 14 and box[2] <= 466 and box[3] < 780, (view, box))
        forecast = server.parse_forecast(FORECAST)
        server.store(forecast=json.dumps(forecast), fetched=str(time.time() - server.WEATHER_LATE - 60))
        for view in server.WEATHER_VIEWS:
            for show in ([], list(server.WEATHER_FACTS)):
                box = self.ink_box(server.render(self.weather_slide(view=view, show=show), [], [], True))
                self.assertTrue(box[0] >= 4 and box[2] <= 476 and box[3] < 780, (view, box))

    def test_new_photo_is_sharp_in_both_directions(self):
        for size, stored in (((4000, 3000), [1067, 800]), ((900, 500), [900, 500]), ((600, 1200), [800, 1600])):
            self.assertEqual(self.upload(picture_bytes(size))["size"], stored)

    # ---- U-Bahn departures

    def board(self, *events, age=0):
        """Store these departures as an answer that is "age" seconds old."""
        with closing(server.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO boards VALUES (?, ?, ?)",
                       (STOP["id"], time.time() - age, json.dumps(server.parse_departures({"stopEvents": list(events)}))))

    def words(self, slide, **data):
        """Every text that is drawn on the slide."""
        texts, draw_text = [], server.ImageDraw.ImageDraw.text

        def spy(draw, place, text, *args, **options):
            texts.append(text)
            return draw_text(draw, place, text, *args, **options)
        with unittest.mock.patch.object(server.ImageDraw.ImageDraw, "text", spy):
            self.draw(slide, **data)
        return texts

    def test_device_gets_new_departures_and_preview_is_the_same(self):
        self.save(slides=[self.text_slide(1), self.departures_slide()])
        raw = self.fetch("/image.raw", {"X-Wake": "timer"})[1]
        self.assertGreater(server.stored_board(STOP["id"])[0], 0)
        calls = self.web.call_count
        shown = self.post("/preview", server.document() | {"slide": self.departures_slide()})
        picture = Image.open(io.BytesIO(base64.b64decode(shown["png"]))).convert("1").tobytes()
        self.assertEqual(picture[: 460 * 100], raw[: 460 * 100])  # the footer has the minute
        self.assertEqual(shown["directions"], {STOP["id"]: [["U91", "Nordstadt", 1], ["U92", "Messe", 1]]})
        self.assertEqual(self.web.call_count, calls)  # one minute is new enough

    def test_vvs_failure_keeps_the_old_departures(self):
        self.board(ride(5), age=600)
        for problem in (OSError(), [{}], [None], [{"systemMessages": [{"type": "error"}]}], [{"stopEvents": [{}]}]):
            server.board_tried.clear()
            self.web.side_effect = problem
            server.refresh_board(STOP["id"])
            self.assertEqual(len(server.stored_board(STOP["id"])[1]), 0 if problem == [{}] else 1, problem)
            self.board(ride(5), age=600)
        texts = self.words(self.departures_slide())
        self.assertTrue(any(text.startswith("as of ") for text in texts))
        self.assertIn("Messe", texts)
        calls = self.web.call_count
        server.refresh_board(STOP["id"])
        self.assertEqual(self.web.call_count, calls)  # a pause after a failure

    def test_a_slow_answer_does_not_hold_the_device(self):
        done = threading.Event()
        self.addCleanup(done.set)
        self.web.side_effect = lambda url: done.wait(10) and {"stopEvents": []}
        with unittest.mock.patch.object(server, "VVS_WAIT", 0.1):
            start = time.time()
            server.get_ready(self.departures_slide())
        self.assertLess(time.time() - start, 2)
        self.web.side_effect = fake_fetch
        server.refresh_board("de:00000:2")  # another stop does not wait for the slow one
        self.assertGreater(server.stored_board("de:00000:2")[0], 0)
        done.set()
        with server.board_locks[STOP["id"]]:
            pass  # the late answer is stored before the database goes away

    def test_only_running_u_bahns_are_kept(self):
        rides = server.parse_departures({"stopEvents": [
            ride(9, late=2), ride(3, isCancelled=True), ride(4, realtimeStatus=["TRIP_CANCELLED"]),
            ride(1, "42"), ride(2, "S1"), ride(7, "U91", "Nordstadt")]})
        self.assertEqual([(line, to) for _, _, line, to, _ in rides], [("U91", "Nordstadt"), ("U92", "Messe")])
        self.assertEqual(rides[1][1] - rides[1][0], 120)

    def test_own_direction_text_and_hidden_directions(self):
        self.board(ride(-5), ride(5, late=3), ride(9, "U91", "Nordstadt"))
        own = [{"line": "U92", "to": "Messe", "text": "Messe (über Hbf)", "show": True, "side": 0},
               {"line": "U91", "to": "Nordstadt", "text": "", "show": False, "side": 2}]
        for view in ("rows", "list"):  # badges show no direction
            texts = self.words(self.departures_slide(view=view))
            self.assertTrue({"Messe", "Nordstadt", "U91", "+3"} <= set(texts), texts)
            texts = self.words(self.departures_slide(view=view, lines=own))
            self.assertIn("Messe (über Hbf)", texts)
            self.assertFalse({"Messe", "Nordstadt", "U91"} & set(texts), texts)
            self.assertEqual(sum(bool(re.fullmatch(r"\d\d:\d\d", text)) for text in texts), 1)  # the past one is gone
        self.save(slides=[self.departures_slide(lines=own)])
        self.assertEqual(server.document()["slides"][0]["look"]["lines"], own)

    def test_split_by_side_of_the_track(self):
        def on(track, *args):
            return ride(*args, location={"properties": {"platform": track}})
        self.web.side_effect = lambda url: {"stopEvents": [on("2", 5), on("1", 7, "U91", "Nordstadt")]}
        server.refresh_board(STOP["id"])
        self.web.side_effect = lambda url: {"stopEvents": [on("2", 5)]}
        server.refresh_board(STOP["id"], 0)  # an answer without track 1 does not change the sides
        self.assertEqual(server.directions(server.stored_board(STOP["id"])[1], server.first_track(STOP["id"])),
                         [("U92", "Messe", 2)])
        self.board(on("2", 5), on("1", 7, "U91", "Nordstadt"), on("1", 9, "U92", "Westbad"), on("2", 12, "U91", "Kurzweg"))
        _, departures = server.stored_board(STOP["id"])
        self.assertEqual(server.directions(departures, server.first_track(STOP["id"])), [("U91", "Kurzweg", 2), ("U91", "Nordstadt", 1),
                                                         ("U92", "Messe", 2), ("U92", "Westbad", 1)])

        def order(portrait=False, **look):
            slide = self.departures_slide(sides=["Rein", "Raus"], **look)
            texts = self.words(slide, portrait=portrait)
            return [text for text in texts if text in ("Rein", "Raus", "Messe", "Nordstadt", "Westbad", "Kurzweg", "No departures")]
        own = [{"line": "U91", "to": "Kurzweg", "text": "", "show": True, "side": 1}]
        for view in ("rows", "list"):  # badges show no direction
            for portrait in (False, True):
                for split in ("below", "beside"):
                    texts = order(portrait, view=view, split=split)
                    self.assertEqual((texts[0], set(texts[1:3]), texts[3], set(texts[4:])),
                                     ("Rein", {"Nordstadt", "Westbad"}, "Raus", {"Messe", "Kurzweg"}), texts)
                    texts = order(portrait, view=view, split=split, lines=own)
                    self.assertEqual(texts[-2:], ["Raus", "Messe"])
                self.assertFalse({"Rein", "Raus"} & set(order(portrait, view=view)))
        self.board(ride(5))  # VVS names no track
        self.assertEqual(order(split="below"), ["Rein", "Messe", "Raus", "No departures"])
        self.refused_save(slides=[self.departures_slide(split="x")])
        self.refused_save(slides=[self.departures_slide(sides=["a"])])
        self.refused_save(slides=[self.departures_slide(lines=[own[0] | {"side": 3}])])

    def test_departures_from_before_the_split_still_work(self):
        self.board(ride(5))
        with closing(server.connect()) as db, db:
            old = [departure[:4] for departure in server.stored_board(STOP["id"])[1]]
            db.execute("UPDATE boards SET data = ?", (json.dumps(old),))
            slide = self.departures_slide(lines=[{"line": "U92", "to": "Messe", "text": "Da", "show": True}])
            for name in ("split", "sides"):
                del slide["look"][name]
            server.write_slides(db, [slide])
        self.assertIn("Da", self.words(server.document()["slides"][0]))
        self.assertEqual(self.save()["slides"][0]["look"]["split"], "")

    def test_split_slides_stay_on_the_screen(self):
        with closing(server.connect()) as db, db:
            db.execute("INSERT INTO tracks VALUES (?, '0')", (STOP["id"],))
        full = [ride(number, f"U{80 + number % 19}", "Sehr lange Richtung " * 4, late=number,
                     location={"properties": {"platform": str(number % 2)}}) for number in range(1, 90)]
        for events, age in ((full, 0), (full, 600), (full[:1], 0), (full[1::2] + full[:1], 0), (full[::2], 600)):
            self.board(*events, age=age)
            for view in server.DEPARTURE_VIEWS:
                for split in ("below", "beside"):
                    slide = self.departures_slide(view=view, split=split, sides=["W" * 40, ""])
                    for portrait, (width, height) in ((False, (800, 480)), (True, (480, 800))):
                        image = server.render(slide, [], [], portrait).crop((0, 0, width, height - 18))
                        left, _, right, bottom = server.ImageOps.invert(image.convert("L")).getbbox()
                        self.assertTrue(left >= 14 and right <= width - 14 and bottom <= height - 20,
                                        (view, split, portrait, left, right, bottom))

    def test_every_departures_slide_stays_on_the_screen(self):
        full = [ride(number, f"U{90 + number % 9}", "Sehr lange Richtung " * 4, late=number) for number in range(1, 90)]
        for events, age in (([], 0), (full, 0), (full[:4], 600), (full[:1], 100000)):
            self.board(*events, age=age)
            for view in server.DEPARTURE_VIEWS:
                image = self.draw(self.departures_slide(view=view, stop=STOP | {"name": "Sehr langer Name " * 5}))
                left, top, right, bottom = server.ImageOps.invert(image.crop((0, 0, 800, 462)).convert("L")).getbbox()
                self.assertTrue(left >= 14 and right <= 786 and top >= 5 and bottom <= 460, (left, top, right, bottom))
        self.assertIn("Choose a stop", self.words(self.departures_slide(stop=None)))

    def test_stop_search(self):
        found = self.post("/stops", {"name": "Musterplatz"})["stops"]
        self.assertEqual([stop["id"] for stop in found], ["de:00000:1", "de:00000:2"])
        self.assertEqual(found[0]["short"], "Musterplatz")
        self.web.side_effect = [{"locations": []}, OSError(), [None]]
        self.assertIn("No stop", self.refused(400, "/stops", {"name": "x"}))
        self.assertIn("did not answer", self.refused(400, "/stops", {"name": "x"}))
        self.assertIn("did not answer", self.refused(400, "/stops", {"name": "x"}))

    def test_bad_departures_input_is_refused(self):
        entry = {"line": "U92", "to": "Messe", "text": "", "show": True}
        for look in ({"stop": {"id": "a&b=c", "name": "x"}}, {"stop": {"id": "a", "name": ""}}, {"view": "x"},
                     {"lines": [entry, entry]}, {"lines": [entry | {"text": "x" * 61}]}, {"lines": [entry] * 101}):
            self.refused_save(slides=[self.departures_slide(**look)])

    def test_badges_show_the_minutes_of_the_chosen_directions(self):
        self.board(ride(0), ride(4, "U91", "Nord"), ride(4, late=2), ride(10), ride(130))
        lines = [{"line": "U91", "to": "Nord", "text": "", "show": False, "side": 0}]
        for slide in (self.departures_slide(view="badges", lines=lines),
                      self.block_slide(self.block("trains", style="badges", stop=STOP, lines=lines, land=[16, 320, 768, 112]))):
            words = self.words(slide)
            self.assertEqual([word for word in words if word == "NOW" or word.startswith("IN ")][:3], ["NOW", "IN 6 MIN", "IN 10 MIN"])
            self.assertNotIn("U91", words)
            self.assertNotIn("IN 130 MIN", words)  # a clock time from 100 minutes on
            look = slide.get("look") or slide["items"][0]["look"]
            before = len(words)
            look["clock"] = True
            self.assertGreater(len(self.words(slide)), before)
            old = {key: value for key, value in look.items() if key != "clock"}  # saved by an older version
            if "view" in look:
                self.assertFalse(server.check_departures(old)["clock"])
            else:
                self.assertFalse(server.check_block(slide["items"][0] | {"look": old})["look"]["clock"])

    def test_spare_departures_and_forgotten_stops(self):
        self.save(slides=[self.text_slide(1), self.departures_slide()])
        server.refresh_boards()
        self.assertGreater(server.stored_board(STOP["id"])[0], 0)
        self.save(slides=[self.text_slide(1)])
        self.board(ride(5), age=4000)
        server.refresh_boards()
        self.assertEqual(server.stored_board(STOP["id"]), (0, []))

    # ---- small blocks

    def block(self, kind, number=1, land=(16, 16, 384, 224), port=(16, 16, 448, 224), **look):
        return {"id": number, "kind": kind, "land": list(land), "port": list(port),
                "look": {"frame": "none", "lang": "en"} | server.BLOCKS[kind][1] | look}

    def block_slide(self, *blocks, number=1, **changes):
        return self.text_slide(number, items=list(blocks)) | changes

    def calendar(self, *events, kind="calendar", name="Family", **source):
        """Store a calendar with these (days from today, days long or clock time, title)."""
        lines = []
        for away, length, title in events:
            day = (date.today() + timedelta(away)).strftime("%Y%m%d")
            when = f"DTSTART:{day}T{length}" if isinstance(length, str) else (
                f"DTSTART;VALUE=DATE:{day}\nDURATION:P{length}D")
            lines.append(f"BEGIN:VEVENT\n{when}\nSUMMARY:{title}\nEND:VEVENT")
        text = "\n".join(["BEGIN:VCALENDAR", *lines, "END:VCALENDAR"])
        if "url" not in source:
            return self.post("/calendar", {"kind": kind, "name": name, "text": text})["calendars"]
        with unittest.mock.patch.object(server, "fetch_text", return_value=text):
            return self.post("/calendar", {"kind": kind, "name": name} | source)["calendars"]

    def test_every_block_comes_back_and_is_the_same_on_the_device(self):
        self.calendar((0, 1, "Holiday"), (3, "180000", "Dinner"))
        self.calendar((1, 1, "Paper"), kind="waste")
        blocks = [self.block("weather"), self.block("trains", stop=STOP), self.block("tests"), self.block("date"),
                  self.block("countdown", event="Trip", day=DAYS[3]), self.block("waste"), self.block("calendar"),
                  self.block("shopping"), self.block("bitcoin"), self.block("word")]
        slides = [self.block_slide(*[block | {"id": 1}], number=number + 1, name=f"Slide {number}")
                  for number, block in enumerate(blocks)]
        data = self.school_data(3)
        self.assertEqual(self.save(slides=slides, **data)["slides"], slides)
        server.refresh_weather()
        for portrait, size, end in ((False, (800, 480), 46000), (True, (480, 800), 46800)):
            self.save(portrait=portrait)
            for slide in slides[1:] + slides[:1]:
                raw = self.fetch("/image.raw", {"X-Wake": "timer"})[1]
                seen = Image.frombytes("1", (800, 480), raw)
                if portrait:
                    seen = seen.transpose(Image.Transpose.ROTATE_270)
                shown = Image.open(io.BytesIO(base64.b64decode(
                    self.post("/preview", data | {"slide": slide, "portrait": portrait})["png"]))).convert("1")
                self.assertEqual(shown.size, size)
                self.assertEqual(shown.tobytes()[:end], seen.tobytes()[:end], slide["items"][0]["kind"])
                self.assertIsNotNone(server.ImageOps.invert(shown.crop((16, 16, 400, 240)).convert("L")).getbbox())

    def test_blocks_stay_inside_their_frame(self):
        long = "Sehr langer Text " * 3
        server.store(bitcoin=json.dumps({"EUR": 1234567, "USD": 1234567}), bitcoin_at="1")
        server.store(forecast=json.dumps(server.parse_forecast(FORECAST)), fetched=str(time.time()))
        self.board(*[ride(number, f"U{number}", long, late=number) for number in range(1, 30)])
        self.calendar(*[(number // 3, "235900", long) for number in range(40)])
        self.calendar(*[(number, 1, long) for number in range(40)], kind="waste")
        data = self.school_data(30, 3, subject="W" * 40)
        looks = [(kind, {"style": style}) for kind, (styles, _) in server.BLOCKS.items() for style in styles]
        for size in ((96, 32), (96, 448), (800, 32), (208, 112), (800, 448)):
            for kind, look in looks:
                for frame in server.BLOCK_FRAMES:
                    look |= {"frame": frame, "event": long[:40], "day": "2099-01-01"} | ({"stop": STOP} if kind == "trains" else {"lang": "de"} if kind == "date" else {})
                    left, top = (800 - size[0]) // 32 * 16, (448 - size[1]) // 32 * 16
                    block = self.block(kind, land=(left, top, *size), **look)
                    slide = server.check_slide(self.block_slide(block), (), server.LANDSCAPE)
                    image = server.render(slide, **data).crop((0, 0, 800, 460)).convert("L")
                    box = server.ImageOps.invert(image).getbbox()
                    self.assertTrue(box and box[0] >= left and box[1] >= top and box[2] <= left + size[0]
                                    and box[3] <= top + size[1], (kind, look, size, box))

    def test_blocks_without_data_say_so(self):
        for block, text in ((self.block("weather"), "No weather data"), (self.block("trains"), "Choose a stop"),
                            (self.block("trains", stop=STOP), "No answer from VVS"), (self.block("tests"), "No upcoming tests"),
                            (self.block("countdown"), "Choose a date"), (self.block("waste"), "Add the waste dates"),
                            (self.block("calendar"), "Add a calendar"),
                            (self.block("shopping"), "Nothing to buy"), (self.block("bitcoin"), "No Bitcoin price")):
            self.assertIn(text, self.words(self.block_slide(block)))
        self.calendar()
        self.assertIn("Nothing planned", self.words(self.block_slide(self.block("calendar"))))
        off = [server.list_calendars()[0]["id"]]
        self.assertIn("Choose a calendar", self.words(self.block_slide(self.block("calendar", off=off))))

    def test_bad_blocks_are_refused(self):
        good = self.block("date")
        self.save(slides=[self.block_slide(good | {"land": [704, 416, 96, 32], "port": [384, 736, 96, 32]})])  # on the limits
        before = server.document()
        for bad in ([-1, 0, 96, 32], [705, 0, 96, 32], [0, 417, 96, 32], [0, 0, 95, 32], [0, 0, 96, 31], [0, 0, 801, 32],
                    [0, 0, 96, 449], [16, 0, 785, 32], [0, 0, 96], None, "abcd", [0, 0, 96.0, 32]):
            self.refused_save(slides=[self.block_slide(good | {"land": bad})])
        for bad in ([385, 0, 96, 32], [0, 737, 96, 32], [0, 0, 481, 32], [0, 0, 96, 769], None):
            self.refused_save(slides=[self.block_slide(good | {"port": bad})])
        for bad in (self.block("date", style="x"), self.block("date", frame="x"), self.block("date", lang="fr"), self.block("tests", kid=-1),
                    self.block("tests", text="huge"), self.block("countdown", event="x" * 41), self.block("countdown", day="soon"),
                    self.block("calendar", off=["1"]), self.block("trains", stop={"id": "a&b", "name": "x"}),
                    self.block("trains", stop=""), good | {"kind": "html"}, good | {"kind": []}, good | {"look": None}):
            self.refused_save(slides=[self.block_slide(bad)])
        self.refused_save(slides=[self.block_slide(good, name="x" * 41)])
        self.assertEqual(server.document(), before)

    def test_date_in_english_and_german(self):
        german, english = {"lang": "de"}, {"lang": "en"}
        for day, look, texts in (
                ("2026-12-03", german, ("Donnerstag, 03 Dez. 2026", "KW 49")),
                ("2026-12-28", german | {"style": "sheet"}, ("Montag", "28", "Dez. 2026, KW 53")),
                ("2027-01-01", german, ("Freitag, 01 Jan. 2027", "KW 53")),  # the week belongs to the old year
                ("2027-03-06", german | {"style": "sheet", "week": False}, ("Samstag", "06", "Mär. 2027")),
                ("2026-05-04", german, ("Montag, 04 Mai 2026",)),  # Mai is not shortened, so it has no dot
                ("2026-07-31", german, ("Freitag, 31 Jul. 2026",)),
                ("2026-04-03", english, ("Friday, 03 Apr. 2026", "Week 14")),
                ("2026-05-04", english, ("Monday, 04 May 2026",)),
                ("2026-12-03", english, ("Thursday, 03 Dec. 2026", "Week 49")),
                ("2026-12-28", english | {"style": "sheet"}, ("Monday", "28", "Dec. 2026, week 53"))):
            with self.subTest(day=day, look=look), unittest.mock.patch.object(server, "date") as clock:
                clock.today.return_value = date.fromisoformat(day)
                block = self.block("date", land=(0, 0, 768, 200), **look)
                words = self.words(self.block_slide(block))
                for text in texts:
                    self.assertIn(text, words)
                if look.get("week") is False:
                    self.assertNotIn("KW", words)
        old = self.block("date")
        del old["look"]["lang"]  # a slide from before the choice stays in English
        self.assertIn("Week ", " ".join(self.words(self.block_slide(old))))
        self.save(slides=[self.block_slide(old)])
        self.assertEqual(server.document()["slides"][0]["items"][0]["look"]["lang"], "en")

    # ---- daily art and mountain lines

    def on_day(self, day):
        """Draw as if today is this day."""
        fake = unittest.mock.patch.object(server, "date", unittest.mock.Mock(wraps=date, today=lambda: day))
        fake.start()
        self.addCleanup(fake.stop)

    def test_gallery_is_complete(self):
        entries = json.loads((server.GALLERY / "gallery.json").read_text(encoding="utf-8"))
        lists = {"art-wide": entries["art"]["wide"], "art-tall": entries["art"]["tall"],
                 "mountain-wide": entries["mountain"], "mountain-tall": entries["mountain"]}
        self.assertEqual([len(own) for own in lists.values()], [60, 60, 40, 40])
        expected = {"gallery.json", "SOURCES.md"}
        for name, own in lists.items():
            self.assertEqual(len({entry["en"][0] for entry in own}), len(own), "a title is there twice")
            for number, entry in enumerate(own):
                self.assertTrue(all(len(entry[lang]) == 2 and all(entry[lang]) for lang in server.LANGUAGES), entry)
                file = f"{name}-{number:02}.{'webp' if name.startswith('art') else 'png'}"
                expected.add(file)
                with Image.open(server.GALLERY / file) as picture:
                    picture.load()
                    if name.startswith("mountain"):
                        self.assertEqual(picture.size, (401, 30) if name.endswith("wide") else (241, 46))
                        self.assertEqual(picture.convert("L").getextrema(), (0, 255), file)
                    else:  # it covers the screen, so it never gets blurred
                        width, height = server.LANDSCAPE if name.endswith("wide") else server.PORTRAIT
                        self.assertTrue(picture.width >= width and picture.height >= height, (file, picture.size))
        self.assertEqual({file.name for file in server.GALLERY.iterdir()}, expected)
        self.assertIn("COPY gallery ./gallery", (server.GALLERY.parent / "Dockerfile").read_text())

    def test_gallery_shows_the_next_picture_every_day(self):
        for slide, days, portrait in ((self.art_slide(), 60, False), (self.art_slide(), 60, True), (self.mountain_slide(), 40, False)):
            def picture(away):
                self.on_day(date(2026, 12, 31) + timedelta(away))
                return server.render(slide, [], [], portrait).crop((0, 0, 480, 440)).tobytes()
            first = picture(0)
            self.assertEqual(picture(0), first)
            self.assertNotEqual(picture(1), first)
            self.assertNotEqual(picture(days - 1), first)
            self.assertEqual(picture(days), first)

    def test_gallery_names_fit_in_both_languages(self):
        entries = json.loads((server.GALLERY / "gallery.json").read_text(encoding="utf-8"))
        for number in range(60):
            self.on_day(date.fromordinal(60 * 40 * 300 + number))  # number 0 of all lists, and then the next ones
            for portrait, shape in ((False, "wide"), (True, "tall")):
                for lang in server.LANGUAGES:
                    for slide, own in ((self.art_slide(lang=lang), entries["art"][shape]), (self.art_slide(lang=lang, size="fill"), entries["art"][shape]),
                                       (self.mountain_slide(lang=lang), entries["mountain"])):
                        words = self.words(slide, portrait=portrait)
                        self.assertEqual(words[:2], own[number % len(own)][lang])  # not cut
                        self.assertTrue(words[2].startswith("Stand " if lang == "de" else "Updated "))

    def test_gallery_without_names(self):
        for slide in (self.art_slide(name=False), self.art_slide(name=False, size="fill"), self.mountain_slide(name=False)):
            self.assertEqual(len(self.words(slide)), 1)  # only the "Updated" line

    def test_art_is_whole_or_fills_the_screen(self):
        self.on_day(date(2027, 1, 1))
        for portrait in (False, True):
            pictures = {size: server.render(self.art_slide(size=size), [], [], portrait).convert("L") for size in ("whole", "fill")}
            width, height = pictures["fill"].size
            edges = [(0, 0, width, 6), (0, 0, 10, height - 70), (width - 10, 0, width, height - 70)]
            self.assertEqual([pictures["whole"].crop(edge).getextrema() for edge in edges], [(255, 255)] * 3)
            self.assertEqual([pictures["fill"].crop(edge).getextrema() for edge in edges], [(0, 255)] * 3)

    def test_mountain_touches_the_top_line_and_ends_above_the_name(self):
        for number in range(40):
            self.on_day(date.fromordinal(60 * 40 * 300 + number))
            for portrait in (False, True):
                image = server.render(self.mountain_slide(name=False), [], [], portrait)
                black = image.convert("L").point(lambda value: 255 - value)
                left, top, right, bottom = black.crop((0, 0, image.width, image.height - 20)).getbbox()
                self.assertTrue(left == 0 and right == image.width and 31 <= top <= 36, (number, portrait, left, top, right))
                named = server.render(self.mountain_slide(), [], [], portrait).convert("L")
                gap = named.crop((0, image.height - 94, image.width, image.height - 82))
                self.assertEqual(gap.getextrema(), (255, 255), (number, portrait))

    def test_lost_or_broken_gallery_does_not_stop_the_device(self):
        with tempfile.TemporaryDirectory() as folder:
            gallery = Path(folder)
            names = (server.GALLERY / "gallery.json").read_bytes()
            self.save(slides=[self.art_slide(), self.mountain_slide()])
            for lost in ({}, {"gallery.json": b"{"}, {"gallery.json": b"{}"}, {"gallery.json": names},
                         {"gallery.json": names} | {f"{kind}-wide-{number:02}.png": bad for kind in ("art", "mountain") for number in range(60)
                                                    for bad in [b"no picture" if number % 2 else (server.GALLERY / "mountain-wide-00.png").read_bytes()[:500]]}):
                for name, content in lost.items():
                    (gallery / name).write_bytes(content)
                for day in (date(2027, 1, 1), date(2027, 1, 2)):
                    self.on_day(day)
                    with unittest.mock.patch.object(server, "GALLERY", gallery):
                        for slide in (self.art_slide(), self.mountain_slide()):
                            self.assertEqual(self.words(slide)[0], "Picture not found")
                            self.assertEqual(self.words({**slide, "look": slide["look"] | {"lang": "de"}})[0], "Bild nicht gefunden")
                        self.assertEqual(len(self.fetch("/image.raw", {"X-Wake": "button"})[1]), 48000)

    def test_gallery_settings_are_checked(self):
        slides = [self.text_slide(1), self.art_slide(size="fill", name=False, lang="de"), self.mountain_slide(name=False, lang="de")]
        self.save(slides=slides)
        self.assertEqual(server.document()["slides"], slides)
        for bad in (self.art_slide(size="huge"), self.art_slide(size=None), self.art_slide(lang="fr"), self.mountain_slide(lang=1)):
            self.refused_save(slides=[bad])
        self.assertIn("one slide only", self.refused_save(slides=[self.art_slide(1), self.art_slide(2)]))
        self.assertIn("one slide only", self.refused_save(slides=[self.mountain_slide(1), self.mountain_slide(2)]))
        self.assertEqual(server.document()["slides"], slides)

    # ---- German word of the day

    def test_words_are_complete(self):
        words = json.loads(server.WORDS.read_text(encoding="utf-8"))
        self.assertEqual(len({entry["word"] for entry in words}), len(words))
        self.assertIn(f"After {len(words)} days the words start again", self.fetch("/")[1].decode())
        for entry in words:
            self.assertEqual(list(entry), ["article", "word", "forms", "meaning", "example", "origin"])
            self.assertIn(entry["article"], ("", "der", "die", "das"))
            for key in ("word", "forms", "meaning", "example", "origin"):
                self.assertTrue(entry[key] and entry[key] == entry[key].strip(), entry)
            self.assertRegex(entry["example"], r"[.!?]$")
            self.assertRegex(entry["origin"], r"[.!?]$")
        self.assertRegex((server.WORDS.parent / "Dockerfile").read_text(), r"(?m)^COPY .*\bwords\.json\b")

    def test_every_word_fits_on_the_slide_and_in_the_block(self):
        words = json.loads(server.WORDS.read_text(encoding="utf-8"))
        first = len(words) * 6000
        for number, entry in enumerate(words):
            self.on_day(date.fromordinal(first + number))
            article = [entry["article"] + " "] * bool(entry["article"])
            for portrait in (False, True):
                drawn = self.words(self.word_slide(), portrait=portrait)
                self.assertEqual(" ".join(drawn[2:-1]), " ".join([*article, entry["word"], entry["forms"], entry["meaning"],
                                                                 entry["example"], entry["origin"]]))
                image = server.render(self.word_slide(), [], [], portrait).convert("L")
                side = 26 if portrait else 38
                empty = [(0, 58, side, image.height - 20), (image.width - side, 58, image.width, image.height - 20),
                         (0, 57, image.width, 60), (0, image.height - 24, image.width, image.height - 20)]
                self.assertEqual([image.crop(box).getextrema() for box in empty], [(255, 255)] * 4, (entry["word"], portrait))
            drawn = self.words(self.block_slide(self.block("word", land=(16, 16, 368, 192))))
            self.assertEqual(" ".join(drawn[:-1]), " ".join(["Wort des Tages", *article, entry["word"], entry["meaning"], entry["example"]]))

    def test_word_changes_every_day_and_starts_again(self):
        days = len(json.loads(server.WORDS.read_text(encoding="utf-8")))
        for slide in (self.word_slide(), self.block_slide(self.block("word"))):
            def drawn(away):
                self.on_day(date(2026, 12, 31) + timedelta(away))
                return [text for text in self.words(slide) if "202" not in text]
            first = drawn(0)
            self.assertEqual(drawn(0), first)
            self.assertNotEqual(drawn(1), first)
            self.assertNotEqual(drawn(days - 1), first)
            self.assertEqual(drawn(days), first)

    def test_word_without_example_and_in_a_small_block(self):
        self.on_day(date(2027, 5, 3))
        entry = server.todays_word()
        drawn = " ".join(self.words(self.word_slide(example=False)))
        self.assertIn(entry["meaning"], drawn)
        self.assertNotIn(entry["example"], drawn)
        self.assertNotIn(entry["origin"], drawn)
        self.assertIn("Montag, 03 Mai 2027", drawn)
        self.assertTrue(drawn.split(" Stand ")[1])  # the line below is German too
        small = self.words(self.block_slide(self.block("word", land=(16, 16, 288, 48))))
        self.assertEqual(small[-2], entry["word"])  # only the word has room

    def test_lost_or_broken_word_list_does_not_stop_the_device(self):
        with tempfile.TemporaryDirectory() as folder:
            words = Path(folder) / "words.json"
            slides = [self.word_slide(), self.block_slide(self.block("word"))]
            self.save(slides=slides)
            for content in (None, b"{", b"[]", b"{}", b"[1]", b"[{}]", b"\xff"):
                if content is not None:
                    words.write_bytes(content)
                with unittest.mock.patch.object(server, "WORDS", words):
                    for slide in slides:
                        self.assertIn("Kein Wort gefunden", self.words(slide))
                        self.assertEqual(len(self.fetch("/image.raw", {"X-Wake": "button"})[1]), 48000)

    def test_word_settings_are_checked(self):
        slides = [self.text_slide(1), self.word_slide(example=False), self.block_slide(self.block("word", example=False), number=3)]
        self.save(slides=slides)
        self.assertEqual(server.document()["slides"], slides)
        self.refused_save(slides=[self.word_slide(lang="fr")])
        self.assertIn("one slide only", self.refused_save(slides=[self.word_slide(1), self.word_slide(2)]))
        self.assertEqual(server.document()["slides"], slides)

    def test_every_text_is_in_german(self):
        """No English text is left on any slide or block, without data, with data and with old data."""
        class Strict(dict):
            def get(self, text, other=None):
                return self[text]  # a missing translation is an error here
        german = Strict(server.GERMAN)
        self.assertLessEqual({*server.WEATHER_CODES.values(), *server.COLUMNS.values()}, german.keys())
        english = {text for text, own in german.items() if text != own}
        parts = re.compile(r"Updated|as of|more|until|day|Tests|\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun|Rain|Week|NOW)\b")

        def slides(kinds=server.BLOCKS):
            for kind in kinds:
                for style in server.BLOCKS[kind][0]:
                    for look in {"countdown": [{}, *({"event": "Reise", "day": DAYS[n]} for n in (0, 1, 3)), {"day": "2020-01-01"}],
                                 "trains": [{}, {"stop": STOP}], "tests": [{}, {"kid": 1}],
                                 "calendar": [{}, {"off": list(range(1, 9))}]}.get(kind, [{}]):
                        yield self.block_slide(self.block(kind, land=(0, 0, 400, 150), style=style, **{"lang": "de"} | look))
            for view in server.WEATHER_VIEWS:
                yield self.weather_slide(view=view, lang="de")
            for style in ("list", "table"):
                yield self.school_slide(style=style, cols=list(server.COLUMNS), lang="de")
                yield self.school_slide(style=style, lang="de")
            for view in server.DEPARTURE_VIEWS:
                yield self.departures_slide(view=view, lang="de", split="below", sides=["Rein", "Raus"])
            yield self.departures_slide(stop=None, lang="de")
            yield self.word_slide()

        def check(*wanted, **data):
            drawn = set()
            with unittest.mock.patch.object(server, "GERMAN", german):
                for slide in slides():
                    words = self.words(slide, **data)
                    self.assertTrue(words[-1].startswith("Stand "), (slide, words))
                    self.assertFalse([word for word in words if word in english or parts.search(word)], slide)
                    drawn |= set(words)
            for text in wanted:
                self.assertTrue(any(text in word for word in drawn), (text, drawn))

        check("Haltestelle wählen", "Keine Antwort vom VVS", "Keine Wetterdaten", "Keine Klassenarbeiten", "Datum wählen",
              "Mülltermine hinzufügen", "Kalender hinzufügen", "Nichts zu kaufen", "Heute: Reise", "Tag bis", "Termin ist vorbei",
              "Kein Bitcoin-Kurs")
        server.add_things([f"Ding {number}" for number in range(9)])
        self.calendar((0, 1, "Fest"), (1, 1, "Zoo"), *((n, 1, "Kino") for n in range(2, 9)))
        self.calendar((1, 1, "Papier"), (2, 1, "Rest"), kind="waste")
        self.board(*(ride(number // 2, f"U{80 + number}", "Messe") for number in range(1, 40)))
        forecast = server.parse_forecast(FORECAST)
        server.store(forecast=json.dumps(forecast), fetched=str(time.time()))
        data = self.school_data(40, 2)
        check("JETZT", "Regen", "Gefühlt", "heute", "morgen", "in 3 Tagen", "Fach", "weitere Richtungen", "weitere", "Morgen",
              "Klassenarbeiten: Kid 1", "Müllabfuhr", "Familienkalender", "Kalender wählen", "Einkaufen", "KW ", **data)
        self.board(age=600)
        server.store(fetched=str(time.time() - server.WEATHER_LATE - 60))
        with closing(server.connect()) as db, db:
            db.execute("UPDATE calendars SET url = 'x', fetched = ?", (time.time() - server.CALENDAR_LATE - 60,))
        server.store(bitcoin=json.dumps({"EUR": 81235, "USD": 95432}), bitcoin_at="1")
        check("Keine Abfahrten gefunden", "(Stand ", "Bitcoin (Stand ", "81.235 €", **data)

    def test_language_is_kept_and_starts_in_english(self):
        slides = [self.weather_slide(1), self.school_slide(2), self.departures_slide(3), self.block_slide(self.block("tests"), number=4)]
        for lang in ("de", "en"):
            for slide in slides:
                (slide.get("look") or slide["items"][0]["look"])["lang"] = lang
            self.assertEqual(self.save(slides=slides)["slides"], slides)
        for slide in slides:
            look = slide.get("look") or slide["items"][0]["look"]
            for bad in ("fr", None, 1):
                look["lang"] = bad
                self.refused_save(slides=[slide])
            del look["lang"]  # from before the choice
            self.assertTrue(self.words(slide)[-1].startswith("Updated"))
        self.assertEqual({(slide.get("look") or slide["items"][0]["look"])["lang"] for slide in self.save(slides=slides)["slides"]}, {"en"})

    def test_footer_is_german_only_with_german_blocks(self):
        german, english = self.block("date", lang="de"), self.block("tests") | {"id": 2}
        for blocks, word in (([german], "Stand"), ([german, english], "Updated"), ([], "Updated")):
            self.assertTrue(self.words(self.block_slide(*blocks))[-1].startswith(word), blocks)

    def test_waste_and_calendar_texts(self):
        self.calendar((-1, 1, "Over"), (1, 1, "Paper"), (1, 1, "Bio"), (9, 1, "Rest"), kind="waste")
        self.assertIn("Bio, Paper", self.words(self.block_slide(self.block("waste"))))
        words = self.words(self.block_slide(self.block("waste", off=["Bio", "Paper"])))
        self.assertIn("Rest", words)
        self.assertNotIn("Paper", words)
        self.calendar((-1, 3, "Trip"), (-1, "235900", "Over"), (0, "235959", "Late"), (14, 1, "Last"), (15, 1, "Too far"))
        words = self.words(self.block_slide(self.block("calendar", land=(0, 0, 800, 448))))
        self.assertEqual(words[1:-1], ["Today", "Trip", "Today", "23:59", "Late", server.near_day(date.today() + timedelta(14), str), "Last"])
        words = self.words(self.block_slide(self.block("calendar", style="today")))
        self.assertEqual(words[:-1], ["Today", "Trip", "23:59", "Late"])

    def test_rows_that_do_not_fit_are_counted(self):
        self.calendar(*[(number, 1, f"Event {number}") for number in range(5)])
        def words(height):  # a heading of 41 dots, then rows of 39 dots
            return self.words(self.block_slide(self.block("calendar", land=(0, 0, 400, height))))
        self.assertNotIn("+1 more", words(41 + 5 * 39))
        self.assertIn("+2 more", words(41 + 5 * 39 - 1))

    def test_countdown_texts(self):
        for away, style, text in ((2, "line", "2 days until Trip"), (1, "line", "1 day until Trip"), (0, "big", "Today: Trip"),
                                  (-1, "big", "Trip is over"), (12, "big", "12")):
            block = self.block("countdown", style=style, event="Trip", day=(date.today() + timedelta(away)).isoformat())
            self.assertIn(text, self.words(self.block_slide(block)))

    def test_tests_block_for_one_kid(self):
        data = self.school_data(4, 2)
        slide = self.block_slide(self.block("tests", kid=2))
        self.assertNotEqual(server.render(slide, **data).tobytes(), self.draw(slide).tobytes())
        for kid in (0, 1, 2, 99):  # 99: a kid that was deleted on another device
            server.render(self.block_slide(self.block("tests", kid=kid)), **data)

    def test_calendar_link_stays_secret(self):
        link = "webcal://calendar.example/private-abc/basic.ics"
        with unittest.mock.patch("builtins.print") as log:
            self.calendar((1, 1, "Dentist"), url=link)
            with unittest.mock.patch.object(server, "fetch_text", side_effect=OSError(link)):
                message = self.refused(400, "/calendar", {"kind": "calendar", "name": "x", "url": link})
                with closing(server.connect()) as db, db:
                    db.execute("UPDATE calendars SET fetched = 0")
                server.refresh_calendars()
        state = self.fetch("/state")[1].decode()
        for text in (message, state, str(log.mock_calls)):
            self.assertNotIn("private-abc", text)
        [entry] = json.loads(state)["calendars"]
        self.assertEqual((entry["name"], entry["link"], entry["failed"]), ("Family", True, True))
        words = self.words(self.block_slide(self.block("calendar")))
        self.assertIn("Dentist", words)  # the old events stay, with the day they are from
        self.assertIn("as of", words[0])

    def test_calendars_are_read_again_when_they_are_old(self):
        self.calendar((1, 1, "Old"), url="https://calendar.example/a.ics")
        self.calendar((1, 1, "Paper"), kind="waste", url="https://waste.example/a.ics")
        self.calendar((1, 1, "From a file"), name="File")
        with closing(server.connect()) as db, db:
            db.execute("UPDATE calendars SET fetched = fetched - 1801")
        day = (date.today() + timedelta(1)).strftime("%Y%m%d")
        text = f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:{day}\nSUMMARY:New\nEND:VEVENT\nEND:VCALENDAR"
        with unittest.mock.patch.object(server, "fetch_text", return_value=text) as web:
            server.refresh_calendars()
            server.refresh_calendars()
            web.assert_called_once_with("https://calendar.example/a.ics")
        titles = [event[3] for kind in ("calendar", "waste") for entry in server.stored_calendars(kind) for event in entry["events"]]
        self.assertEqual(titles, ["New", "From a file", "Paper"])

    def test_calendars_are_limited_and_removed(self):
        for link in ("http://calendar.example/a", "file:///etc/passwd", "https://", "https://a b", "https://ä.example", ""):
            self.assertIn("https://", self.refused(400, "/calendar", {"kind": "calendar", "name": "x", "url": link}))
        self.assertIn("iCal", self.refused(400, "/calendar", {"kind": "calendar", "name": "x", "text": "<html>"}))
        self.refused(400, "/calendar", {"kind": "calendar", "name": " ", "text": "BEGIN:VCALENDAR"})
        self.refused(400, "/calendar", {"kind": "other", "name": "x", "text": "BEGIN:VCALENDAR"})
        first = self.calendar((1, 1, "Paper"), kind="waste")[0]
        second = self.calendar((1, 1, "Rest"), kind="waste")
        self.assertEqual([(entry["bins"], entry["id"] != first["id"]) for entry in second], [(["Rest"], True)])
        for number in range(server.MAX_CALENDARS - 1):
            stored = self.calendar(name=f"Calendar {number}")
        self.assertIn("up to", self.refused(400, "/calendar", {"kind": "calendar", "name": "x", "text": "BEGIN:VCALENDAR"}))
        left = self.post("/forget", {"id": stored[0]["id"]})["calendars"]
        self.assertEqual(left, stored[1:])
        self.refused(400, "/forget", {"id": "1"})

    def test_blocks_get_their_data(self):
        self.save(slides=[self.text_slide(1), self.block_slide(self.block("weather"), number=2, hidden=True)])
        server.refresh_weather()
        self.assertEqual(server.load()["forecast"], "")
        other = {"id": "de:00000:2", "name": "Musterweg"}
        self.save(slides=[self.block_slide(self.block("weather"), self.block("trains", 2, stop=STOP), self.block("trains", 3, stop=other))])
        server.refresh_weather()
        self.assertTrue(server.load()["forecast"])
        self.fetch("/image.raw", {"X-Wake": "timer"})
        for stop in (STOP["id"], other["id"]):
            self.assertGreater(server.stored_board(stop)[0], 0)
        shown = self.post("/preview", server.document() | {"slide": server.document()["slides"][0]})
        self.assertEqual(set(shown["directions"]), {STOP["id"], other["id"]})
        server.refresh_boards()
        self.assertGreater(server.stored_board(other["id"])[0], 0)

    def test_slow_stops_share_one_time_limit(self):
        blocks = [self.block("trains", number, stop={"id": f"stop:{number}", "name": "x"}) for number in range(1, 5)]
        with unittest.mock.patch.object(server, "VVS_WAIT", 0.2), \
                unittest.mock.patch.object(server, "refresh_board", side_effect=lambda stop: time.sleep(0.6)):
            start = time.monotonic()
            server.get_ready(self.block_slide(*blocks))
        self.assertLess(time.monotonic() - start, 0.5)

    def test_bitcoin_currencies(self):
        server.refresh_bitcoin()
        for look, texts in (({}, ["€81,235", "$95,432"]), ({"style": "eur"}, ["€81,235"]), ({"style": "usd"}, ["$95,432"]),
                            ({"lang": "de"}, ["81.235 €", "95.432 $"])):
            self.assertEqual(self.words(self.block_slide(self.block("bitcoin", **look)))[:-1], ["B", "Bitcoin", *texts])

    def test_bitcoin_is_asked_for_only_when_needed_and_a_failure_keeps_the_old_price(self):
        self.fetch("/image.raw", {"X-Wake": "timer"})
        self.web.assert_not_called()  # no such block, no request
        slide = self.block_slide(self.block("bitcoin"))
        self.save(slides=[slide])
        for _ in range(2):
            self.fetch("/image.raw", {"X-Wake": "timer"})
            self.web.assert_called_once()
        server.store(bitcoin_at=str(time.time() - 3600))
        for bad in (OSError("x"), {}, {"data": {"rates": {"EUR": "1"}}}, {"data": {"rates": {"EUR": "0", "USD": "0"}}},
                    {"data": {"rates": {"EUR": "inf", "USD": "nan"}}}):
            server.board_tried.clear()
            with unittest.mock.patch.object(server, "fetch_json", side_effect=[bad]) as web:
                self.fetch("/image.raw", {"X-Wake": "timer"})
                self.fetch("/image.raw", {"X-Wake": "timer"})  # pauses after a failure
                web.assert_called_once()
            words = self.words(slide)
            self.assertIn("€81,235", words)
            self.assertIn("Bitcoin (as of ", " ".join(words))

    # ---- shopping list

    def say(self, text):
        headers, body = self.fetch("/shopping/say", {}, json.dumps({"text": text}).encode())
        self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8")
        return body.decode()

    def to_buy(self):
        return [thing["name"] for thing in json.loads(self.fetch("/shopping/items")[1])["items"]]

    def test_spoken_items_are_split(self):
        for text, names in (("milk", ["Milk"]), ("Milk, eggs, and bread.", ["Milk", "Eggs", "Bread"]),
                            ("Milch und Äpfel", ["Milch", "Äpfel"]), ("1,5 Liter Saft, Brot", ["1,5 Liter Saft", "Brot"]),
                            ("Sand\nbrandy AND candy", ["Sand", "Brandy", "Candy"]), ("milk and Milk", ["Milk"])):
            with self.subTest(text), closing(server.connect()) as db, db:
                db.execute("DELETE FROM shopping")
                db.commit()
                self.assertEqual(self.say(text), f"Added {', '.join(names)}. {len(names)} to buy.")
                self.assertEqual(self.to_buy(), names)

    def test_spoken_items_that_are_not_added(self):
        self.say("milk")
        self.assertEqual(self.say("MILK"), "Already on the list. 1 to buy.")
        for text in ("", " . ", ", and "):
            self.assertEqual(self.say(text), "Nothing was added. I did not hear an item.")
        self.assertEqual(self.say("eggs, " + "x" * 61), "Nothing was added. The item is too long.")
        self.assertEqual(self.to_buy(), ["Milk"])
        server.add_things([f"thing {number}" for number in range(99)])
        self.assertIn("The list is full", self.say("one more"))
        self.assertEqual(len(self.to_buy()), 100)
        number = server.shopping_list()["items"][0]["id"]
        self.post("/shopping/tick", {"id": number, "bought": True})
        self.say("tea")
        self.assertIn("The list is full", self.refused(400, "/shopping/tick", {"id": number, "bought": False}))
        self.assertEqual((len(self.to_buy()), len(server.shopping_list()["bought"])), (100, 1))
        self.refused(400, "/shopping/say", {"words": "milk"})

    def test_tick_off_and_put_back(self):
        items = self.post("/shopping/add", {"name": " salt and  vinegar chips "})["items"]
        self.assertEqual([thing["name"] for thing in items], ["Salt and vinegar chips"])
        number = items[0]["id"]
        after = self.post("/shopping/tick", {"id": number, "bought": True})
        self.assertEqual(after, {"items": [], "bought": items})
        self.assertEqual(self.post("/shopping/tick", {"id": number, "bought": False}), {"items": items, "bought": []})
        self.post("/shopping/tick", {"id": number, "bought": True})
        again = self.post("/shopping/add", {"name": "salt and vinegar chips"})
        self.assertEqual((len(again["items"]), again["bought"]), (1, []))  # not on both lists
        self.post("/shopping/tick", {"id": again["items"][0]["id"], "bought": True})
        with closing(server.connect()) as db, db:
            db.execute("UPDATE shopping SET bought = bought - ?", (server.BOUGHT_AGE + 1,))
        self.assertEqual(server.shopping_list(), {"items": [], "bought": []})
        self.refused(400, "/shopping/add", {"name": " "})

    def test_shopping_block_shows_what_is_left(self):
        self.say("milk, eggs, bread")
        first = server.shopping_list()["items"][0]["id"]
        self.post("/shopping/tick", {"id": first, "bought": True})
        words = self.words(self.block_slide(self.block("shopping")))
        self.assertIn("Eggs", words)
        self.assertIn("Bread", words)
        self.assertNotIn("Milk", words)
        self.assertEqual(json.loads(self.fetch("/state")[1])["shopping"], ["Eggs", "Bread"])

    def test_page_knows_the_same_blocks(self):
        page = self.fetch("/")[1].decode()
        blocks = re.search(r"const BLOCKS = \{(.*?)\n\};", page, re.S)[1]
        self.assertEqual(re.findall(r"^  (\w+): \{ name", blocks, re.M), list(server.BLOCKS))
        for kind, styles in re.findall(r"^  (\w+): .*?styles: \{(.*?)\}", blocks, re.M):
            self.assertEqual(tuple(re.findall(r"(\w+): \"", styles)), server.BLOCKS[kind][0])
        self.assertIn("ROOM = { land: [800, 448], port: [480, 768] }", page)
        self.assertEqual(server.BLOCK_ROOM, {"land": (800, 448), "port": (480, 768)})

    def test_unknown_path_is_404(self):
        for path in ("/nope", "/preview.png?slide=99", "/preview.png?slide=x"):
            with self.assertRaises(HTTPError) as caught:
                self.fetch(path)
            self.assertEqual(caught.exception.code, 404)
            caught.exception.close()
        self.refused(404, "/kid", b"")


if __name__ == "__main__":
    unittest.main()
