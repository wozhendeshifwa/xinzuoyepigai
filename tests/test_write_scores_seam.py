"""写分 UI seam 的离线行为：提交至多一次，结果只凭回读。"""

from __future__ import annotations

import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import write_scores  # noqa: E402
from xzp.config import Config  # noqa: E402
from xzp.lms import ReviewPageState  # noqa: E402


class FakeReviewPage:
    def __init__(self, before: ReviewPageState | None,
                 after: ReviewPageState | None = None, *, total: str = "88",
                 submit_error: str = ""):
        self.before = before
        self.after = after
        self.total = total
        self.submit_error = submit_error
        self.calls: list[str] = []

    def read(self) -> ReviewPageState | None:
        self.calls.append("read")
        return self.before

    def set_score_and_read_total(self, score: int) -> str:
        self.calls.append(f"prepare:{score}")
        return self.total

    def submit_once(self) -> str:
        self.calls.append("submit")
        return self.submit_error

    def read_back(self) -> ReviewPageState:
        self.calls.append("read_back")
        assert self.after is not None
        return self.after


class WriteOneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = Config(course_id="1", clazz_id="2", cpi="3", work_dir=Path("unused"))

    def run_with(self, page: FakeReviewPage, *, dry_run: bool = False) -> tuple[str, str]:
        @contextmanager
        def factory(session, url):
            self.assertIn("workId=", url)
            yield page

        return write_scores.write_one(
            mock.Mock(), self.cfg, "123", "456", 88,
            dry_run=dry_run, page_factory=factory)

    def test_already_reviewed_is_not_submitted_again(self) -> None:
        page = FakeReviewPage(ReviewPageState(status="4", question_score="88"))
        verdict, _ = self.run_with(page)
        self.assertEqual(verdict, "confirmed")
        self.assertEqual(page.calls, ["read"])

    def test_dry_run_reads_without_preparing_or_submitting(self) -> None:
        page = FakeReviewPage(ReviewPageState(status="3"))
        verdict, _ = self.run_with(page, dry_run=True)
        self.assertEqual(verdict, "dry_run")
        self.assertEqual(page.calls, ["read"])

    def test_already_reviewed_zero_needs_matching_score(self) -> None:
        page = FakeReviewPage(ReviewPageState(status="4", question_score="90"))

        @contextmanager
        def factory(session, url):
            yield page

        verdict, _ = write_scores.write_one(
            mock.Mock(), self.cfg, "123", "456", 0,
            dry_run=False, page_factory=factory)
        self.assertEqual(verdict, "exception")
        self.assertEqual(page.calls, ["read"])

    def test_wrong_computed_total_prevents_submit(self) -> None:
        page = FakeReviewPage(ReviewPageState(status="3"), total="0")
        verdict, _ = self.run_with(page)
        self.assertEqual(verdict, "exception")
        self.assertEqual(page.calls, ["read", "prepare:88"])

    def test_submit_error_still_reads_back_once(self) -> None:
        page = FakeReviewPage(ReviewPageState(status="3"),
                              ReviewPageState(status="4", question_score="88"),
                              submit_error="timeout")
        verdict, _ = self.run_with(page)
        self.assertEqual(verdict, "confirmed")
        self.assertEqual(page.calls, ["read", "prepare:88", "submit", "read_back"])

    def test_readback_mismatch_is_not_confirmed(self) -> None:
        page = FakeReviewPage(ReviewPageState(status="3"),
                              ReviewPageState(status="4", question_score="90"))
        verdict, _ = self.run_with(page)
        self.assertEqual(verdict, "exception")
        self.assertEqual(page.calls.count("submit"), 1)


class BrowserReviewPageTests(unittest.TestCase):
    def test_submit_is_not_retried_and_readback_uses_fresh_page(self) -> None:
        session = mock.Mock()
        page = write_scores.BrowserReviewPage(session, "https://example.test/review")
        page.tab = 7
        with (mock.patch.object(write_scores.browser, "click_selector",
                                side_effect=write_scores.browser.BskError("timeout")) as click,
              mock.patch.object(write_scores.browser, "close_tab") as close,
              mock.patch.object(write_scores, "_read_back",
                                return_value=ReviewPageState(status="4", question_score="88")) as back,
              mock.patch.object(write_scores.time, "sleep") as sleep):
            error = page.submit_once()
            observed = page.read_back()

        self.assertEqual(error, "timeout")
        click.assert_called_once_with(session, 7, write_scores.SUBMIT_BUTTON, retries=0)
        close.assert_called_once_with(session, 7)
        sleep.assert_called_once_with(6)
        back.assert_called_once_with(session, "https://example.test/review")
        self.assertEqual(observed.question_score, "88")


if __name__ == "__main__":
    unittest.main()
