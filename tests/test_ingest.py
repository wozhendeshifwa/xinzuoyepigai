"""通过单份取数 interface 验证 manifest 结果，不接入学习通。"""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import xzp  # noqa: E402
from xzp import ingest, lms  # noqa: E402


def _row() -> lms.SubmissionRow:
    return lms.SubmissionRow(
        name="学生姓名", student_no="123456789", submit_time="2026-12-13 09:00",
        status="待批", answer_id="answer-1", work_id="work-1")


class IngestSubmissionTests(unittest.TestCase):
    def test_missing_attachment_is_recorded_without_identity(self) -> None:
        api = mock.Mock()
        api.get_answer_attachment.return_value = []
        with tempfile.TemporaryDirectory() as tmp:
            record = ingest.ingest_submission(api, _row(), Path(tmp))
        self.assertEqual(record["reason"], "no_attachment")
        self.assertNotIn("name", record)
        self.assertNotIn("student_no", record)
        api.download_pdf.assert_not_called()

    def test_download_failure_is_recorded_for_one_submission(self) -> None:
        api = mock.Mock()
        api.get_answer_attachment.return_value = [lms.Attachment("oid", "a.pdf")]
        api.download_pdf.side_effect = OSError("download failed")
        with tempfile.TemporaryDirectory() as tmp:
            record = ingest.ingest_submission(api, _row(), Path(tmp))
        self.assertFalse(record["ok"])
        self.assertEqual(record["reason"], "OSError")

    def test_success_has_page_count_and_attachment_size(self) -> None:
        api = mock.Mock()
        api.get_answer_attachment.return_value = [lms.Attachment("oid", "a.pdf")]

        def download(objectid: str, path: Path) -> None:
            self.assertEqual(objectid, "oid")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"%PDF-fake")

        api.download_pdf.side_effect = download
        fake_pdf = types.ModuleType("xzp.pdf")
        fake_pdf.render_pages = mock.Mock(return_value=[Path("p01.png"), Path("p02.png")])
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(xzp, "pdf", fake_pdf, create=True), \
             mock.patch.dict(sys.modules, {"xzp.pdf": fake_pdf}):
            root = Path(tmp)
            record = ingest.ingest_submission(api, _row(), root)
            fake_pdf.render_pages.assert_called_once_with(
                root / "answer-1.pdf", root / "answer-1_pages")
        self.assertTrue(record["ok"])
        self.assertEqual(record["pages"], 2)
        self.assertEqual(record["pdf_bytes"], len(b"%PDF-fake"))
        self.assertNotIn("name", record)
        self.assertNotIn("student_no", record)


if __name__ == "__main__":
    unittest.main()
