import json
import os
import sys
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

import requests
from bs4 import BeautifulSoup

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


def normalize_digits(value):
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value).translate(table)

def nearest_schedule_container(node, time_pattern, duration_required=False):
    for parent in [node, *list(node.parents)[:8]]:
        text = parent.get_text(" ", strip=True)
        if len(re.findall(time_pattern, normalize_digits(text))) != 1:
            continue
        if duration_required and not re.search(r"\b\d{2}:\d{2}:\d{2}\b", text):
            continue
        return parent
    return None

def append_external_programme(tv, channel_id, start_dt, end_dt, title, description=""):
    if end_dt <= start_dt or not title:
        return None
    node = ET.SubElement(tv, "programme", {
        "start": start_dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000"),
        "stop": end_dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S +0000"),
        "channel": channel_id,
    })
    language = "fa" if re.search(r"[\u0600-\u06FF]", title) else "en"
    add_text(node, "title", title, language)
    add_text(node, "desc", description, language)
    return node

def import_voa_schedule(tv, channel_id):
    url = "https://ir.voanews.com/schedule/tv/86"
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; PersianaEPG/1.0)"}, timeout=45)
    response.raise_for_status()
    soup = BeautifulSoup(response.content, "html.parser")
    tehran = ZoneInfo("Asia/Tehran")
    schedule_date = datetime.now(tehran).date()
    time_pattern = r"(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})"
    rows = []
    seen = set()
    for heading in soup.find_all(["h2", "h3", "h4", "h5"]):
        title = heading.get_text(" ", strip=True)
        if not title or title in {"مشترک شوید", "عضویت"}:
            continue
        container = nearest_schedule_container(heading, time_pattern)
        if container is None:
            continue
        text = normalize_digits(container.get_text(" ", strip=True))
        match = re.search(time_pattern, text)
        if not match:
            continue
        key = (match.group(1), match.group(2), title)
        if key in seen:
            continue
        seen.add(key)
        sh, sm = map(int, match.group(1).split(":"))
        eh, em = map(int, match.group(2).split(":"))
        start = datetime.combine(schedule_date, datetime.min.time(), tzinfo=tehran).replace(hour=sh, minute=sm)
        end = datetime.combine(schedule_date, datetime.min.time(), tzinfo=tehran).replace(hour=eh, minute=em)
        if end <= start:
            end += timedelta(days=1)
        description = ""
        for paragraph in container.find_all("p"):
            candidate = paragraph.get_text(" ", strip=True)
            if candidate and candidate != title and not re.search(time_pattern, normalize_digits(candidate)):
                description = candidate
                break
        node = append_external_programme(tv, channel_id, start, end, title, description)
        if node is not None:
            rows.append((int(start.timestamp()), int(end.timestamp()), node))
    if len(rows) < 4:
        raise RuntimeError(f"Only {len(rows)} VOA schedule entries parsed; refusing incomplete import")
    rows.sort(key=lambda row: (row[0], row[1]))
    print(f"Imported {len(rows)} VOA Persian programmes from {url}")
    return rows





def import_bbc_persian_schedule(tv, channel_id):
    # BBC Persian publishes a weekly non-news programme timetable in Tehran time.
    # Prefer the BBC page; use a read-only mirror only if the BBC blocks the runner.
    urls = [
        "https://www.bbc.com/persian/articles/c5yvr1q2ejno",
        "https://bbcinsight.pages.dev/persian/articles/c5yvr1q2ejno",
    ]
    soup = None
    source_url = None
    last_error = None
    for url in urls:
        try:
            response = requests.get(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.8",
            }, timeout=30)
            response.raise_for_status()
            candidate = BeautifulSoup(response.content, "html.parser")
            page_text = candidate.get_text(" ", strip=True)
            if "آپارات" not in page_text or "تماشا" not in page_text or "کلیک" not in page_text:
                raise RuntimeError("BBC Persian weekly schedule headings were not found")
            soup = candidate
            source_url = url
            break
        except Exception as exc:
            last_error = exc
    if soup is None:
        raise RuntimeError(f"BBC Persian weekly schedule page unavailable: {last_error}")

    text_lines = [normalize_digits(line.strip()) for line in soup.get_text("\n", strip=True).splitlines() if line.strip()]
    programme_names = {
        "آپارات": "آپارات",
        "تماشا": "تماشا",
        "کلیک": "کلیک",
        "موسیقی": "موسیقی",
        "۳۷ درجه": "۳۷ درجه",
        "37 درجه": "۳۷ درجه",
    }
    weekday_map = {
        "دوشنبه": 0, "سه‌شنبه": 1, "سه شنبه": 1, "چهارشنبه": 2,
        "پنجشنبه": 3, "جمعه": 4, "شنبه": 5, "یکشنبه": 6,
    }
    time_re = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)")
    schedule = []
    current_program = None
    for line in text_lines:
        heading = line.strip()
        if heading in programme_names:
            current_program = programme_names[heading]
            continue
        if current_program is None or "باز پخش" in line or "مشاهده برنامه" in line:
            continue
        times = [(int(h), int(m)) for h, m in time_re.findall(line)]
        if not times:
            continue
        if "اولین چهارشنبه هر ماه" in line:
            schedule.append((current_program, "monthly_first_wednesday", times))
            continue
        day_name = next((name for name in sorted(weekday_map, key=len, reverse=True) if line.startswith(name)), None)
        if day_name:
            schedule.append((current_program, weekday_map[day_name], times))

    if len(schedule) < 10:
        raise RuntimeError(f"Only {len(schedule)} BBC Persian weekly schedule rules parsed")

    tehran = ZoneInfo("Asia/Tehran")
    today = datetime.now(tehran).date()
    rows = []
    for offset in range(8):
        day = today + timedelta(days=offset)
        for title, day_rule, times in schedule:
            if day_rule == "monthly_first_wednesday":
                if day.weekday() != 2 or day.day > 7:
                    continue
                # The published line lists two transmission times, not one four-hour duration.
                for start_h, start_m in times:
                    start_dt = datetime.combine(day, datetime.min.time(), tzinfo=tehran).replace(hour=start_h, minute=start_m)
                    end_dt = start_dt + timedelta(minutes=60)
                    node = append_external_programme(tv, channel_id, start_dt, end_dt, title)
                    if node is not None:
                        rows.append((int(start_dt.timestamp()), int(end_dt.timestamp()), node))
                continue
            if day.weekday() != day_rule:
                continue
            for hour, minute in times:
                try:
                    start_dt = datetime.combine(day, datetime.min.time(), tzinfo=tehran).replace(hour=hour, minute=minute)
                except ValueError:
                    continue
                # The BBC article publishes start times, not durations. Use conservative
                # EPG slot lengths: 60 min for feature strands, 30 min for short magazine shows.
                duration = 60 if title == "۳۷ درجه" else 30
                end_dt = start_dt + timedelta(minutes=duration)
                node = append_external_programme(tv, channel_id, start_dt, end_dt, title)
                if node is not None:
                    rows.append((int(start_dt.timestamp()), int(end_dt.timestamp()), node))

    unique = {}
    for row in rows:
        unique[(row[0], row[1], row[2].findtext("title") or "")] = row
    rows = sorted(unique.values(), key=lambda row: (row[0], row[1]))
    # The BBC page publishes start times but not durations. Keep slots conservative and
    # resolve conflicts by trimming the earlier estimated slot; drop it if less than 15m remains.
    conflict_free = []
    for index, row in enumerate(rows):
        start_ts, end_ts, node = row
        if index + 1 < len(rows) and end_ts > rows[index + 1][0]:
            next_start = rows[index + 1][0]
            if next_start - start_ts < 15 * 60:
                print(f"WARNING: Skipping overlapping short BBC Persian slot: {node.findtext('title')} at {start_ts}")
                tv.remove(node)
                continue
            end_ts = next_start
            node.set("stop", datetime.fromtimestamp(end_ts, timezone.utc).strftime("%Y%m%d%H%M%S +0000"))
        conflict_free.append((start_ts, end_ts, node))
    rows = conflict_free
    if len(rows) < 5:
        raise RuntimeError(f"Only {len(rows)} BBC Persian programme slots generated for the next 8 days")
    print(f"Imported {len(rows)} BBC Persian non-news programme slots from {source_url}; schedule times are Tehran local time")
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

    # Iran International uses the same tvg-id in our playlist and the upstream XMLTV feed.
    iranintl_id = "iranintl.iitv"
    if iranintl_id not in known:
        iranintl = ET.SubElement(tv, "channel", {"id": iranintl_id})
        add_text(iranintl, "display-name", "Iran International", "en")
        add_text(iranintl, "display-name", "ایران اینترنشنال", "fa")
        ET.SubElement(iranintl, "icon", {"src": "https://www.iranintl.com/images/ii/ii-logo-en.svg"})
        ET.SubElement(iranintl, "url").text = "https://www.iranintl.com/live"
        known.add(iranintl_id)

    # MBC Persia is present in the playlist, but the upstream XML feed has no real schedule for it.
    # Add its channel identity so IPTV clients can match the playlist entry; it will receive
    # the standard invisible placeholder because no programme data is available.
    mbc_id = "MBC.Persia.ir"
    if mbc_id not in known:
        mbc = ET.SubElement(tv, "channel", {"id": mbc_id})
        add_text(mbc, "display-name", "MBC Persia", "en")
        add_text(mbc, "display-name", "ام‌بی‌سی پرشیا", "fa")
        known.add(mbc_id)


    # Match the playlist IDs exactly; BBC here is BBC Persian, not BBC News English.
    for channel_id, english_name, persian_name in [
        ("VOAFarsi.us", "VOA Persian", "صدای آمریکا فارسی"),
        ("BBCPersian.uk", "BBC Persian", "بی‌بی‌سی فارسی"),
    ]:
        if channel_id not in known:
            channel_node = ET.SubElement(tv, "channel", {"id": channel_id})
            add_text(channel_node, "display-name", english_name, "en")
            add_text(channel_node, "display-name", persian_name, "fa")
            known.add(channel_id)

    emitted = 0
    placeholders = 0
    populated_channels = set()
    all_starts = []
    all_ends = []
    programmes_by_channel = {}

    # Import the official Iran International schedule from its automatically refreshed XMLTV feed.
    iranintl_source_url = "https://raw.githubusercontent.com/SandObserver/live-tv-guide/main/output/iranintl.xml"
    try:
        iranintl_response = requests.get(iranintl_source_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=45)
        iranintl_response.raise_for_status()
        iranintl_root = ET.fromstring(iranintl_response.content)
        iranintl_rows = []
        for source_programme in iranintl_root.findall("programme"):
            if source_programme.get("channel") != iranintl_id:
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
        print(f"WARNING: Could not import Iran International schedule: {exc}")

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


    # Import VOA Persian's official daily schedule (times published in Tehran time).
    try:
        voa_rows = import_voa_schedule(tv, "VOAFarsi.us")
        programmes_by_channel["VOAFarsi.us"] = voa_rows
        populated_channels.add("VOAFarsi.us")
        all_starts.extend(row[0] for row in voa_rows)
        all_ends.extend(row[1] for row in voa_rows)
        emitted += len(voa_rows)
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        print(f"WARNING: Could not import VOA Persian schedule: {exc}")

    # Import BBC Persian from the structured BBC iPlayer TV guide when available.
    try:
        bbc_rows = import_bbc_persian_schedule(tv, "BBCPersian.uk")
        programmes_by_channel["BBCPersian.uk"] = bbc_rows
        populated_channels.add("BBCPersian.uk")
        all_starts.extend(row[0] for row in bbc_rows)
        all_ends.extend(row[1] for row in bbc_rows)
        emitted += len(bbc_rows)
    except (requests.RequestException, ET.ParseError, TypeError, ValueError, RuntimeError) as exc:
        print(f"WARNING: Could not import BBC Persian schedule: {exc}")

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
