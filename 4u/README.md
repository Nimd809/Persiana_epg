# 4U XMLTV

Standalone XMLTV feed for the 4U channel only.

- Source: https://4utv.tv/
- XMLTV channel ID: `4U.ir`
- Output: `4u/4U.xml`
- Time zone: Asia/Tehran (serialized as UTC in XMLTV)
- Scheduled refresh: every 6 hours

The collector is intentionally conservative. It only emits programme entries when the official page provides an explicit date including its year, at least two start times (so the stop time can be derived from the next start), and programme titles. It does not invent programme durations, dates, gaps, or placeholder entries.

The official page currently exposes a featured schedule item with a day/month and start time, but not a year or a complete sequence of programme times. Until the source publishes sufficient information, the feed contains the 4U channel declaration without fabricated listings.

Raw feed (after the first workflow run):
`https://raw.githubusercontent.com/Nimd809/Persiana_epg/main/4u/4U.xml`
