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

    # Iran International: import the upstream XMLTV feed generated from its official schedule.
    # The upstream channel ID is already the tvg-id used by our TV.m3u playlist.
    iranintl_id = "iranintl.iitv"
    if iranintl_id not in known:
        iranintl = ET.SubElement(tv, "channel", {"id": iranintl_id})
        add_text(iranintl, "display-name", "Iran International", "en")
        add_text(iranintl, "display-name", "ایران اینترنشنال", "fa")
        ET.SubElement(iranintl, "icon", {"src": "https://www.iranintl.com/images/ii/ii-logo-en.svg"})
        ET.SubElement(iranintl, "url").text = "https://www.iranintl.com/live"
        known.add(iranintl_id)

    emitted = 0
    placeholders = 0
    populated_channels = set()
    all_starts = []
    all_ends = []
    programmes_by_channel = {}

    iranintl_source_url = "https://raw.githubusercontent.com/SandObserver/live-tv-guide/main/output/iranintl.xml"
    try:
        iranintl_response = requests.get(iranintl_source_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=45)
        iranintl_response.raise_for_status()
        iranintl_root = ET.fromstring(iranintl_response.content)
        iranintl_rows = []
        for source_programme in iranintl_root.findall("programme"):
            if source_programme.get("channel") != "iranintl.iitv":
                continue
            cloned = ET.fromstring(ET.tostring(source_programme, encoding="utf-8"))
            cloned.set("channel", iranintl_id)
            start_text = cloned.get("start", "")[:14]
            end_text = cloned.get("stop", "")[:14]
            start_dt = datetime.strptime(start_text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            end_dt = datetime.strptime(end_text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            start_ts, end_ts = int(start_dt.timestamp()), int(end_dt.timestamp())
            if end_ts <= start_ts:
                continue
            tv.append(cloned)
            iranintl_rows.append((start_ts, end_ts, cloned))
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        if len(iranintl_rows) < 10:
            raise RuntimeError(f"Only {len(iranintl_rows)} Iran International programmes found; refusing incomplete import")
        iranintl_rows.sort(key=lambda row: (row[0], row[1]))
        programmes_by_channel[iranintl_id] = iranintl_rows
        populated_channels.add(iranintl_id)
        print(f"Imported {len(iranintl_rows)} Iran International programmes from {iranintl_source_url}")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        # Keep the rest of the EPG usable if this independent source is temporarily unavailable.
        print(f"WARNING: Could not import Iran International schedule: {exc}")

    # MBC Persia is present in the playlist, but the upstream XML feed has no real schedule for it.
    # Add its channel identity so IPTV clients can match the playlist entry; it will receive
    # the standard invisible placeholder because no programme data is available.
    mbc_id = "MBC.Persia.ir"
    if mbc_id not in known:
        mbc = ET.SubElement(tv, "channel", {"id": mbc_id})
        add_text(mbc, "display-name", "MBC Persia", "en")
        add_text(mbc, "display-name", "ام‌بی‌سی پرشیا", "fa")
        known.add(mbc_id)

    emitted = 0
    placeholders = 0
    populated_channels = set()
    all_starts = []
    all_ends = []
    programmes_by_channel = {}

    # Import the real MBC Persia schedule from the Shahid/Persiana XMLTV source.
    # The source identifies this channel as shahid-418308; remap it to the
    # playlist ID MBC.Persia.ir so the playlist and EPG match.
    mbc_source_url = "https://raw.githubusercontent.com/Samhouston010/persiana-tv-epg/main/persiana.xml"
    try:
        mbc_response = requests.get(mbc_source_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=45)
        mbc_response.raise_for_status()
        mbc_root = ET.fromstring(mbc_response.content)
        mbc_source_id = "shahid-418308"
        mbc_target_id = "MBC.Persia.ir"
        mbc_rows = []
        for source_programme in mbc_root.findall("programme"):
            if source_programme.get("channel") != mbc_source_id:
                continue
            cloned = ET.fromstring(ET.tostring(source_programme, encoding="utf-8"))
            cloned.set("channel", mbc_target_id)
            start_text = cloned.get("start", "")[:14]
            end_text = cloned.get("stop", "")[:14]
            start_dt = datetime.strptime(start_text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            end_dt = datetime.strptime(end_text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            start_ts, end_ts = int(start_dt.timestamp()), int(end_dt.timestamp())
            if end_ts <= start_ts:
                continue
            tv.append(cloned)
            mbc_rows.append((start_ts, end_ts, cloned))
            all_starts.append(start_ts)
            all_ends.append(end_ts)
            emitted += 1
        mbc_rows.sort(key=lambda row: (row[0], row[1]))
        programmes_by_channel[mbc_target_id] = mbc_rows
        if mbc_rows:
            populated_channels.add(mbc_target_id)
        print(f"Imported {len(mbc_rows)} MBC Persia programmes from {mbc_source_url}")
    except (requests.RequestException, ET.ParseError, TypeError, ValueError) as exc:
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
