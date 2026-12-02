import json
import os
import sys
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

import requests

API_URL = "https://persianagroup.com/api/v1/home"
OUT = Path("epg.xml")
SOURCE_TZ = ZoneInfo("Europe/London")  # Used only to validate the upstream API clock.
IRAN_TZ = timezone(timedelta(hours=3, minutes=30))

def xmltv_time(value):
    """Render every XMLTV instant as Iran local time (fixed UTC+03:30)."""
    return datetime.fromtimestamp(int(value), tz=IRAN_TZ).strftime("%Y%m%d%H%M%S +0330")


def parse_xmltv_timestamp(value):
    match = re.fullmatch(r"(\d{14})(?:\s*([+-]\d{4}))?", str(value or "").strip())
    if not match:
        raise ValueError(f"Invalid XMLTV timestamp: {value!r}")
    stamp, offset = match.groups()
    if offset:
        parsed = datetime.strptime(f"{stamp} {offset}", "%Y%m%d%H%M%S %z")
    else:
        parsed = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return int(parsed.astimezone(timezone.utc).timestamp())


def normalize_rows(rows):
    """Sort programmes, remove exact duplicates, and resolve overlaps deterministically."""
    ordered = sorted(rows, key=lambda row: (row[0], row[1]))
    clean, seen = [], set()
    for start_ts, end_ts, node in ordered:
        if end_ts <= start_ts:
            continue
        title = (node.findtext("title") or "").strip()
        signature = (start_ts, end_ts, title)
        if signature in seen:
            continue
        seen.add(signature)

        if clean and start_ts == clean[-1][0]:
            # For two entries starting together, retain the longer one.
            if end_ts <= clean[-1][1]:
                continue
            clean.pop()
        elif clean and start_ts < clean[-1][1]:
            # The later-starting entry takes precedence; shorten the prior entry.
            prev_start, _, prev_node = clean[-1]
            if start_ts <= prev_start:
                continue
            prev_node.set("stop", xmltv_time(start_ts))
            clean[-1] = (prev_start, start_ts, prev_node)

        node.set("start", xmltv_time(start_ts))
        node.set("stop", xmltv_time(end_ts))
        clean.append((start_ts, end_ts, node))
    return clean


def parse_persiana_api_timestamps(item, schedule_date):
    """
    Validate the API's Unix timestamps against its London-local date and
    minute-of-day fields. Unix timestamps remain the canonical instants.
    """
    day = datetime.strptime(str(schedule_date), "%Y-%m-%d").date()
    start_minute = int(item["start"])
    end_minute = int(item["end"])
    start_ts = int(item["startsAt"])
    end_ts = int(item["endsAt"])

    if start_minute < 0 or end_minute < 0:
        raise ValueError("Invalid API minute range")
    # The source clock resets its end-minute counter to 00:00 at midnight.
    # Convert that wrapped value to minutes on the following calendar day.
    if end_minute <= start_minute:
        end_minute += 1440
    if end_minute <= start_minute:
        raise ValueError("Invalid API programme duration")

    expected_start = datetime.combine(day, datetime.min.time()) + timedelta(minutes=start_minute)
    expected_end = datetime.combine(day, datetime.min.time()) + timedelta(minutes=end_minute)
    actual_start = datetime.fromtimestamp(start_ts, SOURCE_TZ).replace(tzinfo=None)
    actual_end = datetime.fromtimestamp(end_ts, SOURCE_TZ).replace(tzinfo=None)

    if actual_start != expected_start or actual_end != expected_end:
        raise ValueError(
            "API date/minute fields do not match Unix timestamps "
            f"(expected {expected_start}–{expected_end}, got {actual_start}–{actual_end})"
        )
    if end_ts <= start_ts:
        raise ValueError("API programme ends before it starts")
    return start_ts, end_ts


def load_previous_channel_rows(channel_id, now_ts=None):
    if now_ts is None:
        now_ts = int(datetime.now(timezone.utc).timestamp())
    if not OUT.exists():
        return []
    try:
        previous = ET.parse(OUT).getroot()
    except (ET.ParseError, OSError):
        return []
    rows = []
    for node in previous.findall("programme"):
        if node.get("channel") != channel_id:
            continue
        try:
            start_ts = parse_xmltv_timestamp(node.get("start"))
            end_ts = parse_xmltv_timestamp(node.get("stop"))
        except ValueError:
            continue
        # Never resurrect a programme whose full date/time has already passed.
        if end_ts <= now_ts:
            continue
        rows.append((start_ts, end_ts, ET.fromstring(ET.tostring(node, encoding="utf-8"))))
    return normalize_rows(rows)


def add_text(parent, tag, value, lang="fa"):
    if value is None:
        return
    # Remove the invisible zero-width placeholder character from all EPG text.
    value = str(value).replace("\u200b", "").strip()
    if not value:
        return
    node = ET.SubElement(parent, tag)
    node.set("{http://www.w3.org/XML/1998/namespace}lang", lang)
    node.text = value


def import_xmltv_schedule(url, source_channel_id, target_channel_id, minimum=1, now_ts=None):
    if now_ts is None:
        now_ts = int(datetime.now(timezone.utc).timestamp())
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=45)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    rows = []
    for source_programme in root.findall("programme"):
        if source_programme.get("channel") != source_channel_id:
            continue
        node = ET.fromstring(ET.tostring(source_programme, encoding="utf-8"))
        node.set("channel", target_channel_id)
        try:
            start_ts = parse_xmltv_timestamp(node.get("start"))
            end_ts = parse_xmltv_timestamp(node.get("stop"))
        except ValueError:
            continue
        if end_ts <= start_ts or end_ts <= now_ts:
            continue
        rows.append((start_ts, end_ts, node))
    rows = normalize_rows(rows)
    if len(rows) < minimum:
        raise RuntimeError(f"Only {len(rows)} programmes found for {target_channel_id}; minimum is {minimum}")
    return rows

def main():
    response = requests.get(API_URL, headers={
        "User-Agent": "Mozilla/5.0 (compatible; PersianaEPG/1.0)",
        "Accept": "application/json",
        "Referer": "https://persianagroup.com/schedule.html",
    }, timeout=45)
    response.raise_for_status()
    data = response.json()
    now_ts = int(datetime.now(timezone.utc).timestamp())

    if not isinstance(data, dict) or not isinstance(data.get("epg"), dict):
        raise RuntimeError("Persiana API response has no EPG dictionary")
    if data.get("stale") is True:
        raise RuntimeError("Persiana API marks this schedule as stale; keeping previous epg.xml")
    schedule_date = data.get("date")
    # Fail closed if the source date is missing or malformed.
    datetime.strptime(str(schedule_date), "%Y-%m-%d")

    channels = data.get("channels") or []
    epg = data["epg"]
    total = sum(len(items) for items in epg.values() if isinstance(items, list))
    if total < 30 or len(channels) < 15:
        raise RuntimeError(
            f"Persiana API response looks incomplete ({total} programmes, {len(channels)} channels); "
            "refusing to overwrite the previous EPG"
        )

    tv = ET.Element("tv", {
        "generator-info-name": "Persiana EPG automatic generator",
        "generator-info-url": "https://persianagroup.com/schedule.html",
    })

    known = set()
    for channel in channels:
        cid = str(channel.get("id") or "").replace("\u200b", "").strip()
        channel_name = str(channel.get("name") or "")
        channel_name_fa = str(channel.get("nameFa") or "")
        # VOA is intentionally excluded from this EPG.
        if "voa" in (cid + " " + channel_name + " " + channel_name_fa).casefold():
            continue
        if not cid or cid in known:
            continue
        known.add(cid)
        node = ET.SubElement(tv, "channel", {"id": cid})
        display_name = "Persiana Beats" if cid == "Rap" else (channel.get("name") or cid)
        add_text(node, "display-name", display_name, "en")
        add_text(node, "display-name", channel.get("nameFa") or channel.get("name") or cid, "fa")
        logo = channel.get("logo")
        if logo and str(logo).startswith("http"):
            ET.SubElement(node, "icon", {"src": str(logo)})

    # Additional XMLTV channels: Iran International and MBC Persia.
    extra_channels = [
        ("iranintl.iitv", "Iran International", "ایران اینترنشنال"),
        ("MBC.Persia.ir", "MBC Persia", "ام‌بی‌سی پرشیا"),
    ]
    for cid, name_en, name_fa in extra_channels:
        if cid not in known:
            node = ET.SubElement(tv, "channel", {"id": cid})
            add_text(node, "display-name", name_en, "en")
            add_text(node, "display-name", name_fa, "fa")
            known.add(cid)

    emitted = 0
    rejected_api_items = 0
    accepted_api_items = 0
    populated_channels = set()
    all_starts = []
    all_ends = []
    programmes_by_channel = {}

    # Iran International: import its maintained XMLTV schedule.
    iranintl_url = "https://raw.githubusercontent.com/SandObserver/live-tv-guide/main/output/iranintl.xml"
    try:
        rows = import_xmltv_schedule(iranintl_url, "iranintl.iitv", "iranintl.iitv", minimum=100, now_ts=now_ts)
        programmes_by_channel["iranintl.iitv"] = rows
        populated_channels.add("iranintl.iitv")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        print(f"Imported {len(rows)} Iran International programmes")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        # Never replay yesterday's last-known schedule when the live feed fails.
        programmes_by_channel["iranintl.iitv"] = []
        print(f"WARNING: Iran International left empty; live schedule unavailable: {exc}")

    # MBC Persia: remap the upstream Shahid channel ID to our playlist tvg-id.
    mbc_url = "https://raw.githubusercontent.com/Samhouston010/persiana-tv-epg/main/persiana.xml"
    try:
        rows = import_xmltv_schedule(mbc_url, "shahid-418308", "MBC.Persia.ir", minimum=20, now_ts=now_ts)
        programmes_by_channel["MBC.Persia.ir"] = rows
        populated_channels.add("MBC.Persia.ir")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        print(f"Imported {len(rows)} MBC Persia programmes")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        # An empty guide is safer than showing stale programmes from a previous date.
        programmes_by_channel["MBC.Persia.ir"] = []
        print(f"WARNING: MBC Persia left empty; live schedule unavailable: {exc}")
    for channel_id, items in epg.items():
        if "voa" in str(channel_id).casefold():
            continue
        if not isinstance(items, list):
            continue
        if channel_id not in known:
            node = ET.SubElement(tv, "channel", {"id": str(channel_id)})
            add_text(node, "display-name", str(channel_id), "en")
            known.add(channel_id)
        channel_programmes = []
        for item in items:
            try:
                # Validate full instants against the source's London-local date and clock.
                start, end = parse_persiana_api_timestamps(item, schedule_date)
                accepted_api_items += 1
                # Discard only programmes whose complete end instant has passed.
                if end <= now_ts:
                    continue
                title_fa = item.get("fa") or item.get("en") or "برنامه"
                title_en = item.get("en")
                programme = ET.Element("programme", {
                    "start": xmltv_time(start),
                    "stop": xmltv_time(end),
                    "channel": str(channel_id),
                })
                add_text(programme, "title", title_fa, "fa")
                if title_en and title_en != title_fa:
                    add_text(programme, "title", title_en, "en")
                add_text(programme, "sub-title", item.get("episodeTitle"), "fa")
                add_text(programme, "desc", item.get("desc_fa") or item.get("descFa"), "fa")
                add_text(programme, "desc", item.get("desc_en") or item.get("descEn"), "en")
                add_text(programme, "category", item.get("type"), "fa")
                add_text(programme, "date", item.get("year"), "en")
                if item.get("season") is not None:
                    ET.SubElement(programme, "episode-num", {"system": "onscreen"}).text = f"S{int(item['season']):02d}E{int(item.get('episode') or 0):02d}"
                if item.get("imdb") is not None:
                    ET.SubElement(programme, "rating").append(ET.Element("value"))
                    programme.find("rating/value").text = str(item["imdb"])
                poster = item.get("poster")
                if poster and str(poster).startswith("http"):
                    ET.SubElement(programme, "icon", {"src": str(poster)})
                channel_programmes.append((start, end, programme))
                populated_channels.add(str(channel_id))
                all_starts.append(start)
                all_ends.append(end)
            except (KeyError, TypeError, ValueError, OverflowError):
                rejected_api_items += 1
                continue

        channel_programmes = normalize_rows(channel_programmes)
        for start_ts, end_ts, programme in channel_programmes:
            tv.append(programme)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        programmes_by_channel[str(channel_id)] = channel_programmes

    if accepted_api_items == 0 and total > 0:
        raise RuntimeError("All Persiana API programmes failed date/time validation; refusing to publish")
    if total and rejected_api_items / total > 0.20:
        raise RuntimeError(f"Too many Persiana API date/time mismatches ({rejected_api_items}/{total}); refusing to publish")
    if emitted < 1:
        raise RuntimeError("No valid programmes could be converted")

    channel_ids = {node.get("id") for node in tv.findall("channel")}
    by_channel = {}
    for node in tv.findall("programme"):
        channel_id = node.get("channel")
        if channel_id not in channel_ids:
            raise RuntimeError(f"Programme references unknown channel: {channel_id}")
        start_ts = parse_xmltv_timestamp(node.get("start"))
        end_ts = parse_xmltv_timestamp(node.get("stop"))
        if end_ts <= start_ts:
            raise RuntimeError(f"Invalid programme interval for {channel_id}")
        # Enforce one timezone representation across every imported and native feed.
        if not re.fullmatch(r"\d{14} \+0330", node.get("start", "")):
            raise RuntimeError(f"Programme start is not expressed in Iran time for {channel_id}")
        if not re.fullmatch(r"\d{14} \+0330", node.get("stop", "")):
            raise RuntimeError(f"Programme stop is not expressed in Iran time for {channel_id}")
        by_channel.setdefault(channel_id, []).append((start_ts, end_ts))
    for channel_id, intervals in by_channel.items():
        intervals.sort()
        for previous, current in zip(intervals, intervals[1:]):
            if current[0] < previous[1]:
                raise RuntimeError(f"Overlapping programmes remain for {channel_id}")

    # Keep programme entries chronologically ordered for XMLTV clients.
    programme_nodes = [node for node in list(tv) if node.tag == "programme"]
    for node in programme_nodes:
        tv.remove(node)
    programme_nodes.sort(key=lambda node: (node.get("start", ""), node.get("channel", ""), node.get("stop", "")))
    tv.extend(programme_nodes)
    ET.indent(tv, space="  ")
    ET.ElementTree(tv).write(OUT, encoding="utf-8", xml_declaration=True)
    print(f"Generated {OUT}: {len(known)} channels, {emitted} programmes; API date={schedule_date}, accepted API items={accepted_api_items}, rejected={rejected_api_items}, builtAt={data.get('builtAt')}")

if __name__ == "__main__":
    main()
