import json
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import requests

API_URL = "https://persianagroup.com/api/v1/home"
OUT = Path("epg.xml")
# Invisible title used for unscheduled gaps; most EPG clients render it as blank.
PLACEHOLDER_TITLE = "\u200b"

def xmltv_time(value):
    return datetime.fromtimestamp(int(value), tz=timezone.utc).strftime("%Y%m%d%H%M%S +0000")

def add_text(parent, tag, value, lang="fa"):
    if value is None:
        return
    value = str(value).strip()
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
        start_text = node.get("start", "")[:14]
        end_text = node.get("stop", "")[:14]
        try:
            start_dt = datetime.strptime(start_text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            end_dt = datetime.strptime(end_text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        start_ts, end_ts = int(start_dt.timestamp()), int(end_dt.timestamp())
        if end_ts <= start_ts:
            continue
        rows.append((start_ts, end_ts, node))
    if len(rows) < minimum:
        raise RuntimeError(f"Only {len(rows)} programmes found for {target_channel_id}; minimum is {minimum}")
    rows.sort(key=lambda row: (row[0], row[1]))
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
    if total < 1:
        raise RuntimeError("No programme entries found; refusing to overwrite EPG")

    tv = ET.Element("tv", {
        "generator-info-name": "Persiana EPG automatic generator",
        "generator-info-url": "https://persianagroup.com/schedule.html",
    })

    known = set()
    for channel in channels:
        cid = str(channel.get("id") or "").strip()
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
    placeholders = 0
    populated_channels = set()
    all_starts = []
    all_ends = []
    programmes_by_channel = {}

    # Iran International: import its maintained XMLTV schedule.
    iranintl_url = "https://raw.githubusercontent.com/SandObserver/live-tv-guide/main/output/iranintl.xml"
    try:
        rows = import_xmltv_schedule(iranintl_url, "iranintl.iitv", "iranintl.iitv", minimum=10)
        programmes_by_channel["iranintl.iitv"] = rows
        populated_channels.add("iranintl.iitv")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        print(f"Imported {len(rows)} Iran International programmes")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        print(f"WARNING: Could not import Iran International schedule: {exc}")

    # MBC Persia: remap the upstream Shahid channel ID to our playlist tvg-id.
    mbc_url = "https://raw.githubusercontent.com/Samhouston010/persiana-tv-epg/main/persiana.xml"
    try:
        rows = import_xmltv_schedule(mbc_url, "shahid-418308", "MBC.Persia.ir", minimum=1)
        programmes_by_channel["MBC.Persia.ir"] = rows
        populated_channels.add("MBC.Persia.ir")
        for start_ts, end_ts, node in rows:
            tv.append(node)
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        print(f"Imported {len(rows)} MBC Persia programmes")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        print(f"WARNING: Could not import MBC Persia schedule: {exc}")
    for channel_id, items in epg.items():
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
                title_fa = item.get("fa") or item.get("en") or "برنامه"
                title_en = item.get("en")
                programme = ET.SubElement(tv, "programme", {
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
                emitted += 1
            except (TypeError, ValueError, OverflowError):
                continue

        channel_programmes.sort(key=lambda row: (row[0], row[1]))
        programmes_by_channel[str(channel_id)] = channel_programmes

    if emitted < 1:
        raise RuntimeError("No valid programmes could be converted")

    # Add one invisible placeholder only for channels with no programmes.
    schedule_start = min(all_starts)
    schedule_end = max(all_ends)
    for channel_id in sorted(known):
        rows = programmes_by_channel.get(channel_id, [])
        if rows:
            continue
        filler = ET.Element("programme", {
            "start": xmltv_time(schedule_start),
            "stop": xmltv_time(schedule_end),
            "channel": str(channel_id),
        })
        title = ET.SubElement(filler, "title")
        title.set("{http://www.w3.org/XML/1998/namespace}lang", "fa")
        title.text = PLACEHOLDER_TITLE
        tv.append(filler)
        placeholders += 1

    # Keep programme entries chronologically ordered for XMLTV clients.
    programme_nodes = [node for node in list(tv) if node.tag == "programme"]
    for node in programme_nodes:
        tv.remove(node)
    programme_nodes.sort(key=lambda node: (node.get("start", ""), node.get("channel", ""), node.get("stop", "")))
    tv.extend(programme_nodes)
    ET.indent(tv, space="  ")
    ET.ElementTree(tv).write(OUT, encoding="utf-8", xml_declaration=True)
    print(f"Generated {OUT}: {len(known)} channels, {emitted} real programmes, {placeholders} invisible blocks (including empty channels); API date={data.get('date')}, builtAt={data.get('builtAt')}")

if __name__ == "__main__":
    main()
