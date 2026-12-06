import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import meeting_schedule as schedule
import meeting_sync


class MeetingScheduleTest(unittest.TestCase):
    def test_windows_across_midnight_in_local_timezone(self):
        midnight = datetime(2026, 6, 9, 15, tzinfo=timezone.utc)
        config = schedule.validate_schedule({"start": "23:00", "end": "00:30"})
        self.assertTrue(schedule.in_window(config, midnight))
        self.assertFalse(schedule.in_window(config, midnight + timedelta(minutes=30)))
        self.assertTrue(schedule.in_window({**config, "end": "23:00"}, midnight))
        with self.assertRaises(ValueError):
            schedule.validate_schedule({"timezone": "invalid/timezone"})

    def test_each_provider_reserves_its_own_interval(self):
        now = datetime(2026, 6, 9, 2, tzinfo=timezone.utc)
        config = {"enabled": True, "schedule": schedule.validate_schedule({})}
        with tempfile.TemporaryDirectory() as folder, patch.object(schedule.engine, "STATE_DIR", Path(folder)), \
                patch.object(meeting_sync, "_load", side_effect=lambda p: {**config, "enabled": p != "readray"}), \
                patch.object(meeting_sync, "run_sync", side_effect=lambda p: p) as run:
            self.assertEqual(schedule.run_due(now, "tiro"), ["tiro"])
            self.assertEqual(schedule.run_due(now + timedelta(minutes=1)), ["callabo"])
            self.assertEqual(schedule.run_due(now + timedelta(minutes=29)), [])
            self.assertEqual(schedule.run_due(now + timedelta(minutes=30), "tiro"), ["tiro"])
            self.assertEqual(run.call_count, 3)
