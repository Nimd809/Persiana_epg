import unittest
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from generate_epg import normalize_rows, parse_persiana_api_timestamps, parse_xmltv_timestamp, xmltv_time


class PersianaTimeTests(unittest.TestCase):
    def epoch(self, value):
        return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp())

    def test_api_unix_timestamp_is_canonical(self):
        item = {"start": 1230, "end": 1288, "startsAt": self.epoch("2026-12-02T20:30:00"), "endsAt": self.epoch("2026-12-02T21:28:00")}
        self.assertEqual(parse_persiana_api_timestamps(item), (item["startsAt"], item["endsAt"]))

    def test_api_clock_fields_do_not_shift_instant(self):
        item = {"start": 0, "end": 0, "startsAt": self.epoch("2026-12-02T20:30:00"), "endsAt": self.epoch("2026-12-02T21:28:00")}
        self.assertEqual(parse_persiana_api_timestamps(item), (item["startsAt"], item["endsAt"]))

    def test_programme_crossing_midnight_keeps_real_instants(self):
        item = {"start": 1380, "end": 40, "startsAt": self.epoch("2026-12-02T23:00:00"), "endsAt": self.epoch("2026-12-03T00:40:00")}
        self.assertEqual(parse_persiana_api_timestamps(item), (item["startsAt"], item["endsAt"]))

    def test_rejects_missing_invalid_or_millisecond_timestamps(self):
        invalid = [{"startsAt": 100, "endsAt": 100}, {"startsAt": 200, "endsAt": 100}, {"startsAt": 100}, {"startsAt": 1800000000000, "endsAt": 1800000001000}]
        for item in invalid:
            with self.assertRaises(ValueError):
                parse_persiana_api_timestamps(item)

    def test_xmltv_time_uses_iran_local_date_at_midnight(self):
        instant = self.epoch("2026-12-02T20:30:00")
        self.assertEqual(xmltv_time(instant), "20261203033000 +0330")

    def test_xmltv_time_preserves_the_original_instant(self):
        for value in ("2026-12-02T20:30:00", "2026-12-03T00:00:00", "2026-07-02T19:30:00"):
            instant = self.epoch(value)
            self.assertEqual(parse_xmltv_timestamp(xmltv_time(instant)), instant + 12600)

    def test_normalize_rows_writes_iran_time_to_both_boundaries(self):
        instant = self.epoch("2026-12-02T20:30:00")
        node = ET.Element("programme")
        ET.SubElement(node, "title").text = "Midnight"
        rows = normalize_rows([(instant, instant + 3600, node)])
        self.assertEqual(rows[0][2].get("start"), "20261203033000 +0330")
        self.assertEqual(rows[0][2].get("stop"), "20261203043000 +0330")

    def test_overlap_truncates_previous_entry_without_reopening_it(self):
        a = ET.Element("programme")
        ET.SubElement(a, "title").text = "A"
        b = ET.Element("programme")
        ET.SubElement(b, "title").text = "B"
        rows = normalize_rows([(100, 300, a), (200, 400, b)])
        self.assertEqual([(s, e) for s, e, _ in rows], [(100, 200), (200, 400)])

if __name__ == "__main__":
    unittest.main()
