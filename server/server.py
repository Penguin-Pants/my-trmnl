import base64
import io
import json
import math
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

import ical

PORT = 8080
DB_PATH = os.environ.get("DB_PATH", "/data/trmnl.db")
PAGE = Path(__file__).with_name("page.html").read_bytes()
SHOPPING_PAGE = Path(__file__).with_name("shopping.html").read_bytes()
WORDS = Path(__file__).with_name("words.json")  # the German words of the day
GALLERY = Path(__file__).with_name("gallery")  # the artworks and mountains, with their names in gallery.json
DEFAULTS = {"message": "Write a message on the web page.", "size": "medium", "minutes": "60",
            "quiet": "0", "quiet_from": "23:00", "quiet_to": "06:00",  # no updates between these times
            "portrait": "0",
            "battery": "", "seen": "",
            # the old page kept its screens in these; now only migrate() reads them
            "text_on": "1", "text_pos": "1", "picture_on": "1", "picture_pos": "2",
            "weather_on": "1", "weather_pos": "3",
            "tests_on": "1", "tests_pos": "4", "current": "text", "picture": "0",
            "version": "0",  # goes up with every save, so two open pages cannot overwrite each other
            "slide": "0", "spot": "0",  # what the device shows now: slide number and its place in the list
            "city": "Stuttgart", "place": "Stuttgart, Baden-Württemberg, Deutschland",
            "lat": "48.78232", "lon": "9.17702", "forecast": "", "fetched": "0",
            "bitcoin": "", "bitcoin_at": "0"}  # the last prices and their time
MAX_KIDS, MAX_TESTS, MAX_SLIDES, MAX_ITEMS = 8, 200, 60, 30
MAX_ID = 2**53 - 1  # the largest whole number that a browser keeps exactly
# the server has no German locale
LANGUAGES = ("en", "de")
GERMAN = {  # every text that the server draws, except the ones that a person typed. A test finds missing ones.
    "Updated": "Stand", "as of": "Stand", "Today": "Heute", "Tomorrow": "Morgen", "today": "heute", "tomorrow": "morgen",
    "in {} days": "in {} Tagen", "Week": "KW", "week": "KW", "+{} more": "+{} weitere",
    "Mar": "Mär", "May": "Mai", "Oct": "Okt", "Dec": "Dez",  # the other short months are the same
    "Monday": "Montag", "Tuesday": "Dienstag", "Wednesday": "Mittwoch", "Thursday": "Donnerstag", "Friday": "Freitag",
    "Saturday": "Samstag", "Sunday": "Sonntag",
    "Date": "Datum", "Days left": "Wann", "Subject": "Fach", "Note": "Notiz", "Kid": "Kind",
    "School tests": "Klassenarbeiten", "Tests: {}": "Klassenarbeiten: {}", "No upcoming tests": "Keine Klassenarbeiten",
    "No weather data": "Keine Wetterdaten", "No hourly data": "Keine Stundenwerte", "Feels like": "Gefühlt",
    "Rain": "Regen", "Wind": "Wind", "Sun": "Sonne",
    "Clear": "Klar", "Mainly clear": "Meist klar", "Partly cloudy": "Teils bewölkt", "Overcast": "Bedeckt",
    "Fog": "Nebel", "Rime fog": "Reifnebel", "Light drizzle": "Leichter Niesel", "Drizzle": "Nieselregen",
    "Heavy drizzle": "Starker Niesel", "Freezing drizzle": "Gefrierender Niesel", "Light rain": "Leichter Regen",
    "Heavy rain": "Starker Regen", "Freezing rain": "Gefrierender Regen", "Light snow": "Leichter Schnee",
    "Snow": "Schnee", "Heavy snow": "Starker Schnee", "Snow grains": "Schneegriesel", "Light showers": "Leichte Schauer",
    "Showers": "Schauer", "Heavy showers": "Starke Schauer", "Snow showers": "Schneeschauer", "Thunderstorm": "Gewitter",
    "Thunderstorm, hail": "Gewitter mit Hagel", "Heavy thunderstorm": "Starkes Gewitter", "Unknown": "Unbekannt",
    "Choose a stop": "Haltestelle wählen", "No departures found": "Keine Abfahrten gefunden", "No departures": "Keine Abfahrten",
    "No answer from VVS": "Keine Antwort vom VVS", "+{} more directions": "+{} weitere Richtungen", "NOW": "JETZT",
    "Choose a date": "Datum wählen", "day until": "Tag bis", "days until": "Tage bis", "the event": "Termin",
    "{} is over": "{} ist vorbei", "Today: {}": "Heute: {}",
    "Waste collection": "Müllabfuhr", "No dates left": "Keine Termine mehr", "Add the waste dates": "Mülltermine hinzufügen",
    "Family calendar": "Familienkalender", "Nothing planned": "Nichts geplant", "Choose a calendar": "Kalender wählen",
    "Add a calendar": "Kalender hinzufügen", "Shopping": "Einkaufen", "Nothing to buy": "Nichts zu kaufen",
    "No Bitcoin price": "Kein Bitcoin-Kurs", "Picture not found": "Bild nicht gefunden"}
COLUMNS = {"date": "Date", "days": "Days left", "subject": "Subject", "note": "Note", "kid": "Kid"}
KID_GAPS = {"None": 0, "Small": 12, "Medium": 24, "Large": 48}
NAME_HEIGHT = 38  # name of a kid
LINE_HEIGHT = 28  # second line of a test, in portrait
ROW_HEIGHTS = {"Tight": 28, "Normal": 34, "Wide": 44, "Extra wide": 56}
TESTS_LOOK = {"style": "list", "gap": "Medium", "rows": "Normal", "side": False,
              "cols": ["date", "days", "subject", "note"], "title": "", "lang": "en",
              # dots right and down from the automatic place, for "title", "all" or the number of a kid
              "moves": {"landscape": {}, "portrait": {}}}
MAX_MOVE = 800
TOP, EDGE = 10, 16  # automatic place of the first line
KID_WIDTH = 240  # a table that is moved to the right gets narrower, but not more than this
WEATHER_VIEWS = ("full", "hours", "simple")
WEATHER_FACTS = ("feels", "rain", "wind", "sun")
WEATHER_LOOK = {"view": "full", "show": list(WEATHER_FACTS), "lang": "en"}
ART_LOOK = {"size": "whole", "name": True, "lang": "en"}
MOUNTAIN_LOOK = {"name": True, "lang": "en"}
WORD_LOOK = {"example": True, "lang": "de"}  # the words are explained in German, so the line below is German too
DEPARTURE_VIEWS = ("rows", "list", "badges")
DEPARTURE_SPLITS = ("", "below", "beside")
DEPARTURES_LOOK = {"view": "rows", "stop": None, "lines": [], "clock": False, "split": "", "lang": "en",
                   "sides": ["Towards Hauptbahnhof", "Away from Hauptbahnhof"]}
VVS = "https://www3.vvs.de/mngvvs/"  # the VVS timetable service, no key needed
VVS_FRESH = 60  # a newer answer is not asked for again
VVS_PAUSE = 20  # after a failure
VVS_WAIT = 3  # the device gives up after about 5 seconds
VVS_SPARE_AGE = 30 * 60  # the spare times, for when VVS does not answer, are never much older than this
VVS_LATE = 5 * 60  # from then on the slide shows the time of the data
MAX_DEPARTURES, MAX_DIRECTIONS = 100, 100
BITCOIN = "https://api.coinbase.com/v2/exchange-rates?currency=BTC"  # one answer has all currencies, no key needed
BITCOIN_FRESH, BITCOIN_LATE = 5 * 60, 15 * 60  # not asked for again before, shown with its time after
CALENDAR_AGE = {"calendar": 30 * 60, "waste": 12 * 60 * 60}  # seconds between two requests
CALENDAR_LATE = 24 * 60 * 60  # from then on the block shows the day of the data
CALENDAR_DAYS = 400  # how far ahead events are kept
AGENDA_DAYS = 14  # how far ahead the calendar block looks
MAX_CALENDARS, MAX_CALENDAR = 10, 10 * 1024 * 1024
MAX_SHOPPING, MAX_THING = 100, 60  # things to buy, and letters of one thing
BOUGHT_AGE = 7 * 24 * 60 * 60  # how long a bought thing can be put back
# Small blocks on a free slide. "land" and "port" hold their place as [left, top, width, height] in dots.
LIST_LOOK = {"text": "medium", "head": True}
BLOCKS = {  # kind: (styles, first settings)
    "weather": (("now", "today", "days"), {"style": "today"}),
    "trains": (("list", "rows", "badges"), {"style": "list", "stop": None, "lines": [], "clock": False} | LIST_LOOK),
    "tests": (("list",), {"style": "list", "kid": 0} | LIST_LOOK),  # kid 0: all
    "date": (("line", "sheet"), {"style": "line", "week": True}),
    "countdown": (("big", "line"), {"style": "big", "event": "", "day": ""}),
    "waste": (("next", "list"), {"style": "next", "off": []} | LIST_LOOK),
    "calendar": (("today", "days"), {"style": "days", "off": []} | LIST_LOOK),
    "shopping": (("list",), {"style": "list"} | LIST_LOOK),
    "bitcoin": (("both", "eur", "usd"), {"style": "both"}),
    "word": (("card",), {"style": "card"} | WORD_LOOK)}
BLOCK_FRAMES = ("none", "box", "top", "dots")
BLOCK_TEXT = {"small": 20, "medium": 26, "large": 34}
BLOCK_ROOM = {"land": (800, 448), "port": (480, 768)}  # the lines below belong to "Updated" and the battery
BLOCK_LEAST = (96, 32)
SYMBOLS = "★♥☺☀☁☂❄⚡☾✿♪☕✈☎✉✏✂⌂⚑♛✓✗⚠⚙→←↑↓"  # all are in DejaVu Sans; page.html has the same list
NIGHT_EARLY = 5 * 60  # the clock of the device is not exact: this close to the sleep period or its end is close enough
WEATHER_MAX_AGE = 30 * 60  # about 48 requests a day
WEATHER_LATE = 2 * 60 * 60  # from then on the slide shows the time of the data
WEATHER_EXPIRED = 24 * 60 * 60
WEATHER_CODES = {  # WMO codes, from the Open-Meteo documentation
    0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Light showers", 81: "Showers", 82: "Heavy showers", 85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm, hail", 97: "Heavy thunderstorm", 99: "Thunderstorm, hail"}
weather_wanted = threading.Event()  # set after a save, so a new weather slide does not wait
board_locks = {}  # stop or "bitcoin" -> lock, so one slow stop does not hold up the others
board_tried = {}  # stop or "bitcoin" -> time of the last failure
weather_lock = threading.Lock()  # so an old city's forecast cannot overwrite a new one
SIZES = {"small": 32, "medium": 48, "large": 80, "huge": 130}
MIN_FONT = 16
LANDSCAPE, PORTRAIT = (800, 480), (480, 800)  # a text or symbol keeps its LANDSCAPE place, scaled for PORTRAIT
FOOTER = 20  # height of the "Updated" line
MAX_MESSAGE = 1000
MAX_BODY = 1024 * 1024
MAX_UPLOAD = 20 * 1024 * 1024
MAX_PIXELS = 50_000_000
MAX_PICTURES = 200  # files, with those that Undo can still bring back
PICTURE_GRACE = 24 * 60 * 60  # how long a removed picture stays for Undo
LOW_BATTERY_VOLTS = 3.5  # estimate for a single LiPo cell, not measured on this device
# (volts, percent) for a TRMNL 7.5" kit, posted by one user, so the percent is an estimate:
# https://community.home-assistant.io/t/trmnl-7-5-og-diy-kit-battery-voltage-status-not-working/945150
BATTERY_CURVE = ((3.27, 0), (3.30, 5), (3.41, 10), (3.49, 20), (3.58, 30), (3.68, 40), (3.75, 50), (3.80, 60),
                 (3.85, 70), (3.91, 80), (3.96, 90), (4.15, 100))


class Refused(ValueError):
    """Bad input. The text is shown on the web page."""


def connect():
    db = sqlite3.connect(DB_PATH)
    db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    # AUTOINCREMENT: a deleted number is never reused
    db.execute("CREATE TABLE IF NOT EXISTS pictures (id INTEGER PRIMARY KEY AUTOINCREMENT, position INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS kids (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY AUTOINCREMENT, kid INTEGER,"
               " subject TEXT, date TEXT, note TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS slides (id INTEGER PRIMARY KEY, place INTEGER, data TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS boards (stop TEXT PRIMARY KEY, fetched REAL, data TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS tracks (stop TEXT PRIMARY KEY, first TEXT)")  # the track on side 1
    # the url is a secret: state() never sends it. An uploaded file has none.
    db.execute("CREATE TABLE IF NOT EXISTS calendars (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, name TEXT,"
               " url TEXT, fetched REAL, failed INTEGER, events TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS shopping (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, bought REAL)")
    if not db.execute("SELECT 1 FROM settings WHERE key = 'version'").fetchone():
        migrate(db)
    return db


def migrate(db):
    """Turn the screens of the old page into slides, once. The old settings stay as they are."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM settings WHERE key = 'version'").fetchone():
            return  # another request was faster
        old = DEFAULTS | dict(db.execute("SELECT key, value FROM settings"))
        slides, shown = [], 0
        for name in sorted(("text", "picture", "weather", "tests"), key=lambda name: int(old[name + "_pos"])):
            hidden = old[name + "_on"] != "1"
            if name == "text":
                items = [{"id": 1, "kind": "text", "text": old["message"], "size": old["size"], "x": 400, "y": 220}]
                new = [{"type": "free", "photo": None, "crop": 50, "items": items if old["message"] else []}]
            elif name == "picture":
                rows = db.execute("SELECT id, position FROM pictures ORDER BY id").fetchall()
                new = [{"type": "free", "photo": number, "crop": crop, "items": []}
                       for number, crop in rows if picture_path(number).exists()]
            else:
                new = [{"type": name, "look": WEATHER_LOOK if name == "weather" else TESTS_LOOK}]
            for slide in new:
                slides.append({"id": len(slides) + 1, **slide, "hidden": hidden})
                if name == old["current"] and (name != "picture" or str(slide["photo"]) == old["picture"]):
                    shown = len(slides) - 1
        if all(slide["hidden"] for slide in slides):
            slides[0]["hidden"] = False
        write_slides(db, slides)
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                       [("version", "1"), ("slide", str(slides[shown]["id"])), ("spot", str(shown))])


def write_slides(db, slides):
    db.execute("DELETE FROM slides")
    db.executemany("INSERT INTO slides (id, place, data) VALUES (?, ?, ?)",
                   [(slide["id"], place, json.dumps(slide)) for place, slide in enumerate(slides)])


def read_slides(db):
    return [json.loads(data) for data, in db.execute("SELECT data FROM slides ORDER BY place")]


def load():
    with closing(connect()) as db:
        return DEFAULTS | dict(db.execute("SELECT key, value FROM settings"))


def store(**values):
    with closing(connect()) as db, db:  # the second "db" commits
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)", values.items())


def document():
    """Everything that the page edits, read in one step."""
    with closing(connect()) as db, db:
        db.execute("BEGIN")
        settings = DEFAULTS | dict(db.execute("SELECT key, value FROM settings"))
        kids = [{"id": number, "name": name} for number, name in db.execute("SELECT id, name FROM kids ORDER BY id")]
        fields = ("id", "kid", "subject", "date", "note")
        tests = [dict(zip(fields, row))
                 for row in db.execute("SELECT id, kid, subject, date, note FROM tests ORDER BY date, id")]
        return {"version": int(settings["version"]), "minutes": int(settings["minutes"]),
                "portrait": settings["portrait"] == "1",
                "quiet": {"on": settings["quiet"] == "1", "from": settings["quiet_from"], "to": settings["quiet_to"]},
                "kids": kids, "tests": tests, "slides": read_slides(db)}


def whole(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Refused("A number is outside its limits.")
    return value


def one_of(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise Refused("The page sent an unknown choice. Reload the page.")
    return value


def some_of(values, choices):
    if not isinstance(values, list) or len(set(values)) != len(values):
        raise Refused("The page sent an unknown choice. Reload the page.")
    return [one_of(value, choices) for value in values]


def plain(value, limit, what):
    if not isinstance(value, str) or len(value) > limit:
        raise Refused(f"{what} is too long.")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise Refused(f"{what} has a broken character.") from None
    return value


def clean(value, limit, what, empty=False):
    """One line of text. Pillow cannot measure text with line breaks."""
    value = " ".join(plain(value, limit * 2, what).split())
    if len(value) > limit:
        raise Refused(f"{what} is too long.")
    if not value and not empty:
        raise Refused(f"{what} is empty.")
    return value


def unique(entries):
    if len({entry["id"] for entry in entries}) != len(entries):
        raise Refused("The page sent the same number twice. Reload the page.")
    return entries


def screen_size(portrait):
    return PORTRAIT if portrait else LANDSCAPE


def check_item(data, screen):
    if data["kind"] in BLOCKS:
        return check_block(data)
    kind = one_of(data["kind"], ("text", "symbol"))
    if kind == "text":
        text = plain(data["text"], MAX_MESSAGE, "The text").replace("\r\n", "\n")
    else:
        text = one_of(data["text"], tuple(SYMBOLS))
    item = {"id": whole(data["id"], 1, MAX_ID), "kind": kind, "text": text, "size": one_of(data["size"], SIZES),
            "x": whole(data["x"], 0, 800), "y": whole(data["y"], 0, 480)}
    if kind == "text" and not layout(text, item["size"], screen)[3]:
        raise Refused("The text is too long for one slide.")
    return item


def check_block(data):
    kind, places = data["kind"], {}
    styles, first = BLOCKS[kind]
    look = {"lang": "en"} | first | data["look"]
    for shape, room in BLOCK_ROOM.items():
        left, top, width, height = data[shape]
        places[shape] = [whole(left, 0, room[0] - BLOCK_LEAST[0]), whole(top, 0, room[1] - BLOCK_LEAST[1])]
        places[shape] += [whole(width, BLOCK_LEAST[0], room[0] - left), whole(height, BLOCK_LEAST[1], room[1] - top)]
    checked = {"style": one_of(look["style"], styles), "frame": one_of(look.get("frame", "none"), BLOCK_FRAMES),
               "lang": one_of(look["lang"], LANGUAGES)}
    if "text" in first:
        checked |= {"text": one_of(look["text"], BLOCK_TEXT), "head": look["head"] is True}
    if kind == "trains":
        checked |= {"stop": check_named_stop(look["stop"]), "lines": check_lines(look["lines"]),
                    "clock": look["clock"] is True}
    elif kind == "tests":
        checked["kid"] = whole(look["kid"], 0, MAX_ID)
    elif kind == "date":
        checked["week"] = look["week"] is True
    elif kind == "word":
        checked["example"] = look["example"] is True
    elif kind == "countdown":
        checked["event"] = clean(look["event"], 40, "The event", empty=True)
        try:
            checked["day"] = date.fromisoformat(look["day"]).isoformat() if look["day"] else ""
        except ValueError:
            raise Refused("The countdown has a bad date.") from None
    elif kind == "calendar":
        checked["off"] = [whole(number, 1, MAX_ID) for number in look["off"][:100]]
    elif kind == "waste":
        checked["off"] = [clean(name, 200, "The bin") for name in look["off"][:100]]
    return {"id": whole(data["id"], 1, MAX_ID), "kind": kind, **places, "look": checked}


def check_departures(look):
    look = DEPARTURES_LOOK | look  # an older slide does not have every setting
    if not isinstance(look["sides"], list) or len(look["sides"]) != 2:
        raise Refused("The track needs two sides. Reload the page.")
    return {"view": one_of(look["view"], DEPARTURE_VIEWS), "stop": check_named_stop(look["stop"]),
            "lines": check_lines(look["lines"]), "clock": look["clock"] is True, "split": one_of(look["split"], DEPARTURE_SPLITS),
            "sides": [clean(name, 40, "The heading", empty=True) for name in look["sides"]],
            "lang": one_of(look["lang"], LANGUAGES)}


def check_named_stop(stop):
    return None if stop is None else {"id": check_stop(stop["id"]), "name": clean(stop["name"], 100, "The stop name")}


def check_lines(lines):
    if not isinstance(lines, list) or len(lines) > MAX_DIRECTIONS:
        raise Refused("There are too many directions.")
    lines = [{"line": clean(entry["line"], 10, "The line"), "to": clean(entry["to"], 100, "The direction"),
              "text": clean(entry["text"], 60, "The direction text", empty=True), "show": entry["show"] is True,
              "side": whole(entry.get("side", 0), 0, 2)}  # 0: the side that the track of the train tells
             for entry in lines]
    if len({(entry["line"], entry["to"]) for entry in lines}) != len(lines):
        raise Refused("The page sent the same direction twice. Reload the page.")
    return lines


def check_stop(number):
    if not isinstance(number, str) or not re.fullmatch(r"[A-Za-z0-9:_.-]{1,60}", number):
        raise Refused("The stop is not valid. Search for it again.")
    return number


def check_moves(moves):
    checked = {}
    for shape in TESTS_LOOK["moves"]:
        if len(moves[shape]) > 50:
            raise Refused("There are too many positions.")
        checked[shape] = {}
        for key, (right, down) in moves[shape].items():
            if not re.fullmatch(r"title|all|[1-9][0-9]{0,15}", key):
                raise Refused("The page sent an unknown position. Reload the page.")
            checked[shape][key] = [whole(right, -MAX_MOVE, MAX_MOVE), whole(down, -MAX_MOVE, MAX_MOVE)]
    return checked


def check_slide(data, photos, screen):
    kind = one_of(data["type"], ("free", "weather", "tests", "departures", "art", "mountain", "word"))
    slide = {"id": whole(data["id"], 1, MAX_ID), "type": kind, "hidden": data["hidden"] is True}
    if kind == "free":
        photo = data["photo"]
        if photo is not None and (type(photo) is not int or photo not in photos):
            raise Refused("A photo is no longer on the server. Remove it from the slide or upload it again.")
        if not isinstance(data["items"], list) or len(data["items"]) > MAX_ITEMS:
            raise Refused(f"A slide can have up to {MAX_ITEMS} blocks, texts and symbols.")
        name = clean(data.get("name", ""), 40, "The name of the slide", empty=True)
        # a night slide is only shown in the sleep period
        return slide | ({"name": name} if name else {}) | ({"night": True} if data.get("night") is True else {}) | {
            "photo": photo, "crop": whole(data["crop"], 0, 100),
            "items": unique([check_item(item, screen) for item in data["items"]])}
    look = data["look"]
    if kind == "departures":
        return slide | {"look": check_departures(look)}
    if kind == "weather":
        look = WEATHER_LOOK | look
        return slide | {"look": {"view": one_of(look["view"], WEATHER_VIEWS),
                                 "show": some_of(look["show"], WEATHER_FACTS), "lang": one_of(look["lang"], LANGUAGES)}}
    if kind in ("art", "mountain"):
        look = (ART_LOOK if kind == "art" else MOUNTAIN_LOOK) | look
        size = {"size": one_of(look["size"], ("whole", "fill"))} if kind == "art" else {}
        return slide | {"look": size | {"name": look["name"] is True, "lang": one_of(look["lang"], LANGUAGES)}}
    if kind == "word":
        look = WORD_LOOK | look
        return slide | {"look": {"example": look["example"] is True, "lang": one_of(look["lang"], LANGUAGES)}}
    look = TESTS_LOOK | look  # a slide from before the title has no "title" and "moves"
    columns = some_of(look["cols"], COLUMNS)
    if not columns:
        raise Refused("Choose at least one column.")
    return slide | {"look": {"style": one_of(look["style"], ("list", "table")), "gap": one_of(look["gap"], KID_GAPS),
                             "rows": one_of(look["rows"], ROW_HEIGHTS), "side": look["side"] is True,
                             "cols": columns, "title": clean(look["title"], 60, "The title", empty=True),
                             "moves": check_moves(look["moves"]), "lang": one_of(look["lang"], LANGUAGES)}}


def check_quiet(data):
    for clock in (data["from"], data["to"]):
        if not isinstance(clock, str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", clock):
            raise Refused("A sleep time is not valid.")
    if data["from"] == data["to"]:
        raise Refused("The sleep period must start and end at different times.")
    return {"quiet": "1" if data["on"] is True else "0", "quiet_from": data["from"], "quiet_to": data["to"]}


def check_school(data):
    kids = unique([{"id": whole(kid["id"], 1, MAX_ID), "name": clean(kid["name"], 30, "The name")}
                   for kid in data["kids"]])
    numbers = {kid["id"] for kid in kids}
    tests = []
    for test in data["tests"]:
        try:
            day = date.fromisoformat(test["date"])
        except ValueError:
            raise Refused("A test has a bad date.") from None
        if test["kid"] not in numbers:
            raise Refused("A test belongs to no kid.")
        tests.append({"id": whole(test["id"], 1, MAX_ID), "kid": test["kid"], "date": day.isoformat(),
                      "subject": clean(test["subject"], 40, "The subject"),
                      "note": clean(test["note"], 80, "The note", empty=True)})
    if len(kids) > MAX_KIDS:
        raise Refused(f"You can add up to {MAX_KIDS} kids.")
    if len(tests) > MAX_TESTS:
        raise Refused(f"You can keep up to {MAX_TESTS} tests. Delete past tests first.")
    return kids, sorted(unique(tests), key=lambda test: (test["date"], test["id"]))


def check_slides(data, photos, screen):
    slides = unique([check_slide(slide, photos, screen) for slide in data["slides"]])
    if len(slides) > MAX_SLIDES:
        raise Refused(f"You can have up to {MAX_SLIDES} slides.")
    if all(slide["hidden"] or slide.get("night") for slide in slides):
        raise Refused("At least one slide must be visible.")
    if sum("night" in slide for slide in slides) > 1:
        raise Refused("Only one slide can be the good night screen.")
    kinds = [slide["type"] for slide in slides]
    if any(kinds.count(kind) > 1 for kind in ("weather", "tests", "art", "mountain", "word")):
        raise Refused("Weather, school tests, daily art, mountain lines and the word of the day can each be on one slide only.")
    return slides


def save(data):
    """Store the whole document, or nothing. Returns the new version, or None if another page saved first."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")  # check and write in one step
        version = int(db.execute("SELECT value FROM settings WHERE key = 'version'").fetchone()[0])
        if whole(data["version"], 0, MAX_ID) != version:
            return None
        minutes, quiet = whole(data["minutes"], 1, 1440), check_quiet(data["quiet"])
        kids, tests = check_school(data)
        portrait = data["portrait"] is True
        slides = check_slides(data, picture_numbers(db), screen_size(portrait))
        for number in used_pictures(read_slides(db)) - used_pictures(slides):
            if picture_path(number).exists():
                os.utime(picture_path(number))  # the time for Undo starts now
        db.execute("DELETE FROM kids")
        db.execute("DELETE FROM tests")
        db.executemany("INSERT INTO kids (id, name) VALUES (:id, :name)", kids)
        db.executemany("INSERT INTO tests (id, kid, subject, date, note)"
                       " VALUES (:id, :kid, :subject, :date, :note)", tests)
        write_slides(db, slides)
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                       [("minutes", str(minutes)), ("version", str(version + 1)),
                        ("portrait", "1" if portrait else "0"), *quiet.items()])
    weather_wanted.set()
    return version + 1


def state():
    """What the page needs when it opens."""
    settings = load()
    sizes = {}
    with closing(connect()) as db:
        numbers = picture_numbers(db)
    for number in numbers:
        with Image.open(picture_path(number)) as stored:
            sizes[number] = stored.size
    battery = float(settings["battery"] or 0)
    return document() | {"photos": sizes, "next": select(True)[0]["id"], "city": settings["city"],
                         "place": settings["place"], "fetched": settings["fetched"], "seen": settings["seen"],
                         "battery": battery, "low": 0 < battery < LOW_BATTERY_VOLTS,
                         "calendars": list_calendars(), "shopping": [entry["name"] for entry in shopping_list()["items"]]}


def picture_path(number):
    return Path(DB_PATH).parent / "pictures" / f"{number}.png"


def picture_numbers(db):
    return {number for number, in db.execute("SELECT id FROM pictures") if picture_path(number).exists()}


def used_pictures(slides):
    return {slide["photo"] for slide in slides if slide.get("photo")}


def remove_unused_pictures(age=PICTURE_GRACE):
    """Delete pictures that have been on no slide for "age" seconds."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")  # so no save can use one of them meanwhile
        for number in picture_numbers(db) - used_pictures(read_slides(db)):
            if time.time() - picture_path(number).stat().st_mtime >= age:
                picture_path(number).unlink()
                db.execute("DELETE FROM pictures WHERE id = ?", (number,))


def add_picture(data):
    """Store an upload as an upright greyscale picture that covers the screen. Returns its number and size."""
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as original:
            width, height = original.size
            if width * height > MAX_PIXELS:
                raise Refused("The photo has too many pixels.")
            if max(width, height) > 4 * min(width, height):
                raise Refused("The photo is too wide or too tall.")
            upright = ImageOps.exif_transpose(original).convert("RGBA")
        flat = Image.alpha_composite(Image.new("RGBA", upright.size, "white"), upright)
        # only this result is kept, so location data in the photo is dropped
        # up to 800 high if the photo has that many dots, so it is also sharp in portrait
        result = ImageOps.cover(flat.convert("L"), (800, max(480, min(800, *flat.size))))
    except Refused:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise Refused("The file is not a readable JPEG or PNG.") from None
    with closing(connect()) as db:
        full = len(picture_numbers(db)) >= MAX_PICTURES
    if full:
        remove_unused_pictures(10 * 60)
    with closing(connect()) as db, db:  # a failed save also removes the row
        db.execute("BEGIN IMMEDIATE")
        if len(picture_numbers(db)) >= MAX_PICTURES:
            raise Refused("The server holds too many photos. Delete some and try again in 10 minutes.")
        number = db.execute("INSERT INTO pictures (position) VALUES (50)").lastrowid
        picture_path(number).parent.mkdir(exist_ok=True)
        result.save(picture_path(number))
    return {"photo": number, "size": result.size}


def upcoming_tests(tests):
    today = date.today().isoformat()
    return [test for test in tests if test["date"] >= today]


def select(advance):
    """(slide, place) for the next timed or button update, or for the current one."""
    settings, doc = load(), document()
    slides, empty = doc["slides"], not upcoming_tests(doc["tests"])
    visible = [not slide["hidden"] and not slide.get("night") for slide in slides]
    shown = [seen and not (slide["type"] == "tests" and empty) for seen, slide in zip(visible, slides)]
    if not any(shown):
        shown = visible
    here = next((place for place, slide in enumerate(slides) if slide["id"] == int(settings["slide"])), None)
    if here is None:
        start = int(settings["spot"])  # the slide was deleted: its place now has the one after it
    else:
        start = here + (advance or not shown[here])
    place = next(place % len(slides) for place in range(start, start + len(slides)) if shown[place % len(slides)])
    return slides[place], place


def load_font(size, bold=False, serif=False):
    # Pillow's built-in font has no umlauts
    try:
        return ImageFont.truetype(f"DejaVu{'Serif' if serif else 'Sans'}{'-Bold' if bold else ''}.ttf", size)  # in the container
    except OSError:
        return ImageFont.truetype(f"{'times' if serif else 'arial'}{'bd' if bold else ''}.ttf", size)  # for tests on Windows


def width_of(text, font):
    # mode "1" glyphs are wider than the smoothed ones getlength measures by default
    return font.getlength(text, mode="1")


def wrap(text, font, width):
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}" if line else word
            if width_of(candidate, font) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
            line = ""
            for char in word:  # break a word that is wider than the screen
                if line and width_of(line + char, font) > width:
                    lines.append(line)
                    line = ""
                line += char
        lines.append(line)
    return lines


@lru_cache(maxsize=500)  # a long text takes a while, and each save checks every text again
def fit(message, size, screen):
    """(font size, lines, line height, True if it fits): the largest font up to "size" that fits the screen."""
    room, bottom = screen[0] - 40, screen[1] - FOOTER

    def attempt(points):
        lines, line_height = wrap(message, load_font(points), room), points * 5 // 4
        return points, tuple(lines), line_height, len(lines) * line_height <= bottom - 10

    largest = SIZES[size]
    if screen == PORTRAIT:  # rather a smaller font than a broken word, unless the word is very long
        def whole_words(points):
            return all(width_of(word, load_font(points)) <= room for word in message.split())
        largest = next((points for points in range(largest, 23, -2) if whole_words(points)), largest)
    best = attempt(largest)
    if best[3]:
        return best
    best, low, high = attempt(MIN_FONT), MIN_FONT, largest
    while best[3] and high - low > 1:
        middle = attempt((low + high) // 2)
        if middle[3]:
            best, low = middle, middle[0]
        else:
            high = middle[0]
    return best


def layout(message, size, screen):
    points, lines, line_height, fits = fit(message, size, screen)
    return load_font(points), lines, line_height, fits


def fetch_json(url):
    with urlopen(url, timeout=10) as answer:
        return json.load(answer)


def parse_forecast(data):
    """Keep what the slide shows. Raises if the answer has another shape."""
    now, daily, hourly = data["current"], data["daily"], data["hourly"]
    days = zip(daily["time"], daily["weather_code"], daily["temperature_2m_max"], daily["temperature_2m_min"],
               daily["precipitation_probability_max"], daily["sunrise"], daily["sunset"], strict=True)
    hours = zip(hourly["time"], hourly["temperature_2m"], hourly["precipitation_probability"],
                hourly["weather_code"], hourly["is_day"], strict=True)
    return {"time": now["time"], "offset": int(data["utc_offset_seconds"]), "now": now["temperature_2m"],
            "code": now["weather_code"], "feels": now["apparent_temperature"], "wind": now["wind_speed_10m"],
            "is_day": now["is_day"], "days": [list(day) for day in days], "hours": [list(hour) for hour in hours]}


def fetch_forecast(lat, lon):
    query = urlencode({
        "latitude": lat, "longitude": lon,
        "current": "temperature_2m,weather_code,apparent_temperature,wind_speed_10m,is_day",
        "hourly": "temperature_2m,precipitation_probability,weather_code,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        "timezone": "auto", "forecast_days": 5})
    return parse_forecast(fetch_json(f"https://api.open-meteo.com/v1/forecast?{query}"))


# what a failed request or an unexpected answer can raise
WEATHER_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, HTTPException)


def stored_forecast(settings):
    """The forecast, or None if there is none or an older version of this program stored it."""
    forecast = json.loads(settings["forecast"]) if settings["forecast"] else {}
    return forecast if "hours" in forecast else None


def shows(slide, kind):
    """True for the full page and for a slide with such a block."""
    return slide["type"] == kind or any(item["kind"] == kind for item in slide.get("items", []))


def refresh_weather():
    """Fetch a new forecast if the stored one is old. On failure the old one stays."""
    with weather_lock:
        settings = load()
        if not any(shows(slide, "weather") and not slide["hidden"] for slide in document()["slides"]):
            return
        if stored_forecast(settings) and time.time() - float(settings["fetched"]) < WEATHER_MAX_AGE:
            return
        try:
            forecast = fetch_forecast(settings["lat"], settings["lon"])
        except WEATHER_ERRORS as error:
            print(f"weather: {error!r}", flush=True)
            return
        store(forecast=json.dumps(forecast), fetched=str(time.time()))


def find_stops(data):
    """Stops for a name, best match first."""
    name = clean(data["name"], 80, "The stop name")
    query = urlencode({"outputFormat": "rapidJSON", "locationServerActive": 1, "type_sf": "stop", "name_sf": name})
    try:
        found = [place for place in fetch_json(f"{VVS}XML_STOPFINDER_REQUEST?{query}").get("locations") or []
                 if place.get("type") == "stop" and re.fullmatch(r"[A-Za-z0-9:_.-]{1,60}", str(place.get("id")))]
        found.sort(key=lambda place: (not place.get("isBest"), -(place.get("matchQuality") or 0)))
        stops = [{"id": place["id"], "name": " ".join(place["name"].split())[:100],
                  "short": " ".join((place.get("disassembledName") or place["name"]).split())[:100]}
                 for place in found[:10]]
    except (*WEATHER_ERRORS, AttributeError) as error:
        print(f"stops: {type(error).__name__}", flush=True)  # no address: it holds the name of the stop
        raise Refused("VVS did not answer. Try again later.") from None
    if not stops:
        raise Refused("No stop was found.")
    return {"stops": stops}


def parse_departures(data):
    """[planned time, expected time, line, direction, track] of each U-Bahn. Raises if the answer has another shape."""
    events = data.get("stopEvents")
    if events is None:
        if any(message.get("type") == "error" for message in data.get("systemMessages") or []):
            raise ValueError("VVS reports an error")
        events = []

    def seconds(text):
        moment = datetime.fromisoformat(text)
        return int((moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp())

    departures = []
    for event in events:
        ride = event["transportation"]
        names = " ".join(str(ride.get(key) or "") for key in ("number", "disassembledName", "name"))
        line = re.search(r"\bU\d{1,3}[A-Z]?\b", names)  # buses and trains have other names
        cancelled = event.get("isCancelled") or "CANCELLED" in str(event.get("realtimeStatus"))
        to = " ".join(str((ride.get("destination") or {}).get("name") or "").split())[:100]
        if line and to and not cancelled:
            planned = seconds(event["departureTimePlanned"])
            expected = event.get("departureTimeEstimated")
            place = event.get("location") or {}
            track = (place.get("properties") or {}).get("platform") or place.get("disassembledName") or ""
            departures.append([planned, seconds(expected) if expected else planned, line[0], to, str(track)[:40]])
    return sorted(departures, key=lambda departure: departure[1])


def stored_board(stop):
    """(time of the answer, departures). The time is 0 if VVS never answered for this stop."""
    with closing(connect()) as db:
        row = db.execute("SELECT fetched, data FROM boards WHERE stop = ?", (stop,)).fetchone()
    if not row:
        return 0, []
    return row[0], [[*departure, ""][:5] for departure in json.loads(row[1])]  # older answers have no track


def refresh_board(stop, age=VVS_FRESH):
    """Ask VVS for the departures if the stored ones are older than "age". On failure the old ones stay."""
    with board_locks.setdefault(stop, threading.Lock()):
        if time.time() - stored_board(stop)[0] < age or time.time() - board_tried.get(stop, 0) < VVS_PAUSE:
            return
        query = urlencode({
            "outputFormat": "rapidJSON", "locationServerActive": 1, "stateless": 1, "mode": "direct",
            "type_dm": "any", "name_dm": stop, "useRealtime": 1, "limit": MAX_DEPARTURES,
            # 2 underground, 3 city rail, 4 tram: otherwise buses fill the answer
            "includedMeans": "checkbox", "inclMOT_2": 1, "inclMOT_3": 1, "inclMOT_4": 1})
        try:
            departures = parse_departures(fetch_json(f"{VVS}XML_DM_REQUEST?{query}"))
        except (*WEATHER_ERRORS, AttributeError) as error:
            board_tried[stop] = time.time()
            print(f"departures: {type(error).__name__}", flush=True)  # no address: it holds the stop
            return
        with closing(connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO boards VALUES (?, ?, ?)", (stop, time.time(), json.dumps(departures)))
            tracks = {track for *_, track in departures if track}
            if tracks:  # only once: a later answer can lack a track, and the headings must stay right
                first = min(tracks, key=lambda track: (len(track), track))
                db.execute("INSERT OR IGNORE INTO tracks VALUES (?, ?)", (stop, first))


def stops_of(slide):
    """The stops of a departures page, or of the train blocks on a free slide."""
    looks = [slide["look"]] if slide["type"] == "departures" else [
        item["look"] for item in slide.get("items", []) if item["kind"] == "trains"]
    return {look["stop"]["id"] for look in looks if look["stop"]}


def refresh_bitcoin():
    """Ask for the prices if the stored ones are not fresh. On failure the old ones stay."""
    with board_locks.setdefault("bitcoin", threading.Lock()):
        if (time.time() - float(load()["bitcoin_at"]) < BITCOIN_FRESH
                or time.time() - board_tried.get("bitcoin", 0) < VVS_PAUSE):
            return
        try:
            # some servers refuse the name that Python sends
            rates = fetch_json(Request(BITCOIN, headers={"User-Agent": "price-reader/1.0"}))["data"]["rates"]
            prices = {currency: round(float(rates[currency])) for currency in ("EUR", "USD")}
            if min(prices.values()) <= 0:
                raise ValueError("no price")
        except (*WEATHER_ERRORS, OverflowError) as error:
            board_tried["bitcoin"] = time.time()
            print(f"bitcoin: {error!r}", flush=True)
            return
        store(bitcoin=json.dumps(prices), bitcoin_at=str(time.time()))


def get_ready(slide):
    """Get new departures and prices for a slide that is about to be shown, but never let the device wait too long."""
    workers = [threading.Thread(target=refresh_board, args=(stop,), daemon=True) for stop in stops_of(slide)]
    if shows(slide, "bitcoin"):
        workers.append(threading.Thread(target=refresh_bitcoin, daemon=True))
    for worker in workers:
        worker.start()
    end = time.monotonic() + VVS_WAIT
    for worker in workers:
        worker.join(max(0, end - time.monotonic()))  # a late answer is stored for the next time


def refresh_boards():
    """Keep spare departures for when VVS does not answer, and forget the stops that no slide uses."""
    slides = document()["slides"]
    used = {stop for slide in slides for stop in stops_of(slide)}
    with closing(connect()) as db, db:
        for stop, in db.execute("SELECT stop FROM boards WHERE fetched < ?", (time.time() - 3600,)).fetchall():
            if stop not in used:
                db.execute("DELETE FROM boards WHERE stop = ?", (stop,))
                db.execute("DELETE FROM tracks WHERE stop = ?", (stop,))
    for stop in {stop for slide in slides if not slide["hidden"] for stop in stops_of(slide)}:
        refresh_board(stop, VVS_SPARE_AGE)


def fetch_text(url):
    # some calendar servers refuse the name that Python sends
    with urlopen(Request(url, headers={"User-Agent": "calendar-reader/1.0"}), timeout=10) as answer:
        data = answer.read(MAX_CALENDAR + 1)
    if len(data) > MAX_CALENDAR:
        raise ValueError("too large")
    return data.decode("utf-8-sig", "replace")


def calendar_events(text):
    today = date.today()
    return json.dumps(ical.read_events(text, today - timedelta(days=1), today + timedelta(days=CALENDAR_DAYS)))


def add_calendar(data):
    """Store a calendar by its link, or the text of a file. New waste dates replace the old ones."""
    kind, url = one_of(data["kind"], CALENDAR_AGE), ""
    name = clean(data["name"], 30, "The name") if kind == "calendar" else "Waste collection"
    if "text" in data:
        text = plain(data["text"], MAX_BODY, "The file")
    else:
        url = re.sub(r"^webcals?://", "https://", plain(data["url"], 2000, "The link").strip(), flags=re.I)
        if not re.fullmatch(r"https://[!-~]+", url, re.I):
            raise Refused("The link must start with https:// or webcal://.")
        try:
            text = fetch_text(url)
        except (OSError, ValueError, HTTPException) as error:
            print(f"calendar: {type(error).__name__}", flush=True)  # no address: it is a secret
            raise Refused("The link did not answer. Check it and try again.") from None
    try:
        events = calendar_events(text)
    except ValueError:
        raise Refused("This is not a calendar in the iCal format.") from None
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if kind == "waste":
            db.execute("DELETE FROM calendars WHERE kind = 'waste'")
        elif db.execute("SELECT count(*) FROM calendars").fetchone()[0] >= MAX_CALENDARS:
            raise Refused(f"You can add up to {MAX_CALENDARS} calendars.")
        db.execute("INSERT INTO calendars (kind, name, url, fetched, failed, events) VALUES (?, ?, ?, ?, 0, ?)",
                   (kind, name, url, time.time(), events))
    return {"calendars": list_calendars()}


def remove_calendar(data):
    with closing(connect()) as db, db:
        db.execute("DELETE FROM calendars WHERE id = ?", (whole(data["id"], 1, MAX_ID),))
    return {"calendars": list_calendars()}


def stored_calendars(kind):
    with closing(connect()) as db:
        rows = db.execute("SELECT id, name, url != '', fetched, failed, events FROM calendars WHERE kind = ? ORDER BY id",
                          (kind,)).fetchall()
    fields = ("id", "name", "link", "fetched", "failed", "events")
    return [dict(zip(fields, row)) | {"events": json.loads(row[-1])} for row in rows]


def list_calendars():
    """What the page may know: never the link."""
    today = date.today().isoformat()
    return [{"id": entry["id"], "kind": kind, "name": entry["name"], "link": bool(entry["link"]),
             "fetched": datetime.fromtimestamp(entry["fetched"]).strftime("%d.%m.%Y %H:%M"), "failed": bool(entry["failed"]),
             "last": max((event[0][:10] for event in entry["events"]), default=""),
             "bins": sorted({title for start, _, _, title in entry["events"] if start[:10] >= today}) if kind == "waste" else []}
            for kind in CALENDAR_AGE for entry in stored_calendars(kind)]


def shopping_list():
    """What is still to buy, oldest first, and what was bought in the last days, newest first."""
    with closing(connect()) as db:
        rows = db.execute("SELECT id, name, bought FROM shopping WHERE bought IS NULL OR bought > ?"
                          " ORDER BY bought DESC, id", (time.time() - BOUGHT_AGE,)).fetchall()
    things = [({"id": number, "name": name}, bought) for number, name, bought in rows]
    return {"items": [thing for thing, bought in things if bought is None],
            "bought": [thing for thing, bought in things if bought is not None]}


def add_things(names):
    """Put all of the names on the list, or none. Returns those that were not on it yet."""
    names = [clean(name, MAX_THING, "The item") for name in names]
    names = [name[0].upper() + name[1:] for name in names]
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM shopping WHERE bought <= ?", (time.time() - BOUGHT_AGE,))
        known = {name.casefold(): (number, bought)
                 for number, name, bought in db.execute("SELECT id, name, bought FROM shopping ORDER BY bought IS NULL")}
        new = {}
        for name in names:
            number, bought = known.get(name.casefold(), (None, 0))
            if bought is not None:  # new, or bought before
                new.setdefault(name.casefold(), name)
                db.execute("DELETE FROM shopping WHERE id = ?", (number,))
        db.executemany("INSERT INTO shopping (name) VALUES (?)", [(name,) for name in new.values()])
        if new:
            check_room(db)
    return list(new.values())


def add_thing(data):
    """One item from the page, exactly as it was typed."""
    add_things([data["name"]])
    return shopping_list()


def check_room(db):
    """Called after a change and before the commit, so a refusal undoes the change."""
    if db.execute("SELECT count(*) FROM shopping WHERE bought IS NULL").fetchone()[0] > MAX_SHOPPING:
        raise Refused(f"The list is full. It holds up to {MAX_SHOPPING} items.")


def tick_thing(data):
    bought = time.time() if data["bought"] is True else None
    with closing(connect()) as db, db:
        db.execute("UPDATE shopping SET bought = ? WHERE id = ?", (bought, whole(data["id"], 1, MAX_ID)))
        if not bought:
            check_room(db)
    return shopping_list()


def say_things(data):
    """Items in one spoken sentence, from the iPhone shortcut. Returns the sentence that Siri says."""
    try:
        spoken = plain(data["text"], MAX_MESSAGE, "The text").strip().rstrip(".!")
        # a comma inside a number stays: "1,5 Liter Milch"
        names = re.split(r"(?:[;\n]|,(?!\d))\s*(?:(?:and|und)\s)?|\s(?:and|und|&)\s", spoken, flags=re.IGNORECASE)
        names = [name for name in names if name.strip().lower() not in ("", "and", "und")]
        if not names:
            raise Refused("I did not hear an item.")
        new = add_things(names)
    except Refused as error:
        return f"Nothing was added. {error}"
    count = len(shopping_list()["items"])
    if not new:
        return f"Already on the list. {count} to buy."
    return f"Added {', '.join(new)}. {count} to buy."


def refresh_calendars():
    """Read the calendars again that have a link. On failure the old events stay."""
    with closing(connect()) as db:
        rows = db.execute("SELECT id, kind, url, fetched FROM calendars WHERE url != ''").fetchall()
    for number, kind, url, fetched in rows:
        if time.time() - fetched < CALENDAR_AGE[kind]:
            continue
        try:
            events = calendar_events(fetch_text(url))
        except (OSError, ValueError, HTTPException) as error:
            print(f"calendar: {type(error).__name__}", flush=True)  # no address: it is a secret
            with closing(connect()) as db, db:
                db.execute("UPDATE calendars SET failed = 1 WHERE id = ?", (number,))
            continue
        with closing(connect()) as db, db:
            db.execute("UPDATE calendars SET fetched = ?, failed = 0, events = ? WHERE id = ?", (time.time(), events, number))


def background_work():
    # in the background, so the device never waits for the internet
    while True:
        for job in (refresh_weather, refresh_boards, refresh_calendars, remove_unused_pictures):
            try:
                job()
            except Exception as error:  # the thread must survive, for example a locked database
                print(f"{job.__name__}: {error!r}", flush=True)
        weather_wanted.wait(5 * 60)
        weather_wanted.clear()


def set_city(data):
    """Look up a city and its forecast. Stores all of it, or nothing."""
    city = clean(data["city"], 80, "The city")
    try:
        with weather_lock:
            query = urlencode({"name": city, "count": 1, "language": "de"})
            found = fetch_json(f"https://geocoding-api.open-meteo.com/v1/search?{query}").get("results")
            if not found:
                raise Refused("The city was not found.")
            found = found[0]
            lat, lon = float(found["latitude"]), float(found["longitude"])
            forecast = fetch_forecast(lat, lon)
            place = dict.fromkeys(found.get(key) for key in ("name", "admin1", "country"))
            store(city=str(found["name"]), place=", ".join(part for part in place if part), lat=str(lat),
                  lon=str(lon), forecast=json.dumps(forecast), fetched=str(time.time()))
    except Refused:
        raise
    except WEATHER_ERRORS as error:
        print(f"city: {error!r}", flush=True)
        raise Refused("The weather service did not answer. Try again later.") from None
    settings = load()
    return {"city": settings["city"], "place": settings["place"]}


def upcoming(forecast, today):
    return [day for day in forecast["days"] if day[0] >= today]


def percent(value):
    return "?" if value is None else f"{round(value)}%"


def degrees(value):
    return "?" if value is None else f"{round(value)}°"


def language(look):
    """A function that puts a text of the server into the language of this slide or block."""
    german = look.get("lang") == "de"  # one from before the choice has no "lang"
    return lambda text: GERMAN.get(text, text) if german else text


def short_day(day, t):
    english = day.strftime("%A")
    name = english[:3] if t(english) == english else t(english)[:2]
    return f"{name} {day:%d.%m.}"


def condition(code):
    return WEATHER_CODES.get(code, "Unknown")


def fitted(text, size, width, bold=False):
    """The largest font up to "size" that keeps the text inside "width"."""
    font = load_font(size, bold)
    while size > 12 and font.getlength(text, mode="1") > width:
        size -= 2
        font = load_font(size, bold)
    return font


def icon_kind(code, is_day=1):
    if code in (0, 1):
        return "sun" if is_day else "moon"
    if code == 2:
        return "part" if is_day else "part-night"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code is None or code < 51:
        return "cloud"
    return "storm" if code >= 95 else "rain"


def icon_mask(kind, size):
    """The black dots of a weather icon. Drawn 4 times too large, so the curves are smooth."""
    side = round(size * 1.2)
    big = Image.new("L", (side * 4, side * 4), 0)
    draw = ImageDraw.Draw(big)
    s, middle, pen = size * 4, side * 2, max(8, round(size * 4 / 22))

    def disc(x, y, radius, fill):
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)

    def line(x1, y1, x2, y2, width):
        draw.line((x1, y1, x2, y2), fill=255, width=round(width))
        for x, y in ((x1, y1), (x2, y2)):
            disc(x, y, width / 2, 255)

    def sun(x, y, radius):
        for step in range(8):
            across, down = math.cos(step * math.pi / 4) * radius, math.sin(step * math.pi / 4) * radius
            line(x + across * 1.4, y + down * 1.4, x + across * 1.85, y + down * 1.85, pen * 1.3)
        disc(x, y, radius, 255)
        disc(x, y, radius - pen, 0)

    def moon(x, y, radius):
        disc(x, y, radius, 255)
        disc(x + radius * 0.47, y - radius * 0.27, radius * 0.87, 0)

    def cloud(x, y, z):
        for edge, fill in ((0, 255), (-pen, 0)):
            for a, b, radius in ((-0.27, 0.08, 0.17), (-0.02, -0.08, 0.26), (0.27, 0.06, 0.19)):
                disc(x + a * z, y + b * z, radius * z + edge, fill)
            draw.rectangle((x - 0.27 * z, y, x + 0.27 * z, y + 0.25 * z + edge), fill=fill)

    if kind == "sun":
        sun(middle, middle, s * 0.25)
    elif kind == "moon":
        moon(middle, middle, s * 0.3)
    elif kind in ("part", "part-night"):
        (sun if kind == "part" else moon)(middle + s * 0.16, middle - s * 0.14, s * 0.19)
        cloud(middle - s * 0.06, middle + s * 0.12, s * 0.8)
    elif kind == "cloud":
        cloud(middle, middle, s * 0.95)
    else:
        cloud(middle, middle - s * 0.12, s * 0.88)
        low = middle + s * 0.27
        if kind == "storm":
            bolt = ((0.04, -0.1), (-0.13, 0.1), (-0.01, 0.1), (-0.06, 0.26), (0.13, 0.04), (0.01, 0.04), (0.1, -0.1))
            draw.polygon([(middle + a * s, low + b * s) for a, b in bolt], fill=255)
        elif kind == "fog":
            for down in (0, 0.12):
                line(middle - 0.28 * s, low + down * s, middle + 0.28 * s, low + down * s, pen * 1.2)
        else:
            for a in (-0.22, 0, 0.22):
                if kind == "rain":
                    line(middle + (a + 0.04) * s, low - s * 0.05, middle + (a - 0.04) * s, low + s * 0.13, pen * 1.4)
                else:
                    disc(middle + a * s, low + (0 if a else s * 0.1), max(8, s * 0.04), 255)
    return big.resize((side, side), Image.Resampling.LANCZOS).point(lambda value: 255 if value > 127 else 0, "1")


def weather_now(settings):
    """(forecast, time in the city, days from today on). There are no days without a usable forecast."""
    forecast = stored_forecast(settings)
    if not forecast or time.time() - float(settings["fetched"]) >= WEATHER_EXPIRED:
        return forecast, None, []
    now = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=forecast["offset"])
    return forecast, now, upcoming(forecast, now.date().isoformat())


def wind_speed(forecast):
    return "?" if forecast["wind"] is None else f"{round(forecast['wind'])} km/h"


def draw_weather(image, draw, settings, look):
    portrait = image.size == PORTRAIT
    middle, full, t = image.width // 2, image.width - 32, language(look)

    def write(x, y, text, size, anchor="mm", width=full - 8):
        draw.text((x, y), text, font=fitted(text, size, width), fill=0, anchor=anchor)

    def icon(kind, x, y, size):
        mask = icon_mask(kind, size)
        image.paste(0, (round(x - mask.width / 2), round(y - mask.height / 2)), mask)

    def rule(x, y, width, height=1):
        draw.rectangle((x, y, x + width - 1, y + height - 1), fill=0)

    forecast, now, days = weather_now(settings)
    if not days:
        write(middle, 40, settings["city"], 48)
        write(middle, 220, t("No weather data"), 48)
        return
    city = settings["city"]
    if time.time() - float(settings["fetched"]) > WEATHER_LATE:
        city += f" ({t('as of')} {forecast['time'][11:16]})"
    today = days[0]
    values = {"feels": (t("Feels like"), degrees(forecast["feels"])),
              "rain": (t("Rain"), percent(today[4])),
              "wind": (t("Wind"), wind_speed(forecast)),
              "sun": (t("Sun"), f"{(today[5] or '')[11:16] or '?'} – {(today[6] or '')[11:16] or '?'}")}
    facts = [(t("Today"), f"{degrees(today[2])} / {degrees(today[3])}")]
    facts += [values[name] for name in WEATHER_FACTS if name in look["show"]]
    kind = icon_kind(forecast["code"], forecast["is_day"])

    def fact_rows(top, height):
        for number, (name, value) in enumerate(facts):
            y = top + round((number + 0.5) * height)
            write(16, y, name, 26, "lm", 170)
            write(464, y, value, 26, "rm", 260)

    def head():
        if portrait:
            icon(kind, 95, 88, 150)
            write(190, 78, degrees(forecast["now"]), 110, "lm", 274)
            write(190, 150, t(condition(forecast["code"])), 26, "lm", 274)
            write(16, 188, city, 26, "lm", 448)
            rule(16, 210, 448)
            fact_rows(216, 170 / len(facts))
            rule(16, 392, 448)
            return
        icon(kind, 80, 80, 138)
        write(172, 74, degrees(forecast["now"]), 100, "lm", 290)
        write(172, 140, t(condition(forecast["code"])), 24, "lm", 285)
        write(16, 174, city, 24, "lm", 440)
        for number, (name, value) in enumerate(facts):
            y = 20 + number * 33 + (5 - len(facts)) * 14
            write(470, y, name, 24, "lm", 140)
            write(784, y, value, 24, "rm", 170)
            if number:
                rule(470, y - 17, 314)

    def chart(top, bottom, icons):
        """Temperature line and rain bars for the next 24 hours."""
        step, wide, every = (17.4, 14, 4) if portrait else (31.3, 22, 3)
        start = now.strftime("%Y-%m-%dT%H:00")
        hours = [hour for hour in forecast["hours"] if hour[0] >= start][:24]
        known = [hour[1] for hour in hours if hour[1] is not None]
        if not known:
            return write(middle, (top + bottom) // 2, t("No hourly data"), 24)
        base, bar = bottom - 24, (bottom - top) * 0.38
        high, low = top + (88 if icons else 30), base - bar - 8
        span = max(known) - min(known) or 1

        def spot(number, value):
            return 40 + number * step, low - (value - min(known)) / span * (low - high)

        for number, hour in enumerate(hours):
            height = round((hour[2] or 0) / 100 * bar)
            for x in range(0, wide, 4) if height else ():
                rule(round(40 + number * step) - wide // 2 + x, base - height, 2, height)
        rule(16, base, full)
        points = [spot(number, hour[1]) for number, hour in enumerate(hours) if hour[1] is not None]
        draw.line(points, fill=0, width=4, joint="curve")
        for number, hour in list(enumerate(hours))[::every]:
            x = 40 + number * step
            write(x, bottom - 10, hour[0][11:16], 20)
            if hour[1] is not None:
                near = [spot(n, hours[n][1])[1] for n in (number - 1, number, number + 1)
                        if 0 <= n < len(hours) and hours[n][1] is not None]
                write(x, min(near) - 19, degrees(hour[1]), 24)  # clear of a steep line
            if icons:
                icon(icon_kind(hour[3], hour[4]), x, top + 28, 60)
        write(image.width - 16, bottom - 10, t("Rain"), 16, "rm")

    if look["view"] == "simple" and portrait:
        write(240, 34, city, 32)
        icon(kind, 240, 205, 290)
        write(240, 425, degrees(forecast["now"]), 190)
        write(240, 550, t(condition(forecast["code"])), 40)
        rule(16, 594, 448)
        fact_rows(600, min(50, 174 / len(facts)))
        return
    if look["view"] == "simple":
        write(400, 30, city, 32)
        icon(kind, 215, 185, 290)
        write(385, 165, degrees(forecast["now"]), 190, "lm", 400)
        write(400, 324, t(condition(forecast["code"])), 40)
        rule(16, 356, 768)
        width = 768 / len(facts)
        for number, (name, value) in enumerate(facts):
            write(16 + width * (number + 0.5), 384, name, 20, width=width - 12)
            write(16 + width * (number + 0.5), 420, value, 30, width=width - 12)
        return
    head()
    if portrait:
        if look["view"] == "hours":
            chart(400, 778, True)
            return
        chart(398, 570, False)
        for number, day in enumerate(days[1:4]):
            y = 610 + number * 66
            rule(16, y - 33, 448)
            write(16, y, short_day(date.fromisoformat(day[0]), t), 24, "lm", 150)
            icon(icon_kind(day[1]), 200, y, 62)
            write(250, y - 13, f"{degrees(day[2])} / {degrees(day[3])}", 28, "lm", 214)
            write(250, y + 17, f"{t('Rain')} {percent(day[4])}", 20, "lm", 214)
        return
    rule(16, 194, 768)
    if look["view"] == "hours":
        chart(202, 458, True)
        return
    chart(200, 352, False)
    rule(16, 360, 768)
    for number, day in enumerate(days[1:4]):
        x = 16 + number * 260
        if number:
            rule(x - 6, 367, 1, 92)
        write(x + 4, 381, short_day(date.fromisoformat(day[0]), t), 24, "lm", 240)
        icon(icon_kind(day[1]), x + 45, 427, 72)
        write(x + 92, 415, f"{degrees(day[2])} / {degrees(day[3])}", 30, "lm", 155)
        write(x + 92, 447, f"{t('Rain')} {percent(day[4])}", 20, "lm", 155)


def days_left(days, t):
    return t({0: "today", 1: "tomorrow"}.get(days, "in {} days")).format(days)


def cell(test, column, kids, t):
    if column == "date":
        return short_day(date.fromisoformat(test["date"]), t)
    if column == "days":
        return days_left((date.fromisoformat(test["date"]) - date.today()).days, t)
    return kids[test["kid"]] if column == "kid" else test[column]


def between(value, low, high):
    return max(low, min(high, value))


def moves_of(look, screen):
    return look["moves"]["portrait" if screen == PORTRAIT else "landscape"]


def title_lines(look, screen):
    """(font, lines, line height) of the title. A long title gets smaller, then it gets more lines."""
    room = screen[0] - 2 * EDGE
    points = next((points for points in range(36, 23, -2) if width_of(look["title"], load_font(points)) <= room), 24)
    font = load_font(points)
    return font, wrap(look["title"], font, room) if look["title"] else [], points * 5 // 4


def place_tests(kids, tests, look, screen=LANDSCAPE, lines=1):
    """Fit the soonest tests on the slide: ([(kid number or "all", tests, x, y, move)], number left out, end, move of all).

    A move is what is left of the wanted one after the limits of the slide."""
    row, header = row_height(look, screen, lines), look["style"] == "table"
    merged = "kid" in look["cols"]  # then all kids share one list
    across = 2 if narrow(look, screen) else 1
    moves, limit = moves_of(look, screen), screen[1] - FOOTER
    _, title, line_height = title_lines(look, screen)
    # there is always room for one test and the "+ more" line
    lowest = limit - (0 if merged else NAME_HEIGHT) - (header + 2) * row
    farthest = screen[0] - EDGE - KID_WIDTH
    right, down = moves.get("all", (0, 0))
    right = between(right, 4 - EDGE, farthest - EDGE - 392 * (across - 1))
    usual = TOP + (len(title) * line_height + 8 if title else 0)
    top = between(usual + down, 4, lowest)
    shared = (right, top - usual)
    kept = list(tests)
    while True:
        groups = [("all", kept)] if merged else [
            (kid["id"], [test for test in kept if test["kid"] == kid["id"]]) for kid in kids]
        groups = [group for group in groups if group[1]]
        placed, y, end, full = [], top, top, []
        more = len(tests) - len(kept)
        for first in range(0, len(groups), across):
            if first:
                y += KID_GAPS[look["gap"]]
            pair = groups[first:first + across]
            heights = [(0 if merged else NAME_HEIGHT) + (header + len(theirs)) * row for _, theirs in pair]
            for number, (key, theirs) in enumerate(pair):
                own = (0, 0) if merged else moves.get(str(key), (0, 0))
                own_y = between(y + own[1], 4, lowest) if own[1] else y
                x = EDGE + 392 * number + right
                own_x = between(x + own[0], 4, farthest)
                placed.append((key, theirs, own_x, own_y, shared if merged else (own_x - x, own_y - y)))
                end = max(end, own_y + heights[number])
                if own[1] and own_y + heights[number] + (row if more else 0) > limit:
                    full += theirs
            y += max(heights)  # a kid that is moved keeps its place in the order, so the others stay
        if end + (row if more else 0) <= limit:
            return placed, more, end, shared
        # a kid that was moved too low loses its own latest test, not one of another kid
        kept.remove(full[-1] if full else kept[-1])


def row_height(look, screen=LANDSCAPE, lines=1):
    """Height of one test. In portrait it can have two lines."""
    return ROW_HEIGHTS[look["rows"]] - (2 if narrow(look, screen) else 0) + (lines - 1) * LINE_HEIGHT


def narrow(look, screen):
    """Two kids side by side. Portrait has no room for that."""
    return look["side"] and "kid" not in look["cols"] and screen == LANDSCAPE


def column_widths(wanted, columns, total):
    """Take space from the long texts first, so that dates stay readable."""
    widths = list(wanted)
    while sum(widths) > total:
        flexible = [n for n, column in enumerate(columns) if column in ("subject", "note", "kid") and widths[n] > 56]
        widest = max(flexible or range(len(widths)), key=lambda n: widths[n])
        widths[widest] -= 1
    return widths


def shortened(text, font, width):
    if font.getlength(text, mode="1") <= width:
        return text
    while text and font.getlength(text + "…", mode="1") > width:
        text = text[:-1]
    return text + "…"


def draw_tests(draw, kids, tests, look, screen):
    """Returns what the page needs to move the parts: {"title", "all" or kid number: (box, place)}."""
    look, tests, parts = TESTS_LOOK | look, upcoming_tests(tests), {}
    moves, t = moves_of(look, screen), language(look)
    title_font, title, line_height = title_lines(look, screen)
    if title:
        width, height = math.ceil(max(width_of(line, title_font) for line in title)), len(title) * line_height
        right, down = moves.get("title", (0, 0))
        x = between(EDGE + right, 4, max(EDGE, screen[0] - EDGE - width))
        y = between(TOP + down, 4, screen[1] - FOOTER - height)
        for number, line in enumerate(title):
            draw.text((x, y + (number + 0.5) * line_height), line, font=title_font, fill=0, anchor="lm")
        parts["title"] = (x, y, width, height), (x - EDGE, y - TOP)
    if not tests:
        text = t("No upcoming tests")
        draw.text((screen[0] // 2, 220), text, font=fitted(text, 48, screen[0] - 32), fill=0, anchor="mm")
        return parts
    table, total, font = look["style"] == "table", screen[0] - 2 * EDGE, load_font(24)
    if narrow(look, screen):
        total, font = 376, load_font(20)
    names, pad = {kid["id"]: kid["name"] for kid in kids}, 8

    def wanted(column):
        texts = [cell(test, column, names, t) for test in tests] + ([t(COLUMNS[column])] if table else [])
        return math.ceil(max(width_of(text, font) for text in texts)) + 2 * pad + (0 if table else 8)

    lines = [look["cols"]]
    if screen == PORTRAIT and sum(map(wanted, look["cols"])) > total:  # day on one line, the long texts below it
        short = [column for column in look["cols"] if column in ("date", "days")]
        lines = [line for line in (short, [column for column in look["cols"] if column not in short]) if line]
    wishes = [[wanted(column) for column in line] for line in lines]

    def share(total):
        widths = [column_widths(wish, line, total) for wish, line in zip(wishes, lines)]
        if len(lines) == 2 and min(map(len, lines)) > 1:  # the second columns start at the same place
            start = max(line[0] for line in widths)
            for line in widths:
                line[1] = min(line[1], total - start - sum(line[2:]))
                line[0] = start
        if table:
            for line in widths:
                line[-1] += total - sum(line)
        return widths

    placed, more, end, shared = place_tests(kids, tests, look, screen, len(lines))
    row = row_height(look, screen, len(lines))
    first = row_height(look, screen) // 2 + 1  # middle of the first line

    def write(x, y, text, font, width):
        draw.text((x, y), shortened(text, font, width), font=font, fill=0, anchor="lm")

    parts["all"] = None, shared
    for key, theirs, left, y, move in placed:
        width_here, start = min(total, screen[0] - EDGE - left), y  # narrower when it is moved to the right
        widths, right = share(width_here), left + width_here - 1
        if key != "all":
            write(left, y + 17, names[key], load_font(30), width_here)
            y += NAME_HEIGHT
            if not table:
                draw.line((left, y - 3, right, y - 3), fill=0)
        top = y
        for test in ([None] if table else []) + theirs:  # None is the header
            for number, line in enumerate(lines):
                x = left
                for column, width in zip(line, widths[number]):
                    text = cell(test, column, names, t) if test else t(COLUMNS[column])
                    write(x + pad, y + first + number * LINE_HEIGHT, text, font, width - 2 * pad + 2)
                    x += width
            y += row
            if table:
                draw.line((left, y, right, y), fill=0)
        if table:
            draw.line((left, top, right, top), fill=0)
            inner = [left + sum(widths[0][:number]) for number in range(1, len(widths[0]))] if len(lines) == 1 else []
            for x in [left, *inner, right]:
                draw.line((x, top, x, y), fill=0)
        parts[str(key)] = (left, start, width_here, y - start), move
    if more:
        write(min(left for _, _, left, *_ in placed) + 8, end + first, t("+{} more").format(more), font, KID_WIDTH - 8)
    return parts


def line_order(line):
    return int(re.search(r"\d+", line)[0]), line


def directions(departures, first):
    """Every line and direction of the stop with its side of the track, for the page."""
    sides = {}
    for _, _, line, to, track in departures:
        sides.setdefault((line, to), side_of(track, first))
    return sorted(((line, to, side) for (line, to), side in sides.items()),
                  key=lambda entry: (line_order(entry[0]), entry[1]))


def first_track(stop):
    with closing(connect()) as db:
        row = db.execute("SELECT first FROM tracks WHERE stop = ?", (stop,)).fetchone()
    return row[0] if row else ""


def side_of(track, first):
    """1 or 2. A train without a track is on side 1. The person can change it on the page."""
    return 1 if track in ("", first) else 2


def clock(planned, expected):
    late = round((expected - planned) / 60)
    return datetime.fromtimestamp(planned).strftime("%H:%M"), f"{late:+d}" if late else ""


def as_of(fetched, t):
    moment = datetime.fromtimestamp(fetched)
    return f"{t('as of')} " + moment.strftime("%H:%M" if time.time() - fetched < 12 * 3600 else "%d.%m. %H:%M")


def wanted_departures(look):
    """(time of the answer, [(planned, expected, line, text, side the person chose, track)])"""
    fetched, departures = stored_board(look["stop"]["id"])
    now, own, wanted = time.time(), {(entry["line"], entry["to"]): entry for entry in look["lines"]}, []
    for planned, expected, line, to, track in departures:
        entry = own.get((line, to), {"show": True, "text": ""})
        if expected >= now - 30 and entry["show"]:
            wanted.append((planned, expected, line, entry["text"] or to, entry.get("side"), track))
    return fetched, wanted


def by_direction(coming):
    """One row for each direction: ((line, text), its departures)."""
    groups = {}
    for planned, expected, line, text in coming:  # the same text for two directions puts them in one row
        groups.setdefault((line, text), []).append((planned, expected))
    return sorted(groups.items(), key=lambda row: (line_order(row[0][0]), row[0][1]))


def dotted(draw, left, right, y):
    draw.point([(x, y + down) for x in range(round(left), round(right), 4) for down in (0, 1)], fill=0)


def minutes_left(expected, t):
    """Counted from now, so it is only right when the picture is new. Rounded down: better early than late."""
    minutes = int((expected - time.time()) // 60)
    if minutes >= 100:
        return datetime.fromtimestamp(expected).strftime("%H:%M")
    return f"IN {minutes} MIN" if minutes > 0 else t("NOW")


def filled_lines(departures):
    """Every second line has a black badge, so two lines are easy to tell apart."""
    return sorted({departure[2] for departure in departures}, key=line_order)[::2]


def draw_badges(draw, left, top, width, height, departures, columns, look, filled, size):
    """Departures side by side: the line in a badge, the minutes below it."""
    size = min(size, height / (3.4 if look["clock"] else 2.5))
    cell = width / columns
    size = fitted("IN 88 MIN", max(12, int(size)), cell - size * 0.6).size
    half = (width_of("IN 88 MIN", load_font(size)) + 4) / 2  # the outer departures end at the edges
    y = top + (height - size * (3.2 if look["clock"] else 2.3)) / 2 + size * 0.6
    for number, (_, expected, line, *_) in enumerate(departures[:columns]):
        x = left + (half + number * (width - 2 * half) / (columns - 1) if columns > 1 else width / 2)
        font = load_font(max(11, round(size * 0.72)), bold=True)
        wide, black = max(size * 1.9, width_of(line, font) + size * 0.9), line in filled
        draw.rounded_rectangle((x - wide / 2, y - size * 0.58, x + wide / 2, y + size * 0.58), size * 0.58,
                               fill=0 if black else 1, outline=0, width=2)
        draw.text((x, y + 1), line, font=font, fill=1 if black else 0, anchor="mm")
        say(draw, x, y + size * 1.3, minutes_left(expected, language(look)), size, cell - 4, "mm")
        if look["clock"]:
            text = datetime.fromtimestamp(expected).strftime("%H:%M")
            say(draw, x, y + size * 2.2, text, size * 0.7, cell - 4, "mm")


def draw_departures(draw, look, screen):
    portrait, right, t = screen == PORTRAIT, screen[0] - 16, language(look)
    if not look["stop"]:
        draw.text((screen[0] // 2, 220), t("Choose a stop"), font=load_font(48), fill=0, anchor="mm")
        return
    fetched, departures = wanted_departures(look)
    split, first = look.get("split", ""), first_track(look["stop"]["id"])
    sides = [[], []]
    for *departure, chosen, track in departures:
        side = (chosen or side_of(track, first)) if split else 1
        sides[side - 1].append(tuple(departure))

    def badge(y, x, line):
        draw.rounded_rectangle((x, y - 17, x + 66, y + 17), 6, fill=0)
        draw.text((x + 33, y + 1), line, font=fitted(line, 24, 58), fill=1, anchor="mm")

    def write(x, y, text, size, width):
        font = load_font(size)
        draw.text((x, y), shortened(text, font, width), font=font, fill=0, anchor="lm")

    def header(remarks):
        """The name of the stop. Returns where the space below it starts."""
        remark, small, below = ", ".join(remarks), load_font(20), 28 if portrait and remarks else 0
        room = right - 16 - (width_of(remark, small) + 24 if remark and not below else 0)
        font = fitted(look["stop"]["name"], 36, room)
        draw.text((16, 32), shortened(look["stop"]["name"], font, room), font=font, fill=0, anchor="lm")
        draw.text((16, 70) if below else (right, 32), remark, font=small, fill=0, anchor="lm" if below else "rm")
        draw.rectangle((16, 60 + below, right - 1, 61 + below), fill=0)
        return 64 + below

    remarks = []
    if fetched and time.time() - fetched > VVS_LATE:
        remarks.append(as_of(fetched, t))
    if not any(sides):
        header(remarks)
        text = t("No departures found" if fetched else "No answer from VVS")
        draw.text((screen[0] // 2, 220), text, font=fitted(text, 40, screen[0] - 32), fill=0, anchor="mm")
        return

    def draw_row(left, width, top, height, row):
        (line, text), times = row
        badge(top + height // 4 + 2, left, line)
        write(left + 80, top + height // 4 + 2, text, 28, width - 80)
        for place, (planned, expected) in enumerate(times[:6 if width > 700 else 3]):
            x, y = left + place * (130 if width > 400 else 124), top + height * 3 // 4
            time_text, late = clock(planned, expected)
            write(x, y, time_text, 26, 90)
            write(x + 80, y + 2, late, 18, 48)

    def draw_departure(left, width, top, height, departure):
        planned, expected, line, text = departure
        y, (time_text, late) = top + height // 2, clock(planned, expected)
        if width > 700:
            write(left, y, time_text, 32, 100)
            write(left + 100, y + 2, late, 22, 52)
            badge(y, left + 160, line)
            write(left + 242, y, text, 32, width - 242)
            return
        write(left, y, time_text, 28, 84)
        write(left + 82, y + 2, late, 18, 42)
        badge(y, left + 126, line)
        size = next((size for size in (24, 22, 20, 18) if width_of(text, load_font(size)) <= width - 202), 18)
        write(left + 202, y, text, size, width - 202)

    def draw_strip(left, width, top, height, strip):
        draw_badges(draw, left, top + 8, width, height - 16, strip, columns, look, filled, 44)

    rows, badges = look["view"] == "rows", look["view"] == "badges"
    draw_entry, least, most = (draw_row, 66, 96) if rows else (draw_strip, 150, 198) if badges else (draw_departure, 48, 48)
    sections = [by_direction(coming) if rows else coming for coming in (sides if split else sides[:1])]
    beside, band = split == "beside" and not portrait, 34 if split else 0  # portrait has no room for two columns
    if badges:
        look, filled, columns = DEPARTURES_LOOK | look, filled_lines(departures), 2 if portrait or beside else 3
        sections = [[coming[start:start + columns] for start in range(0, len(coming), columns)] for coming in sections]

    def plan(start):
        """(how many entries each section shows, height of one entry)"""
        room, needs = screen[1] - FOOTER - start, [max(1, len(section)) for section in sections]
        if beside or not split:
            shown = [min(need, (room - band) // least) for need in needs]
            return shown, min(most, (room - band) // max(shown))
        fits = (room - 2 * band) // least
        upper = min(needs[0], max(fits - needs[1], (fits + 1) // 2))
        shown = [upper, min(needs[1], fits - upper)]
        return shown, min(most, (room - 2 * band) // sum(shown))

    def left_out(shown):
        return sum(max(0, len(section) - count) for section, count in zip(sections, shown)) if rows else 0

    shown, height = plan(64)
    if portrait and (remarks or left_out(shown)):  # the header has two lines then
        shown, height = plan(92)
    if left_out(shown):
        remarks.insert(0, t("+{} more directions").format(left_out(shown)))
    top, width = header(remarks), 376 if beside else right - 16
    for number, (section, count) in enumerate(zip(sections, shown)):
        left = 16 + 392 * number if beside else 16
        y = top
        if split:
            draw.rectangle((left, y + 2, left + width - 1, y + band - 4), fill=0)
            name = shortened(look["sides"][number], load_font(22), width - 16)
            draw.text((left + 8, y + band // 2), name, font=load_font(22), fill=1, anchor="lm")
            y += band
        for place, entry in enumerate(section[:count]):
            if place and badges:
                dotted(draw, left, left + width, y)
            elif place:
                draw.line((left, y, left + width - 1, y), fill=0)
            draw_entry(left, width, y, height, entry)
            y += height
        if not section:
            write(left, y + height // 2, t("No departures"), 24, width)
            y += height
        if not beside:
            top = y


def ink(symbol, font):
    """The box of the black dots. getbbox also counts the empty space beside them."""
    mask, (across, down) = font.getmask2(symbol, mode="1")
    left, top, right, bottom = mask.getbbox()
    return left + across, top + down, right + across, bottom + down


def symbol_font(symbol, size):
    """A font in which the longer side of the symbol has this size, and the box of the symbol."""
    left, top, right, bottom = ink(symbol, load_font(size))
    font = load_font(round(size * size / max(right - left, bottom - top)))
    return font, ink(symbol, font)


def item_box(item, screen):
    """(centre x, centre y, width, height), moved so that all of it is on the screen."""
    if item["kind"] in BLOCKS:
        left, top, width, height = item["port" if screen == PORTRAIT else "land"]
        return left + width / 2, top + height / 2, width, height
    if item["kind"] == "symbol":
        width = height = SIZES[item["size"]] * 5 // 4
    else:
        font, lines, line_height, _ = layout(item["text"], item["size"], screen)
        width = max(40, math.ceil(max(width_of(line, font) for line in lines)) + 16)
        height = len(lines) * line_height + 6
    x = min(max(item["x"] * screen[0] / 800, width / 2), screen[0] - width / 2)
    y = min(max(item["y"] * screen[1] / 480, height / 2), screen[1] - height / 2)
    return x, y, width, height


def say(draw, x, y, text, size, width, anchor="lm", fill=0, same_size=False, bold=False):
    """One line of text that gets smaller, or is only cut, to fit the width."""
    size, width = max(12, round(size)), max(1, width)
    font = load_font(size, bold) if same_size else fitted(text, size, width, bold)
    draw.text((x, y), shortened(text, font, width), font=font, fill=fill, anchor=anchor)


def block_rows(draw, w, h, look, title, entries, draw_entry, empty, count_rest=True):
    """A heading and as many rows as fit. The text keeps one size, so the rows look the same."""
    size = BLOCK_TEXT[look["text"]]
    step, top = size * 3 // 2, 0
    if look["head"]:
        say(draw, 0, step // 2, title, size, w)
        draw.rectangle((0, step, w - 1, step), fill=0)
        top = step + 2
    room = max(0, (h - top) // step)
    if not entries:
        say(draw, 0, top + step // 2, empty, size, w)
        return
    rest = count_rest and len(entries) > room > 1
    for number, entry in enumerate(entries[:room - rest]):
        draw_entry(entry, top + number * step + step // 2, size)
    if rest:
        say(draw, 0, top + (room - 1) * step + step // 2, language(look)("+{} more").format(len(entries) - room + 1), max(16, size * 3 // 4), w)


def near_day(day, t):
    away = (day - date.today()).days
    return t({0: "Today", 1: "Tomorrow"}[away]) if away in (0, 1) else short_day(day, t)


def block_weather(image, draw, w, h, look, kids, tests):
    settings, t = load(), language(look)
    forecast, _, days = weather_now(settings)

    def icon(code, is_day, x, y, size):
        mask = icon_mask(icon_kind(code, is_day), max(16, round(size / 1.2)))
        image.paste(0, (round(x - mask.width / 2), round(y - mask.height / 2)), mask)

    if not days:
        say(draw, 0, h / 2, t("No weather data"), 26, w)
        return
    if look["style"] == "days":
        third = w / 3
        for number, day in enumerate(days[1:4]):
            x, size = (number + 0.5) * third, min(h * 0.19, w / 17)
            say(draw, x, h * 0.13, short_day(date.fromisoformat(day[0]), t), size, third - 6, "mm")
            icon(day[1], 1, x, h * 0.5, min(h * 0.52, third * 0.83))
            say(draw, x, h * 0.87, f"{degrees(day[2])} / {degrees(day[3])}", size, third - 6, "mm")
        return
    part = w if look["style"] == "now" else w * 0.54
    side = min(h, part / 2)
    icon(forecast["code"], forecast["is_day"], side / 2, h / 2, side)
    say(draw, side + 8, h * 0.38, degrees(forecast["now"]), min(h * 0.55, part * 0.34), part - side - 8)
    late = time.time() - float(settings["fetched"]) > WEATHER_LATE
    say(draw, side + 8, h * 0.8, f"{t('as of')} {forecast['time'][11:16]}" if late else t(condition(forecast["code"])),
        max(16, h * 0.15), part - side - 12)
    if look["style"] == "today":
        left, third = round(part + 8), h / 3
        facts = ((t("Today"), f"{degrees(days[0][2])} / {degrees(days[0][3])}"), (t("Rain"), percent(days[0][4])),
                 (t("Wind"), wind_speed(forecast)))
        for number, (name, value) in enumerate(facts):
            y = (number + 0.5) * third
            say(draw, left, y, name, min(24, h * 0.17), (w - left) * 0.38)
            say(draw, w - 1, y, value, min(24, h * 0.17), (w - left) * 0.6, "rm")
            if number:
                draw.line((left, round(number * third), w - 1, round(number * third)), fill=0)


def block_trains(image, draw, w, h, look, kids, tests):
    t = language(look)
    if not look["stop"]:
        say(draw, 0, h / 2, t("Choose a stop"), 26, w)
        return
    fetched, departures = wanted_departures(look)
    coming, title = [entry[:4] for entry in departures], look["stop"]["name"]
    if fetched and time.time() - fetched > VVS_LATE:
        title += f" ({as_of(fetched, t)})"

    def badge(x, y, line, size):
        """Returns where the text after it starts."""
        wide = round(size * 2.3)
        draw.rounded_rectangle((x, y - size * 0.62, x + wide, y + size * 0.62), 5, fill=0)
        say(draw, x + wide / 2, y + 1, line, size * 0.85, wide - 6, "mm", fill=1)
        return x + wide + 10

    def time_at(x, y, planned, expected, size):
        text, late = clock(planned, expected)
        say(draw, x, y, text, size, w, same_size=True)
        say(draw, x + size * 2.9, y + 1, late, size * 0.65, size * 1.2, same_size=True)

    def one(entry, y, size):
        planned, expected, line, text = entry
        time_at(0, y, planned, expected, size)
        start = badge(round(size * 4), y, line, size)
        say(draw, start, y, text, size, w - start, same_size=True)

    def direction(entry, y, size):
        (line, text), times = entry
        count, start = 3 if w > size * 18 else 2, badge(0, y, line, size)
        for number, (planned, expected) in enumerate(times[:count]):
            time_at(w - size * 4 * (count - number), y, planned, expected, size)
        say(draw, start, y, text, size, w - size * 4 * count - start - 8, same_size=True)

    empty = t("No departures found" if fetched else "No answer from VVS")
    if look["style"] == "badges" and coming:
        size, top = BLOCK_TEXT[look["text"]], 0
        if look["head"]:
            say(draw, 0, size * 3 // 4, title, size, w)
            top = size * 3 // 2
            dotted(draw, 0, w, top)
            top += 4
        needed = width_of("IN 88 MIN", load_font(size)) + size * 0.6
        columns = min(3, max(1, int(w // needed)))
        draw_badges(draw, 0, top, w, h - top, coming, columns, {"clock": False} | look, filled_lines(coming), size)
    elif look["style"] == "rows":
        block_rows(draw, w, h, look, title, by_direction(coming), direction, empty)
    else:
        block_rows(draw, w, h, look, title, coming, one, empty, count_rest=False)


def block_tests(image, draw, w, h, look, kids, tests):
    names = {kid["id"]: kid["name"] for kid in kids}
    only, t = names.get(look["kid"]), language(look)

    def row(test, y, size):
        say(draw, 0, y, near_day(date.fromisoformat(test["date"]), t), size, w, same_size=True)
        text = test["subject"] if look["kid"] else f"{names[test['kid']]}: {test['subject']}"
        say(draw, size * 6.1, y, text, size, w - size * 6.1, same_size=True)

    coming = [test for test in upcoming_tests(tests) if look["kid"] in (0, test["kid"])]
    block_rows(draw, w, h, look, t("Tests: {}").format(only) if only else t("School tests"),
               coming, row, t("No upcoming tests"))


def block_date(image, draw, w, h, look, kids, tests):
    day = date.today()
    t, number, week = language(look), f"{day.day:02}", day.isocalendar().week
    name, month = t(day.strftime("%A")), t(day.strftime("%b"))
    month = f"{month}{'' if day.month == 5 else '.'} {day.year}"  # May is a whole word, so it has no dot
    week, with_week = f"{t('Week')} {week}", f"{month}, {t('week')} {week}"
    if look["style"] == "sheet":
        draw.rectangle((0, 0, w - 1, h * 0.24), fill=0)
        say(draw, w / 2, h * 0.12, name, h * 0.16, w - 12, "mm", fill=1)
        say(draw, w / 2, h * 0.53, number, h * 0.46, w - 12, "mm")
        say(draw, w / 2, h * 0.88, with_week if look["week"] else month, h * 0.13, w - 12, "mm")
        return
    size = min(h * 0.72, 60)
    beside = size * 3.2 if look["week"] else 0
    say(draw, 0, h / 2, f"{name}, {number} {month}", size, w - beside - 8)
    if look["week"]:
        say(draw, w - 1, h / 2, week, size * 0.6, beside, "rm")


def block_countdown(image, draw, w, h, look, kids, tests):
    t = language(look)
    event = look["event"] or t("the event")
    if not look["day"]:
        say(draw, 0, h / 2, t("Choose a date"), 26, w)
        return
    left = (date.fromisoformat(look["day"]) - date.today()).days
    unit = t("day until" if left == 1 else "days until")
    if look["style"] == "line" or left <= 0:
        text = f"{left} {unit} {event}" if left > 0 else t("{} is over" if left else "Today: {}").format(event)
        say(draw, 0, h / 2, text[0].upper() + text[1:], min(h * 0.6, 44), w)
        return
    font = fitted(str(left), max(12, round(h * 0.74)), w * 0.42)
    draw.text((0, h * 0.47), str(left), font=font, fill=0, anchor="lm")
    start = width_of(str(left), font) + 14
    say(draw, start, h * 0.32, unit, min(28, h * 0.24), w - start)
    say(draw, start, h * 0.64, event, min(40, h * 0.32), w - start)


def late_calendars(calendars, t):
    """The remark for the heading if a calendar with a link has not answered for a long time."""
    times = [entry["fetched"] for entry in calendars if entry["link"]]
    return f" ({as_of(min(times), t)})" if times and time.time() - min(times) > CALENDAR_LATE else ""


def agenda(calendars, last):
    """(day, time or "", title) of the events that are not over. One that began earlier counts for today."""
    now, today, entries = datetime.now(), date.today(), []
    for start, end, whole_day, title in (event for entry in calendars for event in entry["events"]):
        begin = date.fromisoformat(start[:10])
        over = date.fromisoformat(end) <= today if whole_day else datetime.fromisoformat(max(start, end)) < now
        if not over and begin <= last:
            entries.append((max(begin, today), "" if whole_day or begin < today else start[11:16], title))
    return sorted(entries)


def block_waste(image, draw, w, h, look, kids, tests):
    calendars, t = stored_calendars("waste"), language(look)
    entries = [(day, title) for day, _, title in agenda(calendars, date.max) if title not in look["off"]]
    empty = t("No dates left" if calendars else "Add the waste dates")
    if look["style"] == "list":
        def row(entry, y, size):
            say(draw, 0, y, near_day(entry[0], t), size, w, same_size=True)
            say(draw, size * 6.1, y, entry[1], size, w - size * 6.1, same_size=True)
        block_rows(draw, w, h, look, t("Waste collection") + late_calendars(calendars, t), entries, row, empty, count_rest=False)
        return
    if not entries:
        say(draw, 0, h / 2, empty, 26, w)
        return
    day = entries[0][0]
    s = min(h * 0.82, 100)
    x, y, pen = s * 0.1, (h - s) / 2, max(2, round(s / 20))
    draw.rectangle((x + s * 0.1, y + s * 0.26, x + s * 0.66, y + s * 0.86), outline=0, width=pen)
    draw.rectangle((x, y + s * 0.12, x + s * 0.76, y + s * 0.22), fill=0)
    draw.rectangle((x + s * 0.27, y, x + s * 0.49, y + s * 0.1), fill=0)
    for wheel in (0.2, 0.56):
        draw.ellipse((x + s * (wheel - 0.08), y + s * 0.84, x + s * (wheel + 0.08), y + s), fill=0)
    bins = ", ".join(dict.fromkeys(title for other, title in entries if other == day))
    say(draw, s + 10, h * 0.32, bins, min(40, h * 0.42), w - s - 10)
    say(draw, s + 10, h * 0.74, near_day(day, t) + late_calendars(calendars, t), min(28, h * 0.32), w - s - 10)


def block_calendar(image, draw, w, h, look, kids, tests):
    every, t = stored_calendars("calendar"), language(look)
    calendars, only_today = [entry for entry in every if entry["id"] not in look["off"]], look["style"] == "today"

    def row(entry, y, size):
        day, clock_time, title = entry
        x = 0
        if not only_today:
            say(draw, 0, y, near_day(day, t), size, w, same_size=True)
            x = size * 6.1
        if clock_time:
            say(draw, x, y, clock_time, size, w, same_size=True)
            x += size * 3.2
        say(draw, x, y, title, size, w - x, same_size=True)

    entries = agenda(calendars, date.today() + timedelta(days=0 if only_today else AGENDA_DAYS))
    block_rows(draw, w, h, look, t("Today" if only_today else "Family calendar") + late_calendars(calendars, t), entries, row,
               t("Nothing planned" if calendars else "Choose a calendar" if every else "Add a calendar"))


def block_shopping(image, draw, w, h, look, kids, tests):
    def row(thing, y, size):
        side = round(size * 0.7)
        draw.rectangle((1, y - side // 2, 1 + side, y - side // 2 + side), outline=0, width=2)
        say(draw, side + size // 2, y, thing["name"], size, w - side - size // 2, same_size=True)

    t = language(look)
    block_rows(draw, w, h, look, t("Shopping"), shopping_list()["items"], row, t("Nothing to buy"))


def block_bitcoin(image, draw, w, h, look, kids, tests):
    settings, t = load(), language(look)
    if not settings["bitcoin"]:
        say(draw, 0, h / 2, t("No Bitcoin price"), 26, w)
        return
    prices, fetched, title = json.loads(settings["bitcoin"]), float(settings["bitcoin_at"]), "Bitcoin"
    if time.time() - fetched > BITCOIN_LATE:
        title += f" ({as_of(fetched, t)})"
    texts = []
    for currency, sign in (("EUR", "€"), ("USD", "$")):
        if look["style"] in ("both", currency.lower()):
            number = f"{prices[currency]:,}"
            texts.append(f"{number.replace(',', '.')} {sign}" if look["lang"] == "de" else sign + number)
    side = min(h, w * 0.28, 120)
    top = (h - side) / 2
    draw.ellipse((0, top, side - 1, top + side - 1), fill=0)
    # the font has no Bitcoin sign, so it is a B with two strokes that stand out at the top and the bottom
    font = load_font(max(10, round(side * 0.6)), bold=True)
    reach, pen = side * 0.33, max(1, round(side * 0.07))
    for x in (side * 0.4, side * 0.54):
        draw.rectangle((round(x), round(h / 2 - reach), round(x) + pen - 1, round(h / 2 + reach)), fill=1)
    b_left, b_top, b_right, b_bottom = ink("B", font)
    x, y = round((side - b_left - b_right) / 2), round((h - b_top - b_bottom) / 2)
    draw.rectangle((x + b_left, y + b_top, x + b_right - 1, y + b_bottom - 1), fill=0)
    draw.text((x, y), "B", font=font, fill=1)
    left, part = side + 12, h / (len(texts) + 0.6)
    say(draw, left, part * 0.3, title, min(28, part * 0.5), w - left)
    size = min(fitted(text, max(12, round(min(part * 0.8, 90))), w - left).size for text in texts)
    for number, text in enumerate(texts):
        say(draw, left, part * (number + 1.1), text, size, w - left)


def todays_word():
    """The word of today, or None if the list is lost or broken. After the last one comes the first one again."""
    try:
        words = json.loads(WORDS.read_text(encoding="utf-8"))
        word = words[date.today().toordinal() % len(words)]
        return {key: str(word[key]) for key in ("article", "word", "forms", "meaning", "example", "origin")}
    except (OSError, ValueError, LookupError, TypeError, ZeroDivisionError):  # it must not stop the device
        return None


def headword(draw, x, y, entry, size, width):
    """The article and the bold word on one line, with the top at y. They get smaller to fit the width."""
    while True:
        plain, bold = load_font(size, serif=True), load_font(size, bold=True, serif=True)
        article = f"{entry['article']} " if entry["article"] else ""
        start = width_of(article, plain) or max(0, -bold.getbbox(entry["word"], anchor="ls")[0])  # the hook of a "j"
        if size <= 12 or start + width_of(entry["word"], bold) <= width:
            break
        size -= 2
    if article:
        draw.text((x, y + size * 0.8), article, font=plain, fill=0, anchor="ls")
    draw.text((x + start, y + size * 0.8), entry["word"], font=bold, fill=0, anchor="ls")


def paragraphs(texts, width):
    """(font, lines, step, top) for each (text, size, gap above), and the height of all."""
    parts, top = [], 0
    for text, size, gap in texts:
        font, step = load_font(size), size * 4 // 3
        lines = wrap(text, font, width)
        parts.append((font, lines, step, top + gap))
        top += gap + len(lines) * step
    return parts, top


def draw_paragraphs(draw, x, y, parts):
    for font, lines, step, top in parts:
        for number, line in enumerate(lines):
            draw.text((x, y + top + number * step), line, font=font, fill=0, anchor="lt")


def draw_word(draw, look, screen):
    entry, today, (width, height) = todays_word(), date.today(), screen
    if not entry:
        say(draw, width / 2, height / 2, "Kein Wort gefunden", 26, width - 40, "mm")
        return
    tall = height > width
    side = 28 if tall else 40
    room, top, bottom = width - 2 * side, 56, height - FOOTER - 4
    t = language({"lang": "de"})
    day = f"{t(today.strftime('%A'))}, {today.day:02} {t(today.strftime('%b'))}{'' if today.month == 5 else '.'} {today.year}"
    say(draw, side, 34, "Wort des Tages", 20, room * 0.4)
    say(draw, width - side, 34, day, 20, room * 0.58, "rm")
    draw.rectangle((side, 54, width - side - 1, 55), fill=0)
    for scale in range(100, 40, -5):  # a long text gets smaller until it fits
        size = (72 if tall else 100) * scale // 100
        texts = [(entry["forms"], 22 * scale // 100, 14), (entry["meaning"], 34 * scale // 100, 16)]
        if look["example"]:
            texts += [(entry["example"], (30 if tall else 26) * scale // 100, 44), (entry["origin"], (24 if tall else 22) * scale // 100, 8)]
        parts, below = paragraphs(texts, room)
        if size + below <= bottom - top - 20:
            break
    y = top + (bottom - top - size - below) // 2
    headword(draw, side, y, entry, size, room)
    draw_paragraphs(draw, side, y + size, parts)
    if look["example"]:
        dotted(draw, side, width - side, y + size + parts[2][3] - 22)


def block_word(image, draw, w, h, look, kids, tests):
    entry = todays_word()
    if not entry:
        say(draw, 0, h / 2, "Kein Wort gefunden", 26, w)
        return
    texts = [(entry["meaning"], 20, 6)] + [(entry["example"], 18, 8)] * look["example"]
    for count in range(len(texts), 0, -1):  # the example goes first when there is no room
        for scale in range(200, 95 if count > 1 else 75, -5):
            title, size = 16 * scale // 100, 40 * scale // 100
            parts, below = paragraphs([(text, points * scale // 100, gap) for text, points, gap in texts[:count]], w)
            if title + 8 + size + below <= h:
                say(draw, 0, title * 0.6, "Wort des Tages", title, w)
                headword(draw, 0, title + 8, entry, size, w)
                draw_paragraphs(draw, 0, title + 8 + size, parts)
                return
    size = min(40, h * 3 // 4)
    headword(draw, 0, (h - size) / 2, entry, size, w)


def draw_block(item, size, kids, tests):
    """A block as a picture of its own, so nothing can reach over its edge."""
    image, look = Image.new("1", size, 1), item["look"]
    draw, (w, h) = ImageDraw.Draw(image), size
    side = 12 if look["frame"] == "box" else 0
    top = 6 if look["frame"] in ("top", "dots") else min(side, h // 6)
    inner = Image.new("1", (w - 2 * side, h - top - (top if side else 0)), 1)
    paint = {"weather": block_weather, "trains": block_trains, "tests": block_tests, "date": block_date,
             "countdown": block_countdown, "waste": block_waste, "calendar": block_calendar,
             "shopping": block_shopping, "bitcoin": block_bitcoin, "word": block_word}[item["kind"]]
    paint(inner, ImageDraw.Draw(inner), *inner.size, look, kids, tests)
    image.paste(inner, (side, top))
    if side:
        draw.rectangle((0, 0, w - 1, h - 1), outline=0, width=2)
    elif look["frame"] == "dots":
        dotted(draw, 0, w, 0)
    elif top:
        draw.rectangle((0, 0, w - 1, 1), fill=0)
    return image


def draw_free(image, draw, slide, kids, tests):
    if slide["photo"] and picture_path(slide["photo"]).exists():  # a lost file must not stop the device
        centre = slide["crop"] / 100  # only the longer side is cropped
        with Image.open(picture_path(slide["photo"])) as stored:
            image.paste(ImageOps.fit(stored, image.size, centering=(centre, centre)).convert("1"))  # dithered
    for item in slide["items"]:
        x, y, width, height = item_box(item, image.size)
        if item["kind"] in BLOCKS:
            image.paste(draw_block(item, (width, height), kids, tests), (round(x - width / 2), round(y - height / 2)))
            continue
        if slide["photo"] and item["text"].strip():
            draw.rectangle((x - width / 2, y - height / 2, x + width / 2, y + height / 2), fill=1)  # readable
        if item["kind"] == "symbol":
            font, (left, top, right, bottom) = symbol_font(item["text"], SIZES[item["size"]])
            draw.text((x - (left + right) / 2, y - (top + bottom) / 2), item["text"], font=font, fill=0)
            continue
        font, lines, line_height, _ = layout(item["text"], item["size"], image.size)
        for number, line in enumerate(lines):
            down = (number - (len(lines) - 1) / 2) * line_height
            draw.text((x, y + down), line, font=font, fill=0, anchor="mm")


def todays_picture(kind, shape, lang):
    """The picture of today with its two lines of text. After the last one comes the first one again."""
    entries = json.loads((GALLERY / "gallery.json").read_text(encoding="utf-8"))[kind]
    entries = entries[shape] if kind == "art" else entries
    number = date.today().toordinal() % len(entries)
    with Image.open(next(GALLERY.glob(f"{kind}-{shape}-{number:02}.*"))) as stored:
        return stored.convert("L"), entries[number][lang]


def draw_gallery(image, draw, kind, look):
    try:
        picture, (title, line) = todays_picture(kind, "tall" if image.height > image.width else "wide", look["lang"])
    except (OSError, ValueError, LookupError, StopIteration, SyntaxError):  # a lost or broken file must not stop the device
        say(draw, image.width / 2, image.height / 2, language(look)("Picture not found"), 26, image.width - 40, "mm")
        return
    (draw_art if kind == "art" else draw_mountain)(image, draw, picture, title, line, look)


def draw_art(image, draw, picture, title, line, look):
    width, height = image.size
    fill = look["size"] == "fill"
    if fill:
        picture = ImageOps.fit(picture, image.size, Image.Resampling.LANCZOS)
    else:
        picture = ImageOps.contain(picture, (width - 24, height - (80 if look["name"] else 32)), Image.Resampling.LANCZOS)
    dots = picture.filter(ImageFilter.UnsharpMask(1, 90, 0)).convert("1")  # dithered
    if fill:
        image.paste(dots)
        if look["name"]:
            room = width - 100  # the battery is bottom right
            wide = max(width_of(title, fitted(title, 18, room, bold=True)), width_of(line, fitted(line, 14, room)))
            draw.rectangle((0, height - 66, min(wide, room) + 20, height), fill=1)
            say(draw, 8, height - 53, title, 18, room, bold=True)
            say(draw, 8, height - 31, line, 14, room)
        return
    left = (width - dots.width) // 2
    top = max(8, (height - (68 if look["name"] else 20) - dots.height) // 2)
    image.paste(dots, (left, top))
    draw.rectangle((left - 1, top - 1, left + dots.width, top + dots.height), outline=0)
    if look["name"]:
        say(draw, width / 2, top + dots.height + 17, title, 20, width - 24, "mm", bold=True)
        say(draw, width / 2, top + dots.height + 41, line, 15, width - 24, "mm")


def draw_mountain(image, draw, heights, title, line, look):
    """One line for each row of heights, the farthest first. Every line hides what is behind it."""
    width, height = image.size
    tallest = 190 if width > height else 240  # dots, for the highest point
    top, bottom = 34, height - (98 if look["name"] else 24)
    points, rows = heights.size
    dots = heights.tobytes()
    rows = [[tallest * value / 255 for value in dots[row * points:(row + 1) * points]] for row in range(rows)]
    step = 0
    for _ in range(4):  # the lines fill the room when the highest of them touches the top
        first = top + max(max(row) - number * step for number, row in enumerate(rows))
        step = (bottom - first) / (len(rows) - 1)
    for number, row in enumerate(rows):
        ridge = [(x * width / (points - 1), first + number * step - up) for x, up in enumerate(row)]
        draw.polygon([*ridge, (width, height), (0, height)], fill=1)
        draw.line(ridge, fill=0, width=2)
    if look["name"]:
        say(draw, 24, height - 66, title, 30, width - 48, bold=True)
        say(draw, 24, height - 36, line, 18, width - 48)


def battery_percent(volts):
    """The charge that belongs to this voltage, on straight lines between the points of the curve."""
    if volts <= BATTERY_CURVE[0][0]:
        return 0
    for (low, start), (high, end) in zip(BATTERY_CURVE, BATTERY_CURVE[1:]):
        if volts < high:
            return round(start + (volts - low) / (high - low) * (end - start))
    return 100


def draw_battery(draw, volts, screen, small):
    """A small battery and its percent, bottom right. White on black when the battery is low."""
    width, height = screen
    charge = battery_percent(volts)
    paper, pen = (0, 1) if volts < LOW_BATTERY_VOLTS else (1, 0)
    text = f"{charge}%"
    left, top = width - 33 - math.ceil(width_of(text, small)), height - 13
    draw.rectangle((left - 5, height - 19, width - 1, height - 1), fill=paper)  # readable on pictures
    draw.rectangle((left, top, left + 19, top + 9), outline=pen)
    draw.rectangle((left + 20, top + 3, left + 21, top + 6), fill=pen)
    level = round(16 * charge / 100)
    if level:
        draw.rectangle((left + 2, top + 2, left + 1 + level, top + 7), fill=pen)
    draw.text((width - 6, height - 8), text, font=small, fill=pen, anchor="rm")


def render(slide, kids, tests, portrait=False):
    """The one source for the device image and the preview, upright (mode "1")."""
    settings = load()
    screen = width, height = screen_size(portrait)
    image = Image.new("1", screen, 1)
    draw = ImageDraw.Draw(image)
    if slide["type"] == "weather":
        draw_weather(image, draw, settings, slide["look"])
    elif slide["type"] == "tests":
        draw_tests(draw, kids, tests, slide["look"], screen)
    elif slide["type"] == "departures":
        draw_departures(draw, slide["look"], screen)
    elif slide["type"] in ("art", "mountain"):
        draw_gallery(image, draw, slide["type"], slide["look"])
    elif slide["type"] == "word":
        draw_word(draw, slide["look"], screen)
    else:
        draw_free(image, draw, slide, kids, tests)

    small = load_font(12)
    looks = [slide["look"]] if "look" in slide else [item["look"] for item in slide["items"] if item["kind"] in BLOCKS]
    # the line below is in German when everything above it is
    same = language(looks[0] if looks and all(look.get("lang") == "de" for look in looks) else {})
    updated = f"{same('Updated')} {datetime.now():%d.%m.%Y %H:%M}"
    draw.rectangle((2, height - 17, 10 + draw.textlength(updated, font=small), height - 1), fill=1)  # readable on pictures
    draw.text((6, height - 8), updated, font=small, fill=0, anchor="lm")
    if settings["battery"]:  # empty until the device reports for the first time
        draw_battery(draw, float(settings["battery"]), screen, small)
    return image


def panel_bytes(image):
    """The picture in the panel format: 800 x 480, MSB first, 1 = white."""
    if image.size == PORTRAIT:  # the panel is always 800 x 480. Its left edge is at the top now.
        image = image.transpose(Image.Transpose.ROTATE_90)
    return image.tobytes()


def preview(data):
    """Draw a slide that is not saved yet. The page shows this picture while you edit."""
    portrait = data.get("portrait") is True
    kids, tests = check_school(data)
    with closing(connect()) as db:
        photos = picture_numbers(db)
    slide = check_slide(data["slide"], photos, screen_size(portrait))
    get_ready(slide)
    screen = screen_size(portrait)
    parts = draw_tests(ImageDraw.Draw(Image.new("1", screen)), kids, tests, slide["look"], screen) if slide["type"] == "tests" else {}
    boxes = {key: (x + width / 2, y + height / 2, width, height) for key, (box, _) in parts.items() if box
             for x, y, width, height in [box]}
    return {"png": base64.b64encode(to_png(render(slide, kids, tests, portrait))).decode(),
            "directions": {stop: directions(stored_board(stop)[1], first_track(stop)) for stop in stops_of(slide)},
            "moves": {key: move for key, (_, move) in parts.items()},
            "boxes": boxes | {item["id"]: item_box(item, screen) for item in slide.get("items", [])}}


def to_png(image):
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def in_quiet(quiet, moment):
    clock = moment.strftime("%H:%M")
    if quiet["from"] < quiet["to"]:
        return quiet["from"] <= clock < quiet["to"]
    return clock >= quiet["from"] or clock < quiet["to"]  # over midnight


def night_slide(doc):
    """The slide for the sleep period, or None."""
    return next((slide for slide in doc["slides"] if slide.get("night") and not slide["hidden"] and doc["quiet"]["on"]), None)


def is_night(doc, now, wake):
    """True if the device gets the night slide now. The button still shows the next slide."""
    soon = datetime.fromtimestamp(now.timestamp() + NIGHT_EARLY)
    return bool(night_slide(doc)) and wake != "button" and in_quiet(doc["quiet"], soon)


def night_seconds(doc, now, night):
    """How long the device sleeps if there is a night slide: it also wakes at the start of the sleep period to get it."""
    def until(clock):
        hour, minute = map(int, clock.split(":"))
        moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment.timestamp() <= now.timestamp() + NIGHT_EARLY:
            moment += timedelta(days=1)
        return math.ceil(moment.timestamp() - now.timestamp())
    end = until(doc["quiet"]["to"])
    return min(24 * 60 * 60, end if night else min(doc["minutes"] * 60, until(doc["quiet"]["from"]), end))


def sleep_seconds(doc, now):
    """How long the device sleeps. An update that would fall in the sleep period moves to its end."""
    # real seconds, because a night can have a change to or from summer time
    seconds, quiet, day = doc["minutes"] * 60, doc["quiet"], 24 * 60 * 60
    wake = datetime.fromtimestamp(now.timestamp() + seconds)
    if not quiet["on"] or not in_quiet(quiet, wake):
        return seconds
    hour, minute = map(int, quiet["to"].split(":"))
    end = wake.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if end <= wake:
        end += timedelta(days=1)
    seconds = math.ceil(end.timestamp() - now.timestamp())
    if seconds > day:  # longer than the device can sleep: the end of this night, not the next
        seconds = math.ceil((end - timedelta(days=1)).timestamp() - now.timestamp())
    return seconds if seconds > 0 else day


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


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # drop clients that stop talking

    def reply(self, content_type, body, extra={}, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in extra.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def answer(self, data, status=200):
        self.reply("application/json", json.dumps(data).encode(), status=status)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            self.reply("text/html; charset=utf-8", PAGE)
        elif url.path == "/shopping":
            self.reply("text/html; charset=utf-8", SHOPPING_PAGE)
        elif url.path == "/shopping/items":
            self.answer(shopping_list())
        elif url.path == "/state":
            self.answer(state())
        elif url.path == "/preview.png":
            doc, wanted = document(), parse_qs(url.query).get("slide", [""])[0]
            slide = next((slide for slide in doc["slides"] if str(slide["id"]) == wanted), None)
            if wanted and not slide:
                self.send_error(404)
                return
            slide = slide or select(True)[0]  # what the next timed update shows
            get_ready(slide)
            self.reply("image/png", to_png(render(slide, doc["kids"], doc["tests"], doc["portrait"])))
        elif url.path == "/image.raw":
            # store first, so this image already shows the new battery level
            remember_device(self.headers)
            self.log_message("device battery=%s wake=%s", self.headers.get("X-Battery"), self.headers.get("X-Wake"))
            wake = self.headers.get("X-Wake")
            doc, now = document(), datetime.now()  # one time for all: a minute can end while the picture is drawn
            night = is_night(doc, now, wake)
            if night:  # the other slides go on in the morning where they were
                slide = night_slide(doc)
            else:
                slide, place = select(wake in ("timer", "button"))
                if wake in ("timer", "button", "power"):  # other requests change nothing
                    store(slide=str(slide["id"]), spot=str(place))
            get_ready(slide)
            doc = document()
            image = render(slide, doc["kids"], doc["tests"], doc["portrait"])
            seconds = night_seconds(doc, now, night) if night_slide(doc) else sleep_seconds(doc, datetime.now())
            self.reply("application/octet-stream", panel_bytes(image), {"X-Sleep-Seconds": str(seconds)})
        else:
            self.send_error(404)

    def do_POST(self):
        actions = {"/save": save, "/preview": preview, "/city": set_city, "/stops": find_stops, "/upload": add_picture,
                   "/calendar": add_calendar, "/forget": remove_calendar,
                   "/shopping/add": add_thing, "/shopping/tick": tick_thing, "/shopping/say": say_things}
        if self.path not in actions:
            self.answer({"error": "Unknown address."}, 404)
            return
        limit = MAX_UPLOAD if self.path == "/upload" else MAX_BODY
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            self.answer({"error": "The size is missing."}, 411)
            return
        # read a little past the limit before refusing, or the browser sees a reset
        body = self.rfile.read(min(length, max(limit, 1024 * 1024)))
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self.answer({"error": "Other websites may not change these settings."}, 403)
            return
        if length > limit:
            self.answer({"error": "The file is too large."}, 413)
            return
        try:
            result = actions[self.path](body if self.path == "/upload" else json.loads(body))
        except Refused as error:
            self.answer({"error": str(error)}, 400)
            return
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            print(f"{self.path}: {type(error).__name__}", flush=True)  # no content: it can hold names
            self.answer({"error": "The page sent something unexpected. Reload the page."}, 400)
            return
        if self.path == "/shopping/say":
            self.reply("text/plain; charset=utf-8", result.encode())
        elif self.path != "/save":
            self.answer(result)
        elif result is None:
            self.answer({"error": "Changed on another device."}, 409)
        else:
            # state() can already see a later save of another page: with its version, this page would overwrite it
            self.answer(state() | {"version": result})


def make_server(port):
    return ThreadingHTTPServer(("", port), Handler)


if __name__ == "__main__":
    threading.Thread(target=background_work, daemon=True).start()
    make_server(PORT).serve_forever()
