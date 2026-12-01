from __future__ import annotations

import threading
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

from autoquiz.browser import BrowserError, BrowserStopped
from autoquiz.final_exam import ChaoxingCourseBrowser, FinalExamBrowser, run_final_exam


URL = "https://mooc1.chaoxing.com/exam-ans/exam/test/examcode/examnotes?examId=synthetic"
PAGE = """
<!doctype html><html lang="zh"><meta charset="utf-8">
<section id="notes">
  <p>考试时长（分钟） 60 分钟</p>
  <p>考试说明</p>
  <label><input type="checkbox" id="agree">我已阅读并同意</label>
  <button onclick="offerEntry()">进入考试</button>
</section>
<div id="confirm" role="dialog" hidden>
  <p>进入考试后开始计时，确认进入考试？</p>
  <button onclick="this.parentElement.hidden=true">取消</button>
  <button onclick="openExam()">进入考试</button>
</div>
<section id="exam" hidden>
  <aside>姓名：合成学生　学号：合成编号　题量：3</aside>
  <main id="question"></main>
  <button id="next" onclick="next()">下一题</button>
  <button onclick="submitClicks++">交卷</button>
</section>
<script>
let offered=0, entered=0, nextClicks=0, submitClicks=0, writes=0, number=0, jumpBy=1;
const questions=[
  ['单选题','合成单选题干',['选项一','选项二']],
  ['多选题','合成多选题干，请选择两项',['选项甲','选项乙','选项丙']],
  ['判断题','合成判断题干',['正确','错误']],
];
window.offerEntry=()=>{
  if (!document.querySelector('#agree').checked) throw Error('agreement missing');
  offered++;
  document.querySelector('#confirm').hidden=false;
};
window.openExam=()=>{
  if (document.querySelector('#confirm').hidden) throw Error('confirmation missing');
  entered++;
  document.querySelector('#notes').hidden=true;
  document.querySelector('#confirm').hidden=true;
  document.querySelector('#exam').hidden=false;
  show(1);
};
window.show=n=>{
  number=n;
  const [kind,stem,choices]=questions[n-1];
  const body=document.querySelector('#question');
  const options=choices.map((text,i)=>{
    const letter='ABC'[i];
    if (kind==='多选题') return '<div class="option" role="checkbox" aria-checked="false" '+
      'onclick="writes++;this.setAttribute(\\'aria-checked\\',this.getAttribute(\\'aria-checked\\')!==\\'true\\')">'+
      '<span class="option-letter">'+letter+'</span>'+text+'</div>';
    const prefix=kind==='判断题'?'':'<span class="option-letter">'+letter+'</span> ';
    return '<li><label><input type="radio" name="choice" onclick="writes++">'+prefix+text+'</label></li>';
  }).join('');
  body.innerHTML='<article class="questionLi"><div class="mark_name">'+n+'. （'+kind+'，1.0 分）</div>'+
    '<p>'+stem+'</p><div data-watermark>合成学生 合成编号</div><ul>'+options+'</ul></article>';
  document.querySelector('#next').hidden=n===questions.length;
};
window.next=()=>{
  nextClicks++;
  document.querySelector('#question').innerHTML='';
  setTimeout(()=>show(number+jumpBy),120);
};
</script></html>
"""


class FinalExamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manager = sync_playwright().start()
        cls.browser = cls.manager.chromium.launch(channel="msedge", headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.manager.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.page.context.route("https://mooc1.chaoxing.com/**", lambda route: route.fulfill(
            body=PAGE, content_type="text/html; charset=utf-8"))
        self.page.goto(URL)
        self.stop = threading.Event()
        self.adapter = FinalExamBrowser(stop_event=self.stop)
        self.adapter.page = self.page
        self.messages = []
        self.calls = []

    def tearDown(self):
        self.page.context.close()

    def solve(self, quiz):
        self.assertEqual(quiz.structural_issues(), [])
        self.assertEqual(quiz.total, 1)
        question = quiz.questions[0]
        self.assertNotIn("合成学生", question.stem)
        self.assertNotIn("合成编号", question.stem)
        self.calls.append((question.kind.value, question.stem))
        answers = {"单选题": "B", "多选题": "AC", "判断题": "B"}
        return {1: answers[question.kind.value]}

    def run_exam(self, *, dry_run=False):
        with patch("autoquiz.final_exam._WAIT_SECONDS", 3):
            return run_final_exam(self.adapter, self, dry_run=dry_run, logger=self.messages.append)

    def test_second_confirmation_then_three_separate_solver_requests_without_hand_in(self):
        result = self.run_exam()
        self.assertEqual(result["status"], "exam_filled")
        self.assertEqual(self.calls, [("单选题", "合成单选题干"), ("多选题", "合成多选题干，请选择两项"),
                                      ("判断题", "合成判断题干")])
        self.assertEqual(self.page.evaluate("[offered,entered,nextClicks,submitClicks,writes,number]"), [1,1,2,0,4,3])

    def test_test_mode_recognizes_notes_and_existing_modal_without_starting_timer(self):
        self.assertEqual(self.run_exam(dry_run=True)["status"], "exam_ready")
        self.page.locator("#agree").check()
        self.page.get_by_role("button", name="进入考试").click()
        self.assertEqual(self.run_exam(dry_run=True)["status"], "exam_ready")
        self.assertEqual(self.page.evaluate("[offered,entered,writes,submitClicks]"), [1,0,0,0])
        self.assertEqual(self.calls, [])

    def test_starting_with_confirmation_visible_does_not_click_the_background_button(self):
        self.page.locator("#agree").check()
        self.page.get_by_role("button", name="进入考试").click()
        self.assertEqual(self.run_exam()["status"], "exam_filled")
        self.assertEqual(self.page.evaluate("[offered,entered,submitClicks]"), [1,1,0])

    def test_chaoxing_agreement_icon_and_disabled_entry_state(self):
        self.page.evaluate("""() => {
          const agreement = document.createElement('div');
          agreement.className = 'face_agreement';
          agreement.setAttribute('role','radio');
          agreement.innerHTML = '<i class="agree_check"></i><span>我已阅读并同意</span>';
          document.querySelector('#notes label').replaceWith(agreement);
          const enter = document.querySelector('#notes button');
          enter.className = 'entrybtn opa40';
          agreement.onclick = () => {
            agreement.querySelector('i').className = 'agree_checked';
            setTimeout(() => enter.classList.remove('opa40'), 180);
          };
          enter.onclick = () => {
            if (enter.classList.contains('opa40')) throw Error('entry still disabled');
            offered++;
            document.querySelector('#confirm').hidden = false;
          };
        }""")
        self.assertEqual(self.run_exam(dry_run=True)["status"], "exam_ready")
        self.assertTrue(self.page.locator(".entrybtn").evaluate("el => el.classList.contains('opa40')"))
        self.assertEqual(self.run_exam()["status"], "exam_filled")
        self.assertEqual(self.page.evaluate("[offered,entered,submitClicks]"), [1,1,0])

    def test_entering_exam_in_new_tab_tracks_the_real_popup(self):
        paper = "https://mooc1.chaoxing.com/exam-ans/exam/test/paper?examId=synthetic"
        self.page.context.route(paper, lambda route: route.fulfill(
            body=PAGE + "<script>document.querySelector('#confirm').hidden=false;openExam();</script>",
            content_type="text/html; charset=utf-8"))
        self.page.locator("#confirm").get_by_text("进入考试", exact=True).evaluate(
            "(button, url) => {button.onclick=()=>window.open(url, '_blank');}", paper)
        self.assertEqual(self.run_exam()["status"], "exam_filled")
        self.assertEqual(self.adapter.page.url, paper)
        self.assertEqual(self.adapter.page.evaluate("[number,writes,nextClicks,submitClicks]"), [3,4,2,0])

    def test_in_progress_preview_only_reads_current_question(self):
        self.page.evaluate("() => { document.querySelector('#agree').checked = true; offerEntry();openExam();show(2); }")
        self.assertEqual(self.run_exam(dry_run=True)["status"], "exam_preview")
        self.assertEqual(self.calls, [("多选题", "合成多选题干，请选择两项")])
        self.assertEqual(self.page.evaluate("[number,writes,nextClicks,submitClicks]"), [2,0,0,0])

    def test_unexpected_question_number_pauses_after_first_question(self):
        self.page.evaluate("jumpBy=2")
        with self.assertRaisesRegex(BrowserError, "第 2 题未显示"):
            self.run_exam()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.page.evaluate("[writes,nextClicks,submitClicks]"), [1,1,0])

    def test_stop_during_solver_never_fills_or_moves_to_next_question(self):
        self.solve = lambda _quiz: self.stop.set() or {1: "B"}
        with self.assertRaises(BrowserStopped):
            self.run_exam()
        self.assertEqual(self.page.evaluate("[number,writes,nextClicks,submitClicks]"), [1,0,0,0])

    def test_question_changed_while_waiting_for_api_never_receives_that_answer(self):
        def solve(_quiz):
            self.page.evaluate("show(2)")
            return {1: "B"}

        self.solve = solve
        with self.assertRaisesRegex(BrowserError, "第 1 题或选项已变化"):
            self.run_exam()
        self.assertEqual(self.page.evaluate("[number,writes,nextClicks,submitClicks]"), [2,0,0,0])

    def test_missing_or_illegal_answer_does_not_move_to_next_question(self):
        self.solve = lambda _quiz: {1: "XX"}
        with self.assertRaisesRegex(BrowserError, "第 1 题未取得可用答案"):
            self.run_exam()
        self.assertEqual(self.page.evaluate("[number,writes,nextClicks,submitClicks]"), [1,0,0,0])


class ChaoxingTabTests(unittest.TestCase):
    def test_course_mode_finds_exam_beside_account_and_course_pages(self):
        account = Mock(url="https://i.chaoxing.com/space/index")
        landing = Mock(url="https://mooc2-ans.chaoxing.com/mycourse")
        exam = Mock(url=URL)
        self.assertIs(ChaoxingCourseBrowser()._select_page([account, landing, exam]), exam)

    def test_foreground_exam_is_detected_without_stealing_a_foreground_chapter(self):
        chapter = Mock(url="https://mooc1.chaoxing.com/mycourse/studentstudy")
        exam = Mock(url=URL)
        for exam_in_front in (True, False):
            with self.subTest(exam_in_front=exam_in_front):
                chapter.evaluate.side_effect = {
                    "() => document.hasFocus()": False,
                    "() => document.hidden": exam_in_front,
                }.__getitem__
                exam.evaluate.side_effect = {
                    "() => document.hasFocus()": False,
                    "() => !document.hidden": exam_in_front,
                }.__getitem__
                self.assertIs(ChaoxingCourseBrowser()._select_page([chapter, exam]),
                              exam if exam_in_front else chapter)
