import html
import io
import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from PIL import Image, ImageDraw, ImageFont, ImageOps

PORT = 8080
DB_PATH = os.environ.get("DB_PATH", "/data/trmnl.db")
DEFAULTS = {"message": "Write a message on the web page.", "size": "medium", "minutes": "60",
            "battery": "", "seen": "",
            "text_on": "1", "text_pos": "1", "picture_on": "1", "picture_pos": "2",
            "weather_on": "1", "weather_pos": "3",
            "tests_on": "1", "tests_pos": "4",
            "current": "text", "picture": "0",  # what the device shows now
            "city": "Stuttgart", "place": "Stuttgart, Baden-Württemberg, Deutschland",
            "lat": "48.78232", "lon": "9.17702", "forecast": "", "fetched": "0"}
SCREENS = {"text": "Message", "picture": "Pictures", "weather": "Weather", "tests": "School tests"}
MAX_KIDS, MAX_TESTS = 8, 200
ROW_HEIGHT, MAX_ROWS = 34, 12  # school test screen
WEATHER_MAX_AGE = 30 * 60  # about 48 requests a day
WEATHER_EXPIRED = 24 * 60 * 60
WEATHER_CODES = {  # WMO codes, from the Open-Meteo documentation
    0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Light showers", 81: "Showers", 82: "Heavy showers", 85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm, hail", 97: "Heavy thunderstorm", 99: "Thunderstorm, hail"}
weather_lock = threading.Lock()  # so an old city's forecast cannot overwrite a new one
SIZES = {"small": 32, "medium": 48, "large": 80}
MIN_FONT = 16
TEXT_WIDTH, TEXT_HEIGHT = 760, 420
MAX_MESSAGE = 1000
MAX_BODY = 16 * 1024
MAX_UPLOAD = 20 * 1024 * 1024
MAX_PIXELS = 50_000_000
MAX_PICTURES = 50
LOW_BATTERY_VOLTS = 3.5  # estimate for a single LiPo cell, not measured on this device


def connect():
    db = sqlite3.connect(DB_PATH)
    db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    # AUTOINCREMENT: a deleted number is never reused
    db.execute("CREATE TABLE IF NOT EXISTS pictures (id INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS kids (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY AUTOINCREMENT, kid INTEGER,"
               " subject TEXT, date TEXT, note TEXT)")
    return db


def school():
    """All kids as (number, name), and all tests sorted by date."""
    with closing(connect()) as db:
        db.row_factory = sqlite3.Row
        kids = [tuple(row) for row in db.execute("SELECT id, name FROM kids ORDER BY id")]
        tests = [dict(row) for row in db.execute("SELECT * FROM tests ORDER BY date, id")]
    return kids, tests


def upcoming_tests():
    today = date.today().isoformat()
    return [test for test in school()[1] if test["date"] >= today]


def clean(value, limit):
    """One line of text, or ValueError. Pillow cannot measure text with line breaks."""
    value = " ".join(value.split())
    if len(value) > limit:
        raise ValueError("too long")
    return value


def change_kid(body):
    """Add a kid, or delete one with all their tests. False if the form is bad."""
    try:
        form = parse_qs(body.decode("ascii"), keep_blank_values=True, errors="strict")
        action = form["action"][0]
        kids = school()[0]
        if action == "add":
            name = clean(form["name"][0], 30)
            if not name or len(kids) >= MAX_KIDS:
                return False
        else:
            number = int(form["id"][0])
            if action != "delete" or number not in dict(kids):
                return False
    except (KeyError, ValueError):
        return False
    with closing(connect()) as db, db:
        if action == "add":
            db.execute("INSERT INTO kids (name) VALUES (?)", (name,))
        else:
            db.execute("DELETE FROM tests WHERE kid = ?", (number,))
            db.execute("DELETE FROM kids WHERE id = ?", (number,))
    return True


def change_test(body):
    """Add (empty id), edit or delete one test. False if the form is bad."""
    try:
        form = parse_qs(body.decode("ascii"), keep_blank_values=True, errors="strict")
        action = form["action"][0]
        kids, tests = school()
        number = int(form["id"][0]) if form["id"][0] else None
        if number is not None and number not in {test["id"] for test in tests}:
            return False
        if action == "delete" and number is not None:
            with closing(connect()) as db, db:
                db.execute("DELETE FROM tests WHERE id = ?", (number,))
            return True
        kid = int(form["kid"][0])
        day = date.fromisoformat(form["date"][0])
        subject, note = clean(form["subject"][0], 40), clean(form["note"][0], 80)
    except (KeyError, ValueError):
        return False
    if action != "save" or kid not in dict(kids) or not subject or day < date.today():
        return False
    if number is None and len(tests) >= MAX_TESTS:
        return False
    with closing(connect()) as db, db:
        db.execute("INSERT OR REPLACE INTO tests (id, kid, subject, date, note) VALUES (?, ?, ?, ?, ?)",
                   (number, kid, subject, day.isoformat(), note))
    return True


def load():
    with closing(connect()) as db:
        return DEFAULTS | dict(db.execute("SELECT key, value FROM settings"))


def store(**values):
    with closing(connect()) as db, db:  # the second "db" commits
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", values.items())


def picture_path(number):
    return Path(DB_PATH).parent / "pictures" / f"{number}.png"


def pictures():
    """(number, crop position) of every stored picture, oldest first."""
    with closing(connect()) as db:
        rows = db.execute("SELECT id, position FROM pictures ORDER BY id").fetchall()
    return [row for row in rows if picture_path(row[0]).exists()]


def add_picture(data):
    """Store an upload as an upright greyscale picture that covers the screen. False if refused."""
    if len(pictures()) >= MAX_PICTURES:
        return False
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as original:
            width, height = original.size
            if width * height > MAX_PIXELS or max(width, height) > 4 * min(width, height):
                return False
            upright = ImageOps.exif_transpose(original).convert("RGBA")
        flat = Image.alpha_composite(Image.new("RGBA", upright.size, "white"), upright)
        # only this result is kept, so location data in the photo is dropped
        result = ImageOps.cover(flat.convert("L"), (800, 480))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False
    with closing(connect()) as db, db:  # a failed save also removes the row
        number = db.execute("INSERT INTO pictures (position) VALUES (50)").lastrowid
        picture_path(number).parent.mkdir(exist_ok=True)
        result.save(picture_path(number))
    return True


def change_picture(body):
    """Move the crop or delete one picture. False if the form is bad."""
    try:
        form = parse_qs(body.decode("ascii"))
        number, position = int(form["id"][0]), int(form["position"][0])
        action = form["action"][0]
    except (KeyError, ValueError):
        return False
    if number not in dict(pictures()) or not 0 <= position <= 100 or action not in ("save", "delete"):
        return False
    with closing(connect()) as db, db:
        if action == "save":
            db.execute("UPDATE pictures SET position = ? WHERE id = ?", (position, number))
        else:
            db.execute("DELETE FROM pictures WHERE id = ?", (number,))
    if action == "delete":
        picture_path(number).unlink(missing_ok=True)
    return True


def active(settings, stored):
    """The screens in their order, without switched off or empty ones."""
    empty = {"picture": not stored, "tests": not upcoming_tests()}
    names = [name for name in SCREENS if settings[name + "_on"] == "1" and not empty.get(name)]
    return sorted(names, key=lambda name: int(settings[name + "_pos"])) or ["text"]


def select(advance):
    """(screen, picture number) for the next timed or button update, or for the current one."""
    settings, stored = load(), pictures()
    screens = active(settings, stored)
    screen, picture = settings["current"], int(settings["picture"])
    if screen not in screens:
        screen = screens[0]
    elif advance:
        screen = screens[(screens.index(screen) + 1) % len(screens)]
    numbers = [number for number, _ in stored]
    if screen == "picture" and (advance or picture not in numbers):
        picture = next((number for number in numbers if number > picture), numbers[0])
    return screen, picture


def load_font(size):
    # Pillow's built-in font has no umlauts
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)  # in the container
    except OSError:
        return ImageFont.truetype("arial.ttf", size)  # for tests on Windows


def wrap(text, font, width):
    # mode "1" glyphs are wider than the smoothed ones getlength measures by default
    def measure(part):
        return font.getlength(part, mode="1")

    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}" if line else word
            if measure(candidate) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
            line = ""
            for char in word:  # break a word that is wider than the screen
                if line and measure(line + char) > width:
                    lines.append(line)
                    line = ""
                line += char
        lines.append(line)
    return lines


def layout(message, size):
    """Shrink from the chosen size until the whole message fits."""
    for points in range(SIZES[size], MIN_FONT - 1, -4):
        font = load_font(points)
        lines = wrap(message, font, TEXT_WIDTH)
        line_height = points * 5 // 4
        fits = len(lines) * line_height <= TEXT_HEIGHT
        if fits:
            break
    return font, lines, line_height, fits


def fetch_json(url):
    with urlopen(url, timeout=10) as answer:
        return json.load(answer)


def parse_forecast(data):
    """Keep what the screen shows. Raises if the answer has another shape."""
    now, daily = data["current"], data["daily"]
    days = zip(daily["time"], daily["weather_code"], daily["temperature_2m_max"],
               daily["temperature_2m_min"], daily["precipitation_probability_max"], strict=True)
    return {"time": now["time"], "now": now["temperature_2m"], "code": now["weather_code"],
            "days": [list(day) for day in days]}


def fetch_forecast(lat, lon):
    query = urlencode({
        "latitude": lat, "longitude": lon, "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": "auto", "forecast_days": 4})
    return parse_forecast(fetch_json(f"https://api.open-meteo.com/v1/forecast?{query}"))


# what a failed request or an unexpected answer can raise
WEATHER_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, HTTPException)


def refresh_weather():
    """Fetch a new forecast if the stored one is old. On failure the old one stays."""
    with weather_lock:
        settings = load()
        if settings["weather_on"] != "1" or time.time() - float(settings["fetched"]) < WEATHER_MAX_AGE:
            return
        try:
            forecast = fetch_forecast(settings["lat"], settings["lon"])
        except WEATHER_ERRORS as error:
            print(f"weather: {error!r}", flush=True)
            return
        store(forecast=json.dumps(forecast), fetched=str(time.time()))


def keep_weather_fresh():
    # in the background, so the device never waits for the internet
    while True:
        try:
            refresh_weather()
        except Exception as error:  # the thread must survive, for example a locked database
            print(f"weather: {error!r}", flush=True)
        time.sleep(5 * 60)


def set_city(body):
    """Look up a city and its forecast. Stores all of it, or nothing and returns False."""
    try:
        city = parse_qs(body.decode("ascii"), errors="strict")["city"][0].strip()
        if not 1 <= len(city) <= 80:
            return False
        with weather_lock:
            query = urlencode({"name": city, "count": 1, "language": "de"})
            found = fetch_json(f"https://geocoding-api.open-meteo.com/v1/search?{query}")["results"][0]
            lat, lon = float(found["latitude"]), float(found["longitude"])
            forecast = fetch_forecast(lat, lon)
            place = dict.fromkeys(found.get(key) for key in ("name", "admin1", "country"))
            store(city=str(found["name"]), place=", ".join(part for part in place if part), lat=str(lat),
                  lon=str(lon), forecast=json.dumps(forecast), fetched=str(time.time()))
    except WEATHER_ERRORS as error:
        print(f"city: {error!r}", flush=True)
        return False
    return True


def upcoming(forecast, today):
    return [day for day in forecast["days"] if day[0] >= today][:3]


def degrees(value):
    return "?" if value is None else f"{round(value)}°"


def condition(code):
    return WEATHER_CODES.get(code, "Unknown")


def fitted(text, size, width):
    """The largest font up to "size" that keeps the text inside "width"."""
    font = load_font(size)
    while size > 12 and font.getlength(text, mode="1") > width:
        size -= 2
        font = load_font(size)
    return font


def draw_weather(draw, settings):
    def centred(x, y, text, size, width):
        draw.text((x, y), text, font=fitted(text, size, width), fill=0, anchor="mm")

    centred(400, 40, settings["city"], 48, 760)
    days = []
    if settings["forecast"] and time.time() - float(settings["fetched"]) < WEATHER_EXPIRED:
        forecast = json.loads(settings["forecast"])
        days = upcoming(forecast, date.today().isoformat())
    if not days:
        centred(400, 220, "No weather data", 48, 760)
        return
    centred(400, 130, degrees(forecast["now"]), 110, 760)
    centred(400, 210, condition(forecast["code"]), 36, 760)
    for column, (day, code, high, low, rain) in enumerate(days):
        x = 400 + (2 * column - len(days) + 1) * 130
        centred(x, 270, date.fromisoformat(day).strftime("%a %d.%m."), 28, 250)
        centred(x, 308, condition(code), 26, 250)
        centred(x, 355, f"{degrees(high)} / {degrees(low)}", 46, 250)
        centred(x, 395, f"Rain {'?' if rain is None else rain}%", 24, 250)
    try:
        as_of = datetime.fromisoformat(forecast["time"]).strftime("As of %d.%m. %H:%M. ")
    except ValueError:
        as_of = ""
    centred(400, 428, as_of + "Weather data by Open-Meteo.com", 18, 760)


def days_left(days):
    return {0: "today", 1: "tomorrow"}.get(days, f"in {days} days")


def test_rows(tests):
    """Group the soonest tests that fit by kid: ([(name, tests)], number left out)."""
    kids = school()[0]
    for shown in range(len(tests), -1, -1):
        groups = [(name, [test for test in tests[:shown] if test["kid"] == number]) for number, name in kids]
        groups = [group for group in groups if group[1]]
        more = len(tests) - shown
        if len(groups) + shown + bool(more) <= MAX_ROWS:  # names, tests and the "+N more" line
            return groups, more


def shortened(text, font, width):
    if font.getlength(text, mode="1") <= width:
        return text
    while text and font.getlength(text + "…", mode="1") > width:
        text = text[:-1]
    return text + "…"


def draw_tests(draw):
    def row(x, y, text, font, width):
        draw.text((x, y), shortened(text, font, width), font=font, fill=0, anchor="lm")

    tests = upcoming_tests()
    if not tests:
        draw.text((400, 220), "No upcoming tests", font=load_font(48), fill=0, anchor="mm")
        return
    groups, more = test_rows(tests)
    big, small = load_font(30), load_font(24)
    y = 24
    for name, their_tests in groups:
        row(16, y, name, big, 768)
        draw.line((16, y + 17, 784, y + 17), fill=0)
        y += ROW_HEIGHT
        for test in their_tests:
            day = date.fromisoformat(test["date"])
            row(32, y, day.strftime("%a %d.%m."), small, 150)
            row(190, y, days_left((day - date.today()).days), small, 140)
            row(340, y, f"{test['subject']}: {test['note']}" if test["note"] else test["subject"], small, 444)
            y += ROW_HEIGHT
    if more:
        row(32, y, f"+{more} more", small, 444)


def render(screen="text", picture=0):
    """The one source for the device image and the preview (mode "1", 800 x 480)."""
    settings = load()
    image = Image.new("1", (800, 480), 1)
    positions = dict(pictures())
    if screen == "picture" and picture in positions:
        centre = positions[picture] / 100  # only the longer side is cropped
        with Image.open(picture_path(picture)) as stored:
            image = ImageOps.fit(stored, (800, 480), centering=(centre, centre)).convert("1")  # dithered
        draw = ImageDraw.Draw(image)
    elif screen == "weather":
        draw = ImageDraw.Draw(image)
        draw_weather(draw, settings)
    elif screen == "tests":
        draw = ImageDraw.Draw(image)
        draw_tests(draw)
    else:
        draw = ImageDraw.Draw(image)
        font, lines, line_height, _ = layout(settings["message"], settings["size"])
        top = 10 + (TEXT_HEIGHT - len(lines) * line_height) // 2
        for number, line in enumerate(lines):
            draw.text((400, top + number * line_height + line_height // 2), line, font=font, fill=0, anchor="mm")

    small = load_font(22)
    updated = datetime.now().strftime("Updated %d.%m.%Y %H:%M")
    draw.rectangle((4, 444, 20 + draw.textlength(updated, font=small), 476), fill=1)  # readable on pictures
    draw.text((12, 460), updated, font=small, fill=0, anchor="lm")
    if settings["battery"] and float(settings["battery"]) < LOW_BATTERY_VOLTS:
        draw.rectangle((600, 444, 795, 476), fill=0)
        draw.text((697, 460), "Battery low", font=small, fill=1, anchor="mm")
    return image


def to_png(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def test_form(kids, test):
    """The add form (test is None) or the edit form of one test."""
    values = test or {"id": "", "kid": None, "date": "", "subject": "", "note": ""}
    options = "".join(
        f'<option value="{number}"{" selected" if number == values["kid"] else ""}>{html.escape(name)}</option>'
        for number, name in kids
    )
    delete = '<button name="action" value="delete" formnovalidate>Delete</button>' if test else ""
    return (
        f'<form method="post" action="/test"><input type="hidden" name="id" value="{values["id"]}">'
        f'<p><label>Kid <select name="kid">{options}</select></label> '
        f'<label>Date <input type="date" name="date" required value="{values["date"]}"></label> '
        f'<label>Subject <input name="subject" maxlength="40" required value="{html.escape(values["subject"])}">'
        f'</label> <label>Note <input name="note" maxlength="80" value="{html.escape(values["note"])}"></label> '
        f'<button name="action" value="save">{"Save" if test else "Add test"}</button> {delete}</p></form>'
    )


def school_section():
    kids, tests = school()
    today = date.today().isoformat()

    def listed(number, past):
        return "".join(
            f'<h4>{date.fromisoformat(test["date"]).strftime("%d.%m.%Y")}</h4>{test_form(kids, test)}'
            for test in tests
            if test["kid"] == number and (test["date"] < today) == past
        )

    parts = []
    for number, name in kids:
        past = listed(number, True)
        parts.append(
            f"<h3>{html.escape(name)}</h3>{listed(number, False)}"
            + (f"<details><summary>Past tests</summary>{past}</details>" if past else "")
            + '<form method="post" action="/kid" onsubmit="return confirm(\'Delete this kid and all their tests?\')">'
            f'<input type="hidden" name="id" value="{number}">'
            '<p><button name="action" value="delete">Delete kid and all their tests</button></p></form>'
        )
    add = f"<h3>Add a test</h3>{test_form(kids, None)}" if kids else "<p>Add a kid first.</p>"
    return (
        "<h2>School tests</h2>" + add + "".join(parts)
        + '<form method="post" action="/kid"><p><label>New kid <input name="name" maxlength="30" required></label> '
        '<button name="action" value="add">Add kid</button></p></form>'
        '<img src="/preview.png?screen=tests" alt="Preview of the school test screen">'
    )


def page(saved):
    s = load()
    options = "".join(
        f'<option value="{name}"{" selected" if name == s["size"] else ""}>{name.title()}</option>'
        for name in SIZES
    )
    stored = pictures()
    screen_rows = "".join(
        f'<p><label><input type="checkbox" name="{name}_on" value="1"{" checked" if s[name + "_on"] == "1" else ""}>'
        f' {title}</label> <label>Position <input type="number" name="{name}_pos" min="1" max="9" required'
        f' value="{s[name + "_pos"]}"></label></p>'
        for name, title in SCREENS.items()
    )
    picture_rows = "".join(
        f'<form method="post" action="/picture"><input type="hidden" name="id" value="{number}">'
        f'<img src="/preview.png?picture={number}" alt="Picture {number} on the device screen">'
        f'<p><label>Crop position <input type="range" name="position" min="0" max="100" value="{position}"></label>'
        f' <button name="action" value="save">Save crop</button>'
        f' <button name="action" value="delete">Delete</button></p></form>'
        for number, position in stored
    )
    coming = SCREENS[select(True)[0]]
    device = "The device has not reported yet."
    if s["seen"]:
        device = f"Device last seen {s['seen']}, battery {s['battery'] or 'unknown'} V."
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TRMNL</title>
<style>
body {{ font: 16px sans-serif; max-width: 800px; margin: 1em auto; padding: 0 1em; }}
textarea {{ width: 100%; box-sizing: border-box; font: inherit; }}
img {{ width: 100%; border: 1px solid #888; }}
</style>
</head>
<body>
<h1>TRMNL</h1>
{'<p role="status">Saved.</p>' if saved else ''}
<form method="post" action="/">
<p><label for="message">Message</label><br>
<textarea id="message" name="message" rows="6" maxlength="{MAX_MESSAGE}">
{html.escape(s["message"])}</textarea></p>
<p><label for="size">Text size</label>
<select id="size" name="size">{options}</select></p>
<p><label for="minutes">Refresh every (minutes)</label>
<input id="minutes" name="minutes" type="number" min="1" max="1440" required value="{s["minutes"]}"></p>
<fieldset><legend>Screens (lowest position first)</legend>{screen_rows}</fieldset>
<p><button>Save</button></p>
</form>
<h2>Next update: {coming}</h2>
<img src="/preview.png" alt="Preview of the next screen">
<p>{device}</p>
<h2>Message screen</h2>
<img src="/preview.png?screen=text" alt="Preview of the message screen">
<h2>Weather screen</h2>
<form method="post" action="/city">
<p><label for="city">City</label> <input id="city" name="city" maxlength="80" required value="{html.escape(s["city"])}">
<button>Change city</button></p>
</form>
<p>Forecast for {html.escape(s["place"])}.</p>
<img src="/preview.png?screen=weather" alt="Preview of the weather screen">
<p><a href="https://open-meteo.com/">Weather data by Open-Meteo.com</a>
(<a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>).
Location data based on <a href="https://www.geonames.org">GeoNames</a>.</p>
{school_section()}
<h2>Pictures</h2>
<p>The pictures screen shows the next picture each time.</p>
<p><label for="file">Add a picture (JPEG or PNG)</label> <input id="file" type="file" accept="image/jpeg,image/png">
<button type="button" id="upload">Upload</button></p>
<p id="status" role="status"></p>
{picture_rows}
<script>
document.getElementById("upload").onclick = async () => {{
  const file = document.getElementById("file").files[0];
  const status = document.getElementById("status");
  if (!file) {{ status.textContent = "Choose a picture first."; return; }}
  status.textContent = "Uploading...";
  try {{
    const answer = await fetch("/upload", {{ method: "POST", body: file }});
    if (answer.ok) location.href = "/?saved";
    else status.textContent = "Not saved. Use a JPEG or PNG under 20 MB that is not extremely wide or tall.";
  }} catch (error) {{
    status.textContent = "Upload failed. The picture may be larger than 20 MB.";
  }}
}};
</script>
</body>
</html>"""


def remember_device(headers):
    """Keep only valid values, so a bad or manual request changes nothing."""
    try:
        volts = float(headers.get("X-Battery", ""))
    except ValueError:
        volts = 0
    if 0 < volts < 6:
        store(battery=f"{volts:.2f}")
    if headers.get("X-Wake") in ("timer", "button", "power"):
        store(seen=datetime.now().strftime("%d.%m.%Y %H:%M"))


def parse_form(body):
    """Return the settings to store, or None if any value is bad."""
    try:
        form = parse_qs(body.decode("ascii"), keep_blank_values=True, errors="strict")
        message = form["message"][0].replace("\r\n", "\n")
        size = form["size"][0]
        minutes = int(form["minutes"][0])
        screens = {}
        for name in SCREENS:
            screens[name + "_on"] = "1" if form.get(name + "_on") == ["1"] else "0"
            screens[name + "_pos"] = int(form[name + "_pos"][0])
    except (KeyError, ValueError):
        return None
    if not any(screens[name + "_on"] == "1" for name in SCREENS):
        return None
    if not all(1 <= screens[name + "_pos"] <= 9 for name in SCREENS):
        return None
    if size not in SIZES or not 1 <= minutes <= 1440 or len(message) > MAX_MESSAGE:
        return None
    if not layout(message, size)[3]:
        return None
    return {"message": message, "size": size, "minutes": str(minutes),
            **{key: str(value) for key, value in screens.items()}}


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # drop clients that stop talking

    def reply(self, content_type, body, extra={}):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in extra.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            self.reply("text/html; charset=utf-8", page(url.query == "saved").encode())
        elif url.path == "/preview.png":
            query = parse_qs(url.query)
            if query.get("screen") in (["text"], ["weather"], ["tests"]):
                choice = (query["screen"][0], 0)
            elif query.get("picture", [""])[0].isdecimal():
                choice = ("picture", int(query["picture"][0]))
            else:
                choice = select(True)  # what the next timed update shows
            self.reply("image/png", to_png(render(*choice)))
        elif url.path == "/image.raw":
            # store first, so a low battery warning is already in this image
            remember_device(self.headers)
            self.log_message("device battery=%s wake=%s", self.headers.get("X-Battery"), self.headers.get("X-Wake"))
            wake = self.headers.get("X-Wake")
            screen, picture = select(wake in ("timer", "button"))
            if wake in ("timer", "button", "power"):  # other requests change nothing
                store(current=screen, picture=str(picture))
            seconds = int(load()["minutes"]) * 60
            # tobytes() is already the panel format: MSB first, 1 = white
            self.reply("application/octet-stream", render(screen, picture).tobytes(), {"X-Sleep-Seconds": str(seconds)})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path not in ("/", "/upload", "/picture", "/city", "/kid", "/test"):
            self.send_error(404)
            return
        limit = MAX_UPLOAD if self.path == "/upload" else MAX_BODY
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            self.send_error(411)
            return
        # read a little past the limit before refusing, or the browser sees a reset
        body = self.rfile.read(min(length, max(limit, 1024 * 1024)))
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self.send_error(403, explain="Other websites may not change these settings.")
            return
        if length > limit:
            self.send_error(413)
            return
        if self.path == "/":
            values = parse_form(body)
            ok = values is not None
            if ok:
                store(**values)
        else:
            actions = {"/upload": add_picture, "/picture": change_picture, "/city": set_city,
                       "/kid": change_kid, "/test": change_test}
            ok = actions[self.path](body)
        if not ok:
            self.send_error(400, explain="Not saved. A value or picture was refused, the message is too long, "
                                    "the city was not found or the weather service did not answer.")
            return
        self.send_response(303)
        self.send_header("Location", "/?saved")
        self.send_header("Content-Length", "0")
        self.end_headers()


def make_server(port):
    return ThreadingHTTPServer(("", port), Handler)


if __name__ == "__main__":
    threading.Thread(target=keep_weather_fresh, daemon=True).start()
    make_server(PORT).serve_forever()
