import io
import json
import tempfile
import threading
import time
import unittest
import unittest.mock
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from PIL import Image

import server

GOOD = {"message": "Hallo", "size": "medium", "minutes": "30",
        "text_on": "1", "text_pos": "1", "picture_on": "1", "picture_pos": "2", "weather_pos": "3",
        "tests_pos": "4"}

# shape and values of a real Open-Meteo answer
FORECAST = {
    "current": {"time": "2026-12-27T21:00", "temperature_2m": 5.2, "weather_code": 3},
    "daily": {"time": ["2026-12-27", "2026-12-28", "2026-12-29", "2026-12-30"], "weather_code": [61, 61, 61, 3],
              "temperature_2m_max": [7.6, 10.1, 8.7, 8.1], "temperature_2m_min": [4.6, 5.3, 4.7, 4.7],
              "precipitation_probability_max": [55, 85, 18, None]},
}
CITY = {"results": [{"name": "Tübingen", "admin1": "Baden-Württemberg", "country": "Deutschland",
                     "latitude": 48.52, "longitude": 9.06}]}


def fake_fetch(url):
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
        server.store(weather_on="0", tests_on="0")

    def fetch(self, path, headers={}, body=None):
        with urlopen(Request(self.base + path, data=body, headers=headers)) as r:
            return r.headers, r.read()

    def save(self, headers={}, **changes):
        return self.fetch("/", headers, urlencode({**GOOD, **changes}).encode())

    def refused(self, code, headers={}, **changes):
        with self.assertRaises(HTTPError) as caught:
            self.save(headers, **changes)
        self.assertEqual(caught.exception.code, code)
        caught.exception.close()

    def test_image_and_preview_are_the_same_picture(self):
        headers, raw = self.fetch("/image.raw")
        self.assertEqual(headers["Content-Length"], "48000")
        _, png = self.fetch("/preview.png")
        preview = Image.open(io.BytesIO(png))
        self.assertEqual(preview.size, (800, 480))
        # the minute in the footer may change between the two requests, so compare above it
        self.assertEqual(preview.convert("1").tobytes()[: 440 * 100], raw[: 440 * 100])

    def test_saved_text_is_kept_and_shown_safely(self):
        _, page = self.save(message='Äpfel <b>"&\r\nzwei', minutes="45", size="large")
        self.assertIn("Äpfel &lt;b&gt;&quot;&amp;\nzwei", page.decode())
        self.assertEqual(server.load()["message"], 'Äpfel <b>"&\nzwei')
        self.assertEqual(self.fetch("/image.raw")[0]["X-Sleep-Seconds"], "2700")
        self.save(message="")
        self.assertEqual(server.load()["message"], "")

    def test_bad_input_changes_nothing(self):
        self.save()
        before = server.load()
        for bad in ({"minutes": "0"}, {"minutes": "1441"}, {"minutes": "x"}, {"size": "huge"},
                    {"message": "a" * 1001}, {"message": "a\n" * 200}):
            self.refused(400, **{"message": "new", **bad})
        self.refused(413, message="a" * 20000)
        self.assertEqual(server.load(), before)

    def test_other_websites_cannot_save(self):
        self.refused(403, headers={"Origin": "http://evil.example"})
        self.save(headers={"Origin": self.base})

    def test_long_word_stays_inside_the_text_area(self):
        for size in server.SIZES:
            server.store(message="W" * 300, size=size)
            image = server.render()
            for x in (0, 799):
                column = [image.getpixel((x, y)) for y in range(440)]
                self.assertNotIn(0, column, f"{size} touches x={x}")  # white reads as 1 or 255
            self.assertEqual(image.crop((0, 0, 800, 440)).getextrema()[0], 0, "text is drawn")

    def test_device_report_is_kept(self):
        self.fetch("/image.raw", {"X-Battery": "4.02", "X-Wake": "button"})
        self.fetch("/preview.png")
        self.fetch("/image.raw")
        for bad in ("abc", "nan", "99"):
            self.fetch("/image.raw", {"X-Battery": bad})
        self.assertEqual(server.load()["battery"], "4.02")

    def test_low_battery_is_shown(self):
        normal = self.fetch("/image.raw", {"X-Battery": "4.0"})[1]
        low = self.fetch("/image.raw", {"X-Battery": "3.3"})[1]
        self.assertNotEqual(normal, low)

    def upload(self, data=None, headers={}):
        return self.fetch("/upload", headers, data or picture_bytes())

    def upload_refused(self, code, data=None, headers={}):
        with self.assertRaises(HTTPError) as caught:
            self.upload(data, headers)
        self.assertEqual(caught.exception.code, code)
        caught.exception.close()

    def wake(self, reason):
        self.fetch("/image.raw", {"X-Wake": reason} if reason else {})
        settings = server.load()
        return settings["current"], settings["picture"]

    def pixel(self, query, xy):
        _, png = self.fetch("/preview.png?" + query)
        return Image.open(io.BytesIO(png)).convert("L").getpixel(xy)

    def test_only_timer_and_button_move_to_the_next_screen(self):
        self.upload()
        self.upload()
        first, second = [str(number) for number, _ in server.pictures()]
        self.assertEqual(self.wake("power")[0], "text")
        self.assertEqual(self.wake(None)[0], "text")
        self.fetch("/preview.png")
        self.assertEqual(self.wake("timer"), ("picture", first))
        self.assertEqual(self.wake("power"), ("picture", first))
        self.assertEqual(self.wake("button")[0], "text")
        self.assertEqual(self.wake("timer"), ("picture", second))

    def test_order_off_switch_and_empty_pictures(self):
        self.assertEqual(self.wake("timer")[0], "text")  # no picture yet
        self.upload()
        self.save(text_pos="2", picture_pos="1")
        self.assertEqual(server.active(server.load(), server.pictures()), ["picture", "text"])
        self.save(text_on="")
        self.assertEqual(self.wake("timer")[0], "picture")
        self.assertEqual(self.wake("timer")[0], "picture")
        self.refused(400, text_on="", picture_on="")

    def test_phone_rotation_and_transparency(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # rotate 90 degrees clockwise to show
        self.upload(picture_bytes((960, 480), kind="JPEG", black_box=(0, 0, 480, 480), exif=exif))
        with Image.open(server.picture_path(server.pictures()[0][0])) as stored:
            self.assertEqual(stored.size, (800, 1600))
            self.assertLess(stored.getpixel((400, 100)), 20)
            self.assertGreater(stored.getpixel((400, 1500)), 235)
        self.upload(picture_bytes(color=(0, 0, 0, 0), mode="RGBA"))
        with Image.open(server.picture_path(server.pictures()[1][0])) as stored:
            self.assertEqual(stored.getpixel((400, 240)), 255)

    def test_slider_moves_the_crop_and_delete_removes(self):
        self.upload(picture_bytes((800, 1600), black_box=(0, 0, 800, 800)))
        number = server.pictures()[0][0]
        for position, expected in (("0", 0), ("100", 255)):
            self.fetch("/picture", body=urlencode({"id": number, "position": position, "action": "save"}).encode())
            self.assertEqual(self.pixel(f"picture={number}", (400, 100)), expected)
        path = server.picture_path(number)
        self.fetch("/picture", body=urlencode({"id": number, "position": "0", "action": "delete"}).encode())
        self.assertEqual(server.pictures(), [])
        self.assertFalse(path.exists())

    def test_bad_pictures_are_refused(self):
        self.upload_refused(400, b"not a picture")
        self.upload_refused(400, picture_bytes((900, 100)))
        self.upload_refused(400, picture_bytes(kind="GIF"))
        self.upload_refused(400, picture_bytes()[:100])
        self.upload_refused(403, headers={"Origin": "http://evil.example"})
        with unittest.mock.patch.object(server, "MAX_UPLOAD", 100):
            self.upload_refused(413)
        self.assertEqual(server.pictures(), [])

    def test_picture_preview_is_what_the_device_gets(self):
        self.upload(picture_bytes(color=(120, 120, 120)))
        _, png = self.fetch("/preview.png")  # the next timed update
        _, raw = self.fetch("/image.raw", {"X-Wake": "timer"})
        preview = Image.open(io.BytesIO(png)).convert("1").tobytes()
        self.assertEqual(preview[: 440 * 100], raw[: 440 * 100])
        self.assertIn(0x00, [byte & 0x80 for byte in raw[: 440 * 100]])  # grey became dots

    def set_city(self, city):
        return self.fetch("/city", body=urlencode({"city": city}).encode())

    def test_weather_screen_is_in_the_rotation_and_never_fetches(self):
        server.store(weather_on="1", weather_pos="3")
        server.refresh_weather()
        self.web.reset_mock()
        self.assertEqual(self.wake("timer")[0], "weather")
        self.assertEqual(len(self.fetch("/image.raw")[1]), 48000)
        self.assertIn(b"Open-Meteo", self.fetch("/")[1])
        self.web.assert_not_called()

    def test_refresh_is_cached_and_a_failure_keeps_the_old_forecast(self):
        server.store(weather_on="1")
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

    def test_past_days_and_missing_values(self):
        forecast = server.parse_forecast(FORECAST)
        self.assertEqual([day[0] for day in server.upcoming(forecast, "2026-12-28")],
                         ["2026-12-28", "2026-12-29", "2026-12-30"])
        self.assertEqual(server.degrees(None), "?")
        self.assertEqual(server.degrees(-0.4), "0°")
        self.assertEqual(server.condition(1234), "Unknown")
        # no forecast yet, then one full of nulls
        empty = server.render("weather").tobytes()
        server.store(forecast=json.dumps({"time": "x", "now": None, "code": None,
                                          "days": [["2099-01-01", None, None, None, None]]}),
                     fetched=str(time.time()))
        self.assertNotEqual(server.render("weather").tobytes(), empty)

    def test_city_change(self):
        self.set_city("Tübingen")
        settings = server.load()
        self.assertEqual((settings["city"], settings["lat"]), ("Tübingen", "48.52"))
        self.assertEqual(settings["place"], "Tübingen, Baden-Württemberg, Deutschland")
        self.assertTrue(settings["forecast"])
        for answer in (lambda url: {}, OSError("offline")):
            self.web.side_effect = answer
            with self.assertRaises(HTTPError) as caught:
                self.set_city("Nowhere")
            self.assertEqual(caught.exception.code, 400)
            caught.exception.close()
        self.assertEqual(server.load(), settings)

    def post(self, path, **fields):
        return self.fetch(path, body=urlencode(fields).encode())

    def add_kid(self, name="Kid A"):
        self.post("/kid", action="add", name=name)
        return server.school()[0][-1][0]

    def add_test(self, kid, days=3, subject="Maths", note=""):
        day = (date.today() + timedelta(days)).isoformat()
        self.post("/test", action="save", id="", kid=kid, date=day, subject=subject, note=note)
        return server.school()[1]

    def refused_post(self, path, **fields):
        with self.assertRaises(HTTPError) as caught:
            self.post(path, **fields)
        self.assertEqual(caught.exception.code, 400)
        caught.exception.close()

    def test_school_screen_hides_past_tests_and_sorts_by_date(self):
        server.store(tests_on="1")
        self.assertEqual(self.wake("timer")[0], "text")  # no tests: the screen is skipped
        kid = self.add_kid()
        self.add_test(kid, 9, "Later")
        self.add_test(kid, 0, "Today")
        with closing(server.connect()) as db, db:  # a past date cannot be entered, it becomes past
            db.execute("INSERT INTO tests (kid, subject, date, note) VALUES (?, 'Old', '2000-01-01', '')", (kid,))
        self.assertEqual([test["subject"] for test in server.upcoming_tests()], ["Today", "Later"])
        self.assertEqual(self.wake("timer")[0], "tests")
        self.assertEqual([server.days_left(n) for n in (0, 1, 9)], ["today", "tomorrow", "in 9 days"])
        self.assertIn("<details>", self.fetch("/")[1].decode())

    def test_school_text_is_safe(self):
        kid = self.add_kid('Jürgen <"&>')
        self.add_test(kid, subject="Deutsch", note="line one\r\nline two " + "x" * 50)
        self.assertNotIn("\n", server.school()[1][0]["note"])
        self.assertIn("Jürgen &lt;&quot;&amp;&gt;", self.fetch("/")[1].decode())
        server.render("tests")

    def test_edit_and_delete(self):
        first, second = self.add_kid("Kid A"), self.add_kid("Kid B")
        number = self.add_test(first)[0]["id"]
        self.add_test(second)
        day = (date.today() + timedelta(5)).isoformat()
        self.post("/test", action="save", id=number, kid=second, date=day, subject="Art", note="bring paint")
        changed = [test for test in server.school()[1] if test["id"] == number][0]
        self.assertEqual((changed["kid"], changed["subject"], changed["date"]), (second, "Art", day))
        self.post("/test", action="delete", id=number)
        self.assertEqual(len(server.school()[1]), 1)
        self.post("/kid", action="delete", id=second)
        self.assertEqual(server.school(), ([(first, "Kid A")], []))

    def test_bad_school_input_changes_nothing(self):
        kid = self.add_kid()
        self.add_test(kid)
        before = server.school()
        good = {"action": "save", "id": "", "kid": kid, "date": "2099-01-01", "subject": "Maths", "note": ""}
        for bad in ({"date": "2099-13-01"}, {"date": "2000-01-01"}, {"subject": "  "}, {"subject": "x" * 41},
                    {"note": "x" * 81}, {"kid": 999}, {"id": 999}, {"action": "drop"}):
            self.refused_post("/test", **{**good, **bad})
        for bad in ({"action": "add", "name": " "}, {"action": "add", "name": "x" * 31},
                    {"action": "delete", "id": 999}):
            self.refused_post("/kid", **bad)
        self.assertEqual(server.school(), before)

    def test_too_many_tests_keep_the_soonest_and_count_the_rest(self):
        kids = [self.add_kid(f"Kid {letter}") for letter in "ABC"]
        for number in range(30):
            self.add_test(kids[number % 3], number, "W" * 40, "W" * 80)
        rows, more = server.test_rows(server.upcoming_tests())
        shown = [test for _, tests in rows for test in tests]
        self.assertGreater(more, 0)
        self.assertEqual(len(shown) + more, 30)
        soonest = [test["id"] for test in server.upcoming_tests()[: len(shown)]]
        self.assertEqual(sorted(test["id"] for test in shown), sorted(soonest))
        image = server.render("tests")
        self.assertNotIn(0, [image.getpixel((x, y)) for y in range(432, 443) for x in range(800)])
        self.assertNotIn(0, [image.getpixel((799, y)) for y in range(440)])

    def test_font_has_german_letters(self):
        font = server.load_font(40)
        missing = bytes(font.getmask("\uffff"))
        for letter in "ÄÖÜäöüß":
            self.assertNotEqual(bytes(font.getmask(letter)), missing, letter)

    def test_unknown_path_is_404(self):
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.base + "/nope")
        self.assertEqual(caught.exception.code, 404)
        caught.exception.close()


if __name__ == "__main__":
    unittest.main()
