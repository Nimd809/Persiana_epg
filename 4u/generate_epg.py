#!/usr/bin/env python3
"""Build a conservative XMLTV feed for 4U from its official schedule page.

Only publish programmes when the source provides enough explicit information.
No guessed dates, end times, or filler entries are generated.
"""
from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import jdatetime
import requests
from bs4 import BeautifulSoup

SOURCE_URL = "https://4utv.tv/"
OUTPUT = Path(__file__).with_name("4U.xml")
CHANNEL_ID = "4U.ir"
TEHRAN = ZoneInfo("Asia/Tehran")
MONTHS = {
    "فروردین": 1, "اردیبهشت": 2, "خرداد": 3, "تیر": 4,
    "مرداد": 5, "شهریور": 6, "مهر": 7, "آبان": 8,
    "آذر": 9, "دی": 10, "بهمن": 11, "اسفند": 12,
}

def add(parent, tag, value, lang="fa"):
    node = ET.SubElement(parent, tag)
    node.set("{http://www.w3.org/XML/1998/namespace}lang", lang)
    node.text = str(value)

def parse_jalali_date(text: str):
    # A year is mandatory: the page currently displays a day/month only,
    # which is not sufficient to distinguish a current schedule from an old one.
    m = re.search(r"(\d{4})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{1,2})", text)
    if m:
        jy, jm, jd = map(int, m.groups())
        return jdatetime.date(jy, jm, jd).togregorian()
    m = re.search(r"(\d{1,2})\s+(فروردین|اردیبهشت|خرداد|تیر|مرداد|شهریور|مهر|آبان|آذر|دی|بهمن|اسفند)\s+(\d{4})", text)
    if m:
        jd, month_name, jy = m.groups()
        return jdatetime.date(int(jy), MONTHS[month_name], int(jd)).togregorian()
    return None

def main():
    response = requests.get(
        SOURCE_URL,
        headers={"User-Agent": "Mozilla/5.0 (compatible; FourUEPG/1.0)"},
        timeout=40,
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    page_text = soup.get_text("\n", strip=True)

    tv = ET.Element("tv", {
        "generator-info-name": "4U EPG collector",
        "generator-info-url": SOURCE_URL,
    })
    channel = ET.SubElement(tv, "channel", {"id": CHANNEL_ID})
    add(channel, "display-name", "4U", "en")
    add(channel, "display-name", "فوریو", "fa")
    add(channel, "url", SOURCE_URL)

    # Locate the weekly schedule section, rather than unrelated channel descriptions.
    marker = "جدول پخش هفتگی"
    if marker not in page_text:
        raise RuntimeError("The official website no longer exposes its weekly schedule section")

    section = page_text.split(marker, 1)[1].split("Online", 1)[0]
    # The current page exposes a featured item with a title, time and a
    # Jalali day/month, but omits the year and an end time. Do not invent either.
    date_value = parse_jalali_date(section)
    time_matches = list(re.finditer(r"(?:ساعت\s*[:：]?\s*)(\d{1,2})\s*[:：.]\s*(\d{2})", section))
    title_match = re.search(r"(?:#\s*|\n)([^\n#]{2,100})\n+ساعت", section)

    programmes = []
    if date_value and len(time_matches) >= 2:
        starts = []
        for match in time_matches:
            hour, minute = map(int, match.groups())
            if hour < 24 and minute < 60:
                starts.append((hour, minute))
        title_lines = re.findall(r"#\s*([^\n]{2,100})", section)
        titles = [t.strip() for t in title_lines if t.strip()]
        if len(starts) >= 2 and len(titles) >= 2:
            local_starts = [
                datetime.combine(date_value, datetime.min.time(), TEHRAN).replace(hour=h, minute=m)
                for h, m in starts
            ]
            ordered = sorted(zip(local_starts, titles[:len(local_starts)]), key=lambda x: x[0])
            for index, (start, title) in enumerate(ordered[:-1]):
                stop = ordered[index + 1][0]
                if stop <= start:
                    continue
                programmes.append((start, stop, title))

    for start, stop, title in programmes:
        node = ET.SubElement(tv, "programme", {
            "start": start.astimezone(ZoneInfo("UTC")).strftime("%Y%m%d%H%M%S +0000"),
            "stop": stop.astimezone(ZoneInfo("UTC")).strftime("%Y%m%d%H%M%S +0000"),
            "channel": CHANNEL_ID,
        })
        add(node, "title", title)

    ET.indent(tv, space="  ")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(tv).write(OUTPUT, encoding="utf-8", xml_declaration=True)

    if not programmes:
        print("No complete, date-stamped programme entries found.")
        print("The official page currently shows a day/month and start time, but no year/end time.")
        print("Published channel-only XMLTV; no guessed or placeholder programmes were added.")
    else:
        print(f"Published {len(programmes)} verified 4U programmes to {OUTPUT}")

if __name__ == "__main__":
    main()
