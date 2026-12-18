"""Regression tests for payload-free held-claim scans and metadata updates."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from accounts.models import Client
from edi835.held_claims import (
    _candidate_rows,
    _mark_release_attempt,
    _reschedule_pending_duplicates_bulk,
    recent_sent_claim_history,
)
from edi835.long_hold_alerts import (
    _collect_overdue,
    _mark_alerted,
    mark_nonduplicate_holds_resolved_by_push,
)
from edi835.models import EDI835File, MIRClaim, MIRFile


class HeldScanMemoryTests(TestCase):
    now = datetime(2026, 9, 12, 12, tzinfo=timezone.utc)
    payload = "synthetic payload " * 16384

    def setUp(self):
        self.client_record = Client.objects.create(
            name="Synthetic client", client_code="SCAN-TEST", email="scan@example.com",
        )

    def source(self, filename, findings, *, content=None, age=9, ingestion_source="MANUAL"):
        # These are synthetic metadata fixtures, not valid EDI files. Skip
        # normalization on creation; the production metadata saves still fire signals.
        source = EDI835File(
            client=self.client_record, original_filename=filename, stored_filename=filename,
            input_file_content=self.payload if content is None else content,
            held_claims_count=len(findings), conversion_findings=findings,
            status="ARCHIVED", ingestion_source=ingestion_source,
        )
        EDI835File.objects.bulk_create([source])
        EDI835File.objects.filter(pk=source.pk).update(
            uploaded_at=self.now - timedelta(days=age),
            processing_completed_at=self.now - timedelta(days=age),
        )
        return source

    def duplicate(self, number, **overrides):
        return {
            "rule_code": "DUPLICATE_RECENT_MIR", "severity": "HOLD",
            "release_status": "HELD", "claim_index": "1", "claim_number": number,
            "eligible_send_at": (self.now - timedelta(days=1)).isoformat(),
            **overrides,
        }

    def nonduplicate(self, number, index="1"):
        return {"rule_code": "MP003", "severity": "HOLD", "claim_index": index,
                "claim_number": number, "reason": "Synthetic hold"}

    def pushed(self, number, *, sent_at=None, filename="pushed.835"):
        source = self.source(filename, [], age=1)
        mir = MIRFile.objects.create(
            source_835=source, client=self.client_record, mir_filename=filename + ".MIR",
            file_content=self.payload, file_hash="a" * 64, status="PUSHED",
        )
        sent_at = sent_at or self.now - timedelta(days=1)
        MIRFile.objects.filter(pk=mir.pk).update(updated_at=sent_at)
        mir.updated_at = sent_at
        MIRClaim.objects.create(
            mir_file=mir, claim_sequence=1, claim_control_number=f"{number:<17}REF001",
            header_raw="H" * 334, segment_data={"synthetic": "data"},
        )
        return mir

    def assert_payload_free_selects(self, queries):
        selects = []
        for query in queries.captured_queries:
            sql = query["sql"].upper()
            if sql.lstrip().startswith("SELECT"):
                projection = sql.split(" FROM ", 1)[0]
                selects.append(projection)
                for column in ('"INPUT_FILE_CONTENT"', '"FILE_CONTENT"', '"HEADER_RAW"', '"SEGMENT_DATA"'):
                    self.assertNotIn(column, projection, sql)
        self.assertTrue(selects, "Expected at least one SELECT")
        return selects

    def test_candidate_scan_does_not_fetch_content_or_clients(self):
        first = self.source("eligible.835", [self.duplicate("ELIGIBLE")])
        self.source("empty.835", [self.duplicate("EMPTY")], content="")
        whitespace = self.source("whitespace.835", [self.duplicate("SPACE")], content=" ")
        self.source("future.835", [self.duplicate("FUTURE", eligible_send_at=(self.now + timedelta(days=1)).isoformat())])
        self.source("retry.835", [self.duplicate("RETRY", release_status="RETRY", last_release_attempt_at=self.now.isoformat())])
        self.source("blocked.835", [self.duplicate("BLOCKED"), self.nonduplicate("BLOCKED")])
        with CaptureQueriesContext(connection) as queries:
            rows = _candidate_rows(self.now)
        self.assertEqual({r["source_id"] for r in rows}, {str(first.id), str(whitespace.id)})
        self.assertEqual(len(self.assert_payload_free_selects(queries)), 1)

    def test_recent_history_retains_latest_send_and_provenance(self):
        self.pushed("MATCH", sent_at=self.now - timedelta(days=2), filename="older.835")
        latest = self.pushed("MATCH")
        with CaptureQueriesContext(connection) as queries:
            history = recent_sent_claim_history(self.client_record, {"MATCH"}, now=self.now)
        self.assertEqual(history["MATCH"]["previous_mir_id"], str(latest.id))
        self.assertEqual(history["MATCH"]["previous_mir_filename"], latest.mir_filename)
        self.assertEqual(history["MATCH"]["previous_sent_at"], latest.updated_at)
        self.assertEqual(len(self.assert_payload_free_selects(queries)), 1)

    def test_overdue_scan_resolves_from_history_without_payload_queries(self):
        source = self.source("held.835", [self.nonduplicate("MATCH"), self.nonduplicate("OPEN", "2")])
        sent = self.pushed("MATCH")
        with CaptureQueriesContext(connection) as queries:
            grouped = _collect_overdue(self.now)
        items = grouped[str(self.client_record.id)]
        self.assertEqual([item["claim_number"] for item in items], ["OPEN"])
        self.assertEqual(len(self.assert_payload_free_selects(queries)), 3)
        source.refresh_from_db()
        self.assertEqual(source.held_claims_count, 1)
        self.assertEqual(source.conversion_findings[0]["hold_resolved_mir_filename"], sent.mir_filename)
        self.assertEqual(source.conversion_findings[0]["hold_resolved_source_835_filename"], "pushed.835")
        self.assertEqual(source.input_file_content, self.payload)
        with CaptureQueriesContext(connection) as queries:
            _mark_alerted(items, self.now)
        self.assertEqual(len(self.assert_payload_free_selects(queries)), 1)
        source.refresh_from_db()
        self.assertEqual(source.conversion_findings[1]["seven_day_hold_alert_count"], 1)

    @patch("admin_panel.email_service.send_client_email")
    def test_metadata_writes_keep_sftp_signals_and_original_payload(self, send_email):
        source = self.source("duplicate.835", [self.duplicate("MATCH")], ingestion_source="SFTP")
        with CaptureQueriesContext(connection) as queries:
            _reschedule_pending_duplicates_bulk(self.client_record, {"MATCH"}, self.now, "LAST.MIR")
            _mark_release_attempt(source.id, "1", status="RETRY", now=self.now, error="Synthetic retry")
        self.assertEqual(len(self.assert_payload_free_selects(queries)), 4)
        source.refresh_from_db()
        self.assertEqual(source.conversion_findings[0]["previous_mir_filename"], "LAST.MIR")
        self.assertEqual(source.conversion_findings[0]["last_release_error"], "Synthetic retry")
        self.assertEqual(source.input_file_content, self.payload)
        send_email.assert_not_called()

    def test_push_resolution_preserves_original_content(self):
        source = self.source("held.835", [self.nonduplicate("MATCH")])
        sent = self.pushed("MATCH")
        with CaptureQueriesContext(connection) as queries:
            resolved = mark_nonduplicate_holds_resolved_by_push(sent)
        self.assertEqual(resolved, 1)
        self.assertEqual(len(self.assert_payload_free_selects(queries)), 3)
        source.refresh_from_db()
        self.assertEqual(source.held_claims_count, 0)
        self.assertEqual(source.conversion_findings[0]["hold_resolved_mir_filename"], sent.mir_filename)
        self.assertEqual(source.input_file_content, self.payload)
