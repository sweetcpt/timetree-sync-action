import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from public_sync import fetch_events, normalize, sync_one  # noqa: E402
import public_sync  # noqa: E402
from gcalendar import GoogleCalendarClient  # noqa: E402


class TestPublicSync(unittest.TestCase):
    @patch("gcalendar.client.build")
    def test_client_accepts_short_lived_access_token(self, build):
        client = GoogleCalendarClient.from_access_token("test-token")
        self.assertIs(client._service, build.return_value)
        self.assertEqual(build.call_args.kwargs["credentials"].token, "test-token")

    @patch("public_sync.GoogleCalendarClient.from_access_token")
    def test_sync_uses_workflow_access_token(self, create):
        with patch.dict("os.environ", {"GOOGLE_ACCESS_TOKEN": "test-token"}, clear=True):
            self.assertIs(public_sync.google_client(), create.return_value)
        create.assert_called_once_with("test-token")

    def test_source_selection_is_exact_and_rejects_unknown(self):
        sources = [{"code": "a"}, {"code": "b"}]
        self.assertEqual(public_sync.select_sources(sources, "b"), [{"code": "b"}])
        with self.assertRaises(ValueError):
            public_sync.select_sources(sources, "unknown")

    def raw(self):
        return {"id": 123, "title": "Live", "start_at": 1796112000000,
                "end_at": 1796112000000, "all_day": True}

    def test_stable_identity_and_all_day(self):
        first = normalize(self.raw(), "one", "Group")
        self.assertEqual(first["id"], normalize(self.raw(), "one", "Group")["id"])
        self.assertNotEqual(first["id"], normalize(self.raw(), "two", "Group")["id"])
        self.assertGreater(first["end"]["date"], first["start"]["date"])

    def test_recurring_events_keep_rrule(self):
        raw = self.raw()
        raw["recurrences"] = ["RRULE:FREQ=WEEKLY;UNTIL=20261231"]
        self.assertEqual(normalize(raw, "one", "Group")["recurrence"], raw["recurrences"])

    def test_timed_recurrence_until_is_utc(self):
        raw = self.raw()
        raw.update(all_day=False, recurrences=["RRULE:FREQ=WEEKLY;UNTIL=20261231"],
                   until_at=1798761599000)
        recurrence = normalize(raw, "one", "Group")["recurrence"][0]
        self.assertIn("UNTIL=20261231T235959Z", recurrence)

    def test_pagination_failure(self):
        session = Mock()
        session.get.return_value.json.return_value = {
            "public_events": [], "paging": {"next": True}}
        with self.assertRaises(ValueError):
            fetch_events(session, "one")

    def test_no_deletes_and_idempotency(self):
        google = Mock()
        body = normalize(self.raw(), "one", "Group")
        google.list_events.return_value = [body, {"id": "native"}]
        sync_one(google, "target", "one", {body["id"]: body})
        google.list_events.assert_called_once_with("target", single_events=False)
        google.create_event.assert_not_called()
        google.update_event.assert_not_called()
        sync_one(google, "target", "one", {})
        google.delete_event.assert_not_called()


if __name__ == "__main__":
    unittest.main()
