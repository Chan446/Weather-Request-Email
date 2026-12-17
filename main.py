#!/usr/bin/env python3
"""Daily weather + news email. Runs once and exits. Needs: pip install requests"""
import html
import logging
import os
import smtplib
import ssl
import sys
import textwrap
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

import requests

def load_env(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
    """Read NAME=value lines from .env. Variables already set take priority."""
    if not os.path.exists(path):
        return                              # e.g. on GitHub Actions
    with open(path, encoding="utf-8-sig") as file:
        for line in file:
            name, separator, value = line.strip().partition("=")
            value = value.strip().strip("\"'")
            if separator and value and not name.startswith("#"):
                os.environ.setdefault(name.strip(), value)


load_env()

# ---------------- CONFIGURATION (environment variables) ----------------
PLACE_NAME = os.getenv("PLACE_NAME") or "Nagercoil"
LATITUDE = float(os.getenv("LATITUDE") or 8.1833)
LONGITUDE = float(os.getenv("LONGITUDE") or 77.4119)
TZ_NAME = "Asia/Kolkata"
TZ = timezone(timedelta(hours=5, minutes=30))
NEWS_COUNT = 2

# Paste your keys between the quotes. Keep the repository private if you do.
# An environment variable or GitHub secret with the same name takes priority.
KEYS = {
    "GNEWS_API_KEY": "",        # international news (gnews.io)
    "NEWSDATA_API_KEY": "",     # Indian news (newsdata.io)
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s")
log = logging.info

WMO = {0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog",
       48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
       56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain",
       65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain", 71: "Light snow",
       73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Light showers",
       81: "Showers", 82: "Violent showers", 85: "Snow showers", 86: "Snow showers",
       95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}


def required(name):
    value = (os.getenv(name) or KEYS.get(name, "")).strip()
    if not value:
        raise SystemExit(f"Missing environment variable: {name}")
    return value


def describe(error):
    """Short error text. Request URLs hold API keys, so they are never logged."""
    response = getattr(error, "response", None)
    if response is not None:
        return f"HTTP {response.status_code}"
    return type(error).__name__


def get_json(url, params, attempts=3):
    for i in range(attempts):
        try:
            r = requests.get(url, params=params, timeout=20)
            r.raise_for_status()
            return r.json()
        except requests.RequestException as error:
            status = getattr(error.response, "status_code", None)
            permanent = status is not None and status < 500 and status != 429
            if permanent or i == attempts - 1:
                raise
            log(f"Network problem, retrying: {describe(error)}")
            time.sleep(3 * (i + 1))


# ---------------- WEATHER ----------------
def fetch_weather():
    data = get_json("https://api.open-meteo.com/v1/forecast", {
        "latitude": LATITUDE, "longitude": LONGITUDE, "timezone": TZ_NAME,
        "forecast_days": 2,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                   "precipitation,weather_code,wind_speed_10m,wind_gusts_10m",
        "hourly": "temperature_2m,precipitation_probability,weather_code,wind_gusts_10m",
        "daily": "sunrise,sunset",
    })
    c, h, d = data["current"], data["hourly"], data["daily"]
    start = datetime.now(TZ).strftime("%Y-%m-%dT%H:00")
    first = next(i for i, t in enumerate(h["time"]) if t >= start)

    now = [("Condition", WMO.get(c["weather_code"], "Unknown")),
           ("Temperature", f"{c['temperature_2m']} °C (feels {c['apparent_temperature']} °C)"),
           ("Humidity", f"{c['relative_humidity_2m']}%"),
           ("Rain (current)", f"{c['precipitation']} mm"),
           ("Wind / gusts", f"{c['wind_speed_10m']} / {c['wind_gusts_10m']} km/h"),
           ("Sunrise / sunset", f"{d['sunrise'][0][-5:]} / {d['sunset'][0][-5:]}")]
    hourly = [(h["time"][i][-5:], WMO.get(h["weather_code"][i], "Unknown"),
               f"{h['temperature_2m'][i]} °C", f"{h['precipitation_probability'][i]}%",
               f"{h['wind_gusts_10m'][i]} km/h")
              for i in range(first, min(first + 12, len(h["time"])))]
    return now, hourly


# ---------------- NEWS ----------------
def brief(description):
    """The article's own description, cut to about two lines."""
    words = " ".join((description or "").split())
    if not words:
        return "No explanation provided by the source."
    return textwrap.shorten(words, width=180, placeholder="...")


def top_items(rows, source_of, link_key):
    """First NEWS_COUNT headlines, skipping duplicates."""
    items, seen = [], set()
    for row in rows:
        title = (row.get("title") or "").strip()
        if title and title.lower() not in seen:
            seen.add(title.lower())
            items.append((title, source_of(row) or "", row.get(link_key) or "",
                          brief(row.get("description"))))
        if len(items) == NEWS_COUNT:
            break
    return items


def international_news():
    """GNews (https://gnews.io)."""
    data = get_json("https://gnews.io/api/v4/top-headlines", {
        "category": "world", "lang": "en", "max": 10,
        "apikey": required("GNEWS_API_KEY")})
    return top_items(data.get("articles", []),
                     lambda a: (a.get("source") or {}).get("name"), "url")


def indian_news():
    """NewsData.io (https://newsdata.io)."""
    data = get_json("https://newsdata.io/api/1/latest", {
        "country": "in", "language": "en", "category": "top",
        "apikey": required("NEWSDATA_API_KEY")})
    return top_items(data.get("results", []),
                     lambda a: a.get("source_name") or a.get("source_id"), "link")


# ---------------- EMAIL ----------------
def table(title, head, rows):
    cell = "border:1px solid #d9dde1;padding:8px 10px;text-align:left;"
    top = "".join(f'<th style="{cell}background:#f1f3f5">{html.escape(x)}</th>' for x in head)
    body = "".join("<tr>" + "".join(f'<td style="{cell}">{html.escape(str(x))}</td>' for x in row)
                   + "</tr>" for row in rows)
    return (f'<h3 style="font-size:15px;margin:20px 0 8px">{html.escape(title)}</h3>'
            f'<table style="border-collapse:collapse;width:100%;font-size:13px">'
            f"<tr>{top}</tr>{body}</table>")


def news_block(title, items):
    lines = []
    for headline, source, link, summary in items:
        text = html.escape(headline)
        if link.startswith(("https://", "http://")):
            text = f'<a href="{html.escape(link)}">{text}</a>'
        lines.append(f"<li>{text} <small>{html.escape(source)}</small>"
                     f'<br><span style="color:#555">{html.escape(summary)}</span></li>')
    body = f"<ol>{''.join(lines)}</ol>" if lines else "<p>Not available today.</p>"
    return f'<h3 style="font-size:15px;margin:20px 0 8px">{html.escape(title)}</h3>{body}'


def safe(label, fetch):
    """One failed source must not stop the whole email."""
    try:
        log(f"Fetching {label}")
        return fetch()
    except (Exception, SystemExit) as error:
        detail = str(error) if isinstance(error, SystemExit) else describe(error)
        logging.error(f"{label} failed: {detail}")
        return None


def build_email():
    weather = safe("weather", fetch_weather)
    world = safe("international news", international_news)
    india = safe("Indian news", indian_news)
    if not (weather or world or india):
        raise SystemExit("Every source failed; no email sent.")

    subject = f"Weather and news: {PLACE_NAME}, {datetime.now(TZ):%d %b %Y}"
    page = ['<div style="font-family:Arial,sans-serif;color:#2b2f33;max-width:640px">',
            f'<h2 style="font-size:18px">{html.escape(subject)}</h2>']
    text = [subject, ""]

    if weather:
        now, hourly = weather
        page.append(table("Current weather", ("Measure", "Value"), now))
        page.append(table("Next 12 hours", ("Time", "Sky", "Temp", "Rain", "Gusts"), hourly))
        text += [f"{k}: {v}" for k, v in now]
        text += ["", "Next 12 hours"] + ["  ".join(row) for row in hourly]
    else:
        page.append("<p>Weather is not available today.</p>")
        text.append("Weather is not available today.")

    for title, items in (("International news", world), ("Indian news", india)):
        page.append(news_block(title, items or []))
        text += ["", title]
        text += [f"- {t} ({s})\n  {d}\n  {u}" for t, s, u, d in items or []] or ["Not available today."]

    page.append('<p style="font-size:11px;color:#6b7178">Weather: Open-Meteo.com. '
                "News: GNews and NewsData.io.</p></div>")
    return subject, "\n".join(text), "".join(page)


def send_email(subject, text, page, attempts=3):
    sender = required("GMAIL_ADDRESS")
    password = required("GMAIL_APP_PASSWORD").replace(" ", "")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, required("RECEIVER_EMAIL")
    msg.set_content(text)
    msg.add_alternative(page, subtype="html")

    for i in range(attempts):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 587, timeout=30) as smtp:
                smtp.ehlo()
                smtp.startls(context=ssl.create_default_context())
                smtp.ehlo()
                
                smtp.login(sender, password) 
                smtp.send_message(msg)
            log("Email sent")
            return
        except smtplib.SMTPAuthenticationError:
            raise SystemExit("Gmail login failed. Check the address and app password.")
        except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError) as error:
            if i == attempts - 1:
                raise
            log(f"Mail connection problem, retrying: {type(error).__name__}")
            time.sleep(10 * (i + 1))


def main():
    for name in ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "RECEIVER_EMAIL"):
        required(name)                      # stop early if mail settings are missing
    send_email(*build_email())


if __name__ == "__main__":
    sys.exit(main())
