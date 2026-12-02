import json
import os
import sys
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import requests

API_URL = "https://persianagroup.com/api/v1/home"
OUT = Path("epg.xml")
PERSIANA_OFFSET_SECONDS = 3 * 60 * 60 + 30 * 60
PERSIANA_OFFSET_MARKER = "+0330"

def xmltv_time(value):
    return datetime.fromtimestamp(int(value), tz=timezone.utc).strftime("%Y%m%d%H%M%S +0000")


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
            if end_ts > clean[-1][1]:
                clean.pop()
            else:
                continue
        elif clean and start_ts < clean[-1][1]:
            prev_start, _, prev_node = clean[-1]
            if start_ts <= prev_start:
                continue
            prev_node.set("stop", xmltv_time(start_ts))
            clean[-1] = (prev_start, start_ts, prev_node)
        node.set("start", xmltv_time(start_ts))
        node.set("stop", xmltv_time(end_ts))
        clean.append((start_ts, end_ts, node))
    return clean


def load_previous_channel_rows(channel_id):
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


def import_xmltv_schedule(url, source_channel_id, target_channel_id, minimum=1):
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
        if end_ts <= start_ts:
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

    if not isinstance(data, dict) or not isinstance(data.get("epg"), dict):
        raise RuntimeError("Persiana API response has no EPG dictionary")
    if data.get("stale") is True:
        raise RuntimeError("Persiana API marks this schedule as stale; keeping previous epg.xml")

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
        "persiana-time-offset": PERSIANA_OFFSET_MARKER,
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

    # These IDs come directly from Persiana's API. Imported XMLTV channels
    # (Iran International and MBC Persia) deliberately keep their own times.
    persiana_channel_ids = set(known)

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
    populated_channels = set()
    all_starts = []
    all_ends = []
    programmes_by_channel = {}

    # Iran International: import its maintained XMLTV schedule.
    iranintl_url = "https://raw.githubusercontent.com/SandObserver/live-tv-guide/main/output/iranintl.xml"
    try:
        rows = import_xmltv_schedule(iranintl_url, "iranintl.iitv", "iranintl.iitv", minimum=100)
        programmes_by_channel["iranintl.iitv"] = rows
        populated_channels.add("iranintl.iitv")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        print(f"Imported {len(rows)} Iran International programmes")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        rows = load_previous_channel_rows("iranintl.iitv")
        if not rows:
            raise RuntimeError(f"Iran International schedule failed and no valid previous data exists: {exc}") from exc
        programmes_by_channel["iranintl.iitv"] = rows
        populated_channels.add("iranintl.iitv")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            emitted += 1
        print(f"WARNING: Keeping {len(rows)} previous Iran International programmes: {exc}")

    # MBC Persia: remap the upstream Shahid channel ID to our playlist tvg-id.
    mbc_url = "https://raw.githubusercontent.com/Samhouston010/persiana-tv-epg/main/persiana.xml"
    try:
        rows = import_xmltv_schedule(mbc_url, "shahid-418308", "MBC.Persia.ir", minimum=20)
        programmes_by_channel["MBC.Persia.ir"] = rows
        populated_channels.add("MBC.Persia.ir")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        print(f"Imported {len(rows)} MBC Persia programmes")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        rows = load_previous_channel_rows("MBC.Persia.ir")
        if not rows:
            raise RuntimeError(f"MBC Persia schedule failed and no valid previous data exists: {exc}") from exc
        programmes_by_channel["MBC.Persia.ir"] = rows
        populated_channels.add("MBC.Persia.ir")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            emitted += 1
        print(f"WARNING: Keeping {len(rows)} previous MBC Persia programmes: {exc}")
    force_empty_channels = set()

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
                start = int(item.get("startsAt"))
                end = int(item.get("endsAt"))
                if end <= start:
                    continue
                # Shift Persiana's API schedules by Iran's UTC+03:30 offset.
                start += PERSIANA_OFFSET_SECONDS
                end += PERSIANA_OFFSET_SECONDS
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
            except (TypeError, ValueError, OverflowError):
                continue

        channel_programmes = normalize_rows(channel_programmes)

        # Persiana Medical currently returns only a tiny, stale-looking
        # fragment although its published schedule has no programmes.
        # Treat fewer than five entries as an empty feed, not as real EPG.
        # This lets the channel become active automatically when a full
        # schedule is published again.
        if str(channel_id).casefold() == "medical" and len(channel_programmes) < 5:
            force_empty_channels.add(str(channel_id))
            channel_programmes = []
            print("Medical EPG suppressed: source returned fewer than 5 programmes")

        for start_ts, end_ts, programme in channel_programmes:
            tv.append(programme)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        programmes_by_channel[str(channel_id)] = channel_programmes

    if emitted < 1:
        raise RuntimeError("No valid programmes could be converted")

    # Smart schedule merge:
    # Completed programmes remain as history; current/future entries refresh from
    # fresh channel feeds. If a feed has no usable entries, keep that channel's
    # previous schedule as a fallback. Fresh data replaces outdated in-progress rows.
    previous_root = None
    if OUT.exists():
        try:
            previous_root = ET.parse(OUT).getroot()
        except (ET.ParseError, OSError):
            previous_root = None

    # One-time migration of the existing XML: shift old Persiana API entries
    # too, so the first corrected refresh does not leave duplicate old times.
    # The marker prevents applying this migration again on later runs.
    if previous_root is not None and previous_root.get("persiana-time-offset") != PERSIANA_OFFSET_MARKER:
        for old_node in previous_root.findall("programme"):
            if old_node.get("channel") not in persiana_channel_ids:
                continue
            try:
                old_start = parse_xmltv_timestamp(old_node.get("start"))
                old_end = parse_xmltv_timestamp(old_node.get("stop"))
            except ValueError:
                continue
            old_node.set("start", xmltv_time(old_start + PERSIANA_OFFSET_SECONDS))
            old_node.set("stop", xmltv_time(old_end + PERSIANA_OFFSET_SECONDS))
        previous_root.set("persiana-time-offset", PERSIANA_OFFSET_MARKER)

    current_channels = list(tv.findall("channel"))
    current_programmes = list(tv.findall("programme"))
    merged = ET.Element("tv", dict(tv.attrib))

    seen_channels = set()
    if previous_root is not None:
        for node in previous_root.findall("channel"):
            cid = node.get("id")
            if cid and cid not in seen_channels:
                merged.append(ET.fromstring(ET.tostring(node, encoding="utf-8")))
                seen_channels.add(cid)
    for node in current_channels:
        cid = node.get("id")
        if cid and cid not in seen_channels:
            merged.append(node)
            seen_channels.add(cid)

    now_ts = int(datetime.now(timezone.utc).timestamp())
    incoming = []
    for node in current_programmes:
        try:
            start_ts = parse_xmltv_timestamp(node.get("start"))
            end_ts = parse_xmltv_timestamp(node.get("stop"))
        except ValueError:
            continue
        if end_ts <= start_ts or end_ts <= now_ts:
            continue
        incoming.append((start_ts, end_ts, node))
    incoming.sort(key=lambda row: (row[0], row[2].get("channel", "")))

    # Refresh a channel only if its source supplied usable, non-expired rows.
    fresh_channels = {node.get("channel") for _, _, node in incoming}
    accepted = {}
    seen_programmes = set()
    retained_history = 0
    retained_fallback = 0

    if previous_root is not None:
        for node in previous_root.findall("programme"):
            channel_id = node.get("channel")
            if channel_id in force_empty_channels:
                continue
            try:
                start_ts = parse_xmltv_timestamp(node.get("start"))
                end_ts = parse_xmltv_timestamp(node.get("stop"))
            except ValueError:
                continue
            if end_ts <= start_ts:
                continue
            key = (channel_id, start_ts)
            if key in seen_programmes:
                continue

            if end_ts <= now_ts:
                keep = True
                retained_history += 1
            elif start_ts <= now_ts < end_ts:
                # A fresh overlapping row supersedes an outdated current row.
                replaced = any(
                    new_node.get("channel") == channel_id
                    and new_start < end_ts
                    and new_end > start_ts
                    for new_start, new_end, new_node in incoming
                )
                keep = not replaced
                if keep:
                    retained_fallback += 1
            else:
                # Future schedule is refreshed per channel, not globally.
                keep = channel_id not in fresh_channels
                if keep:
                    retained_fallback += 1

            if not keep:
                continue
            merged.append(ET.fromstring(ET.tostring(node, encoding="utf-8")))
            seen_programmes.add(key)
            accepted.setdefault(channel_id, []).append((start_ts, end_ts))

    appended = 0
    for start_ts, end_ts, node in incoming:
        channel_id = node.get("channel")
        key = (channel_id, start_ts)
        if key in seen_programmes:
            continue
        intervals = accepted.get(channel_id, [])
        if any(start_ts < old_end and end_ts > old_start for old_start, old_end in intervals):
            continue
        merged.append(node)
        seen_programmes.add(key)
        accepted.setdefault(channel_id, []).append((start_ts, end_ts))
        appended += 1


    tv = merged
    channel_ids = {node.get("id") for node in tv.findall("channel")}
    for node in tv.findall("programme"):
        if node.get("channel") not in channel_ids:
            raise RuntimeError(f"Programme references unknown channel: {node.get('channel')}")
    emitted = len(tv.findall("programme"))
    print(
        f"Smart merge: retained {retained_history} completed history entries and "
        f"{retained_fallback} fallback entries; appended {appended} fresh current/future "
        f"programmes; total={emitted}"
    )

    ET.indent(tv, space="  ")
    ET.ElementTree(tv).write(OUT, encoding="utf-8", xml_declaration=True)
    print(f"Generated {OUT}: {len(known)} channels, {emitted} programmes; API date={data.get('date')}, builtAt={data.get('builtAt')}")

if __name__ == "__main__":
    main()
