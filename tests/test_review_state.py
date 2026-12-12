"""批阅页状态解析（写前判断与写后回读都用它）。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from xzp import lms  # noqa: E402

# 页面骨架照真实批阅页裁剪：form 里一个题目区块、逐题分输入、总分与状态隐藏域。
_UNGRADED = """
<form action="/mooc2-ans/work/library/save-review" id="form1" method="post">
  <input type="hidden" id="status" name="status" value="3">
  <input type="hidden" id="markType" name="markType" value="0">
  <input type="hidden" id="uploadTimeStamp" value="1700000000000">
  <input type="hidden" id="uploadEnc" value="abc123">
  <input type="hidden" name="perScore90000001" value="100">
  <input class="inputBranch questionScore" type="text" name="score90000001"
         id="score90000001" rid="90000001" placeholder="0-100">
  <input type="text" class="inputBranch" name="tmpscore" id="tmpscore" value="0">
</form>
"""

_GRADED = _UNGRADED.replace('id="status" name="status" value="3"',
                            'id="status" name="status" value="4"') \
    .replace('id="score90000001" rid="90000001" placeholder="0-100"',
             'id="score90000001" rid="90000001" placeholder="0-100" value="88"') \
    .replace('id="tmpscore" value="0"', 'id="tmpscore" value="88"')


class ParseReviewStateTest(unittest.TestCase):
    def test_ungraded_page(self) -> None:
        state = lms.parse_review_state(_UNGRADED)
        self.assertEqual(state.status, "3")
        self.assertEqual(state.question_score, "")
        self.assertEqual(state.question_rid, "90000001")
        self.assertEqual(state.upload_time_stamp, "1700000000000")
        self.assertEqual(state.upload_enc, "abc123")
        self.assertEqual(state.mark_type, "0")

    def test_graded_page(self) -> None:
        state = lms.parse_review_state(_GRADED)
        self.assertEqual(state.status, "4")
        self.assertEqual(state.question_score, "88")
        self.assertEqual(state.total_score, "88")

    def test_login_page_is_rejected(self) -> None:
        # 没有 save-review 表单 → 不是批阅页，必须报错而不是当成「未批」。
        with self.assertRaises(lms.LmsError):
            lms.parse_review_state("<html><body>用户登录</body></html>")


if __name__ == "__main__":
    unittest.main()
