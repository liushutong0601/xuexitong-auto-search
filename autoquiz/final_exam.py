"""Read the visible Chaoxing exam UI and fill one verified question at a time."""
from __future__ import annotations

import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error as PlaywrightError

from .answers import normalize_answer, validate_answers
from .browser import BrowserError, BrowserStopped, EdgeBrowser
from .models import Option, Question, QuestionType, Quiz
from .workflow import SolverPort


_WAIT_SECONDS = 25
_CHOICE_COUNTS = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}
_DOM = r"""
const clean = value => (value || '').replace(/\s+/g, ' ').trim();
const visible = el => el.getClientRects().length > 0 &&
  getComputedStyle(el).visibility === 'visible' && !el.closest('[aria-hidden="true"],[hidden]');
const label = el => clean(el.innerText || el.value || el.getAttribute('aria-label'));
const buttons = 'button, a, input[type="button"], [role="button"], [onclick]';
const uniqueControls = (root, name) => {
  const nodes = [...root.querySelectorAll(buttons)].filter(el => visible(el) && label(el) === name);
  return nodes.filter(el => !nodes.some(other => el !== other && el.contains(other)));
};
const isDisabled = el => el.matches(':disabled') ||
  Boolean(el.closest('[aria-disabled="true"],.disabled,.is-disabled,.entrybtn.opa40,[inert]'));
const watermark = '[data-watermark],[class*="watermark" i],[id*="watermark" i]';
"""

_ENTRY_JS = "(action) => {" + _DOM + r"""
  const entries = uniqueControls(document, '进入考试');
  const confirmation = entries.filter(el => {
    for (let box = el.parentElement; box && box !== document.body; box = box.parentElement) {
      const message = clean(box.innerText);
      if (message.length > 500) break;
      if (/确认进入考试|(?:进入考试后|答题)开始计时/.test(message) &&
          uniqueControls(box, '取消').length === 1 &&
          uniqueControls(box, '进入考试').length === 1) return true;
    }
    return false;
  });
  if (confirmation.length === 1) {
    const button = confirmation[0];
    if (action === 'state') return 'confirm';
    return action === 'confirm' && !isDisabled(button) ? button : null;
  }
  if (confirmation.length || entries.length !== 1 ||
      !/考试(?:说明|须知)/.test(document.body.innerText) || !/考试时长/.test(document.body.innerText)) {
    return null;
  }
  const checks = [...document.querySelectorAll('input[type="checkbox"], [role="checkbox"]')]
    .map(input => {
      const labels = [...(input.labels || []), input.closest('label'), input, input.parentElement]
        .filter(Boolean);
      const target = labels.find(el => visible(el) && /我已阅读并同意/.test(label(el)));
      return target ? {target, input} : null;
    }).filter(Boolean);
  if (!checks.length) {
    const labels = [...document.querySelectorAll('label, [onclick], .checkbox, .checkBox, .check_box, .face_agreement')]
      .filter(el => visible(el) && label(el) === '我已阅读并同意');
    checks.push(...labels.filter(el => !labels.some(outer => outer !== el && outer.contains(el)))
      .map(target => ({target, input: target})));
  }
  if (checks.length !== 1) return action === 'state' ? 'notes' : null;
  const {target, input} = checks[0];
  const checked = input.checked === true || input.matches('[aria-checked="true"],.checked,.is-checked') ||
    (input === target && Boolean(target.querySelector(
      '.checked,.is-checked,.face_agreement .agree_checked,[aria-checked="true"]')));
  if (action === 'state') return checked ? 'agreed' : 'notes';
  if (action === 'agree' && !checked && !isDisabled(input)) return target;
  if (action === 'can-enter') return checked && !isDisabled(entries[0]) ? true : null;
  return action === 'enter' && checked && !isDisabled(entries[0]) ? entries[0] : null;
}
"""

_QUESTION_JS = "(request) => {" + _DOM + r"""
  const totals = [...new Set([...document.body.innerText.matchAll(/题量\s*[:：]?\s*(\d+)/g)]
    .map(match => Number(match[1])))];
  if (totals.length !== 1 || !totals[0]) return null;
  const heading = /^(\d+)\s*[.．、]\s*[\s（(【\[]\s*(单选题|多选题|判断题|填空题|材料题|简答题|论述题)[^）)】\]]*[）)】\]]/;
  const titleSelectors = '.mark_name,.questionTitle,.question-title,.questionContent,.question-content,' +
    '.questionText,.question-text,.questionTxt,.topicContent,.topic_content,.stem,.stem_tit';
  const optionSelectors = 'li, dd, label, .option, .answerOption, .answer-option, .optionItem, .option-item,' +
    '[role="radio"], [role="checkbox"], [onclick]';
  const letterSelectors = '.check_icon,.option-letter,.optionLetter,.letter,.mark_letter';
  const optionInfo = (el, judge) => {
    const shown = clean(el.innerText);
    const letters = el.querySelector(letterSelectors) ||
      [...el.children].find(child => /^[A-Z]$/.test(label(child)));
    const inline = shown.match(/^([A-Z])(?:\s+|[.．、]\s*)/);
    const letter = clean(letters?.innerText || inline?.[1]).replace(/[.．、]/g,'');
    const choice = /^[A-Z]$/.test(letter)
      ? shown.replace(new RegExp('^' + letter + '[.．、\\s]*'), '').trim() : shown;
    if (!choice || (!/^[A-Z]$/.test(letter) &&
        !(judge && /^(?:正确|错误|对|错|是|否|√|×|✓|✗)$/.test(choice)))) return null;
    const input = el.querySelector('input[type="radio"],input[type="checkbox"]');
    const state = [el, ...el.querySelectorAll('[class],[aria-checked],[aria-selected],[aria-pressed]')];
    const selected = input ? input.checked : state.some(node =>
      ['aria-checked','aria-selected','aria-pressed'].some(name => node.getAttribute(name) === 'true') ||
      /(?:^|\s)(?:checked|selected|check_answer|checkAnswer|check_icon_active)(?:\s|$)/.test(node.className || ''));
    const control = el.matches('label') ? el : el.querySelector('label') || (input && visible(input) ? input : el);
    return {el, control, letter, text:choice, selected, inputType:input?.type || ''};
  };
  const read = root => {
    const text = clean(root.innerText);
    const title = [...root.querySelectorAll(titleSelectors)].filter(visible)
      .find(el => heading.test(clean(el.innerText)));
    const match = (title && clean(title.innerText).match(heading)) || text.match(heading);
    if (!match) return null;
    const [prefix, numberText, kind] = match;
    const number = Number(numberText), objective = /^(?:单选题|多选题|判断题)$/.test(kind);
    if (!objective) return {root, raw:{total:totals[0],number,kind,stem:'',options:[]}, rows:[]};
    const candidates = [...root.querySelectorAll(optionSelectors)].filter(el => visible(el) && !el.closest(watermark))
      .map(el => optionInfo(el, kind === '判断题')).filter(Boolean);
    const rows = candidates.filter(row => !candidates.some(outer => outer !== row &&
      outer.el.contains(row.el) && outer.text === row.text && outer.letter === row.letter));
    if (rows.length < 2 || rows.length > 26 || (kind === '判断题' && rows.length !== 2)) return null;
    if (rows.every(row => !row.letter) && kind === '判断题') rows.forEach((row,i) => row.letter='AB'[i]);
    if (rows.some((row,i) => row.letter !== String.fromCharCode(65+i) ||
        (row.inputType && row.inputType !== (kind === '多选题' ? 'checkbox' : 'radio')))) return null;
    let stem = title ? clean(title.innerText).slice(prefix.length).trim() : '';
    if (!stem) {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      const parts = [];
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (visible(node.parentElement) && !node.parentElement.closest(
            'button,script,style,[role="button"],' + watermark) &&
            !rows.some(row => row.el.contains(node)) && !/^(?:姓名|学号)\s*[:：]/.test(clean(node.textContent))) {
          parts.push(node.textContent);
        }
      }
      stem = clean(parts.join(' ')).replace(heading,'').trim();
    }
    if (!stem) return null;
    const options = rows.map(({letter,text,selected}) => ({letter,text,selected}));
    const hasImages = [...root.querySelectorAll('img')].some(visible);
    return {root, rows, raw:{total:totals[0],number,kind,stem,options,hasImages,documentId:performance.timeOrigin}};
  };
  const nodes = [...document.querySelectorAll('.questionLi,.TiMu,[id^="question"],[id^="tiMu"],.question-item')]
    .filter(visible);
  let views = nodes.map(read).filter(Boolean);
  if (!views.length) {
    // Different layouts wrap the current question differently. Start at its visible title.
    const candidates = new Set();
    const titles = [...document.querySelectorAll(titleSelectors + ', h1,h2,h3,p,div,span')]
      .filter(el => visible(el) && heading.test(clean(el.innerText).slice(0,160)));
    for (const title of titles) {
      for (let node=title, depth=0; node && depth<6 && node !== document.body; node=node.parentElement, depth++) {
        const view=read(node);
        if (view) { candidates.add(node); break; }
      }
    }
    views = [...candidates].map(read);
  }
  views = views.filter(view => !views.some(inner => view !== inner && view.root.contains(inner.root)));
  if (views.length !== 1) return null;
  const {raw,rows} = views[0];
  if (!request) return raw;
  const {expected, letter} = request;
  const identity = item => JSON.stringify([item.number,item.total,item.kind,item.stem,item.documentId,
    item.options.map(o => [o.letter,o.text])]);
  if (identity(raw) !== identity(expected) ||
      raw.options.some((o,i) => o.selected !== expected.options[i].selected)) return null;
  if (letter) {
    const option = rows.find(row => row.letter === letter);
    return option && !isDisabled(option.control) ? option.control : null;
  }
  const next = uniqueControls(document, '下一题').filter(el => !isDisabled(el));
  return next.length === 1 ? next[0] : null;
}
"""


def is_chaoxing_exam_url(url: str) -> bool:
    address = urlsplit(url)
    host = address.hostname or ""
    return (address.scheme == "https" and (host == "chaoxing.com" or host.endswith(".chaoxing.com"))
            and address.path.startswith("/exam-ans/exam/"))


class ChaoxingCourseBrowser(EdgeBrowser):
    """Recognize a selected exam before bringing a chapter tab to the foreground."""

    def _select_page(self, pages):
        selected = super()._select_page(pages)
        exams = [page for page in pages if is_chaoxing_exam_url(page.url)]
        if not exams or selected in exams:
            return selected
        if "chaoxing.com" not in selected.url or "studentstudy" not in selected.url:
            return exams[0]

        try:
            if selected.evaluate("() => document.hasFocus()"):
                return selected
            foreground = [page for page in exams if page.evaluate("() => document.hasFocus()")]
            if len(foreground) == 1:
                return foreground[0]
            if selected.evaluate("() => document.hidden"):
                visible = [page for page in exams if page.evaluate("() => !document.hidden")]
                if len(visible) == 1:
                    return visible[0]
        except PlaywrightError:
            # Retain normal chapter selection when tab visibility cannot be verified.
            pass
        return selected


class FinalExamBrowser(EdgeBrowser):
    def _select_page(self, pages):
        candidates = [page for page in pages if is_chaoxing_exam_url(page.url)]
        if len(candidates) != 1:
            raise BrowserError("期末考试需要专用 Edge 中有且仅有一个学习通考试标签。")
        return candidates[0]

    def _wait(self, read, message):
        deadline = time.monotonic() + _WAIT_SECONDS
        while time.monotonic() < deadline:
            self._check_stopped()
            value = read()
            if value is not None:
                return value
            self._poll()
        raise BrowserError(message)

    def _read(self, script, argument=None):
        page = self._require_page()
        if page.is_closed() or not is_chaoxing_exam_url(page.url):
            return None
        try:
            return page.evaluate(script, argument)
        except PlaywrightError:
            # Re-evaluate after document navigation. Errors may contain the private exam URL.
            return None

    def _click_target(self, script, argument, message):
        self._check_stopped()
        page = self._require_page()
        if page.is_closed() or not is_chaoxing_exam_url(page.url):
            raise BrowserError(message)
        try:
            handle = page.evaluate_handle(script, argument)
            try:
                target = handle.as_element()
                if target is None:
                    raise BrowserError(message)
                self._check_stopped()
                target.click(timeout=3500)
            finally:
                handle.dispose()
        except PlaywrightError as exc:
            raise BrowserError(message) from exc
        self._check_stopped()

    def _open_form(self):
        original = self._require_page()
        popup_pages = []

        def record_popup(page):
            popup_pages.append(page)

        original.on("popup", record_popup)
        try:
            phase = self._wait(lambda: self._read(_ENTRY_JS, "state"),
                               "未识别到期末考试说明页或入场确认。")
            if phase == "notes":
                self._click_target(_ENTRY_JS, "agree", "请核对期末考试说明和同意选框。")
                self._wait(lambda: "agreed" if self._read(_ENTRY_JS, "state") == "agreed" else None,
                           "期末考试同意选框状态未确认。")
            if phase != "confirm":
                self._wait(lambda: self._read(_ENTRY_JS, "can-enter"),
                           "已识别考试说明页，但“进入考试”按钮尚未启用。")
                self._click_target(_ENTRY_JS, "enter", "未找到唯一可用的“进入考试”按钮。")
                self._wait(lambda: "confirm" if self._read(_ENTRY_JS, "state") == "confirm" else None,
                           "期末考试二次确认弹窗未出现。")
            self._click_target(_ENTRY_JS, "confirm", "期末考试二次确认未完成，请查看网页当前状态。")

            def opened():
                ready = [page for page in popup_pages if not page.is_closed() and is_chaoxing_exam_url(page.url)]
                if len(ready) > 1:
                    raise BrowserError("出现多个期末考试窗口，请保留当前考试标签。")
                self.page = ready[0] if ready else original
                return self._read(_QUESTION_JS)

            return self._wait(opened, "确认入场后题目尚未完整加载，请保留当前考试页面。")
        finally:
            original.remove_listener("popup", record_popup)

    def current_question(self, *, allow_entry=False):
        def ready():
            question = self._read(_QUESTION_JS)
            return question or ("entry" if self._read(_ENTRY_JS, "state") else None)

        raw = self._wait(ready, "当前期末考试题目没有加载完整，请检查专用 Edge 中的页面。")
        if raw != "entry":
            return raw
        if not allow_entry:
            return None
        return self._open_form()

    @staticmethod
    def _identity(raw):
        return (raw["number"], raw["total"], raw["kind"], raw["stem"], raw.get("documentId"),
                tuple((o["letter"], o["text"]) for o in raw["options"]))

    def fill_question(self, raw, answer):
        current = raw
        for option in raw["options"]:
            self._check_stopped()
            selected = {o["letter"] for o in current["options"] if o["selected"]}
            letter = option["letter"]
            desired = letter in answer
            if (letter in selected) == desired or (raw["kind"] != "多选题" and not desired):
                continue
            self._click_target(_QUESTION_JS, {"expected": current, "letter": letter},
                               f"第 {raw['number']} 题或选项已变化，已暂停。")

            def updated():
                view = self._read(_QUESTION_JS)
                if view is None:
                    return None
                if self._identity(view) != self._identity(raw):
                    raise BrowserError(f"第 {raw['number']} 题在填写时发生变化，已暂停。")
                state = next(o["selected"] for o in view["options"] if o["letter"] == letter)
                return view if state == desired else None

            current = self._wait(updated, f"第 {raw['number']} 题选中状态未确认，已停在本题。")
        if "".join(o["letter"] for o in current["options"] if o["selected"]) != answer:
            raise BrowserError(f"第 {raw['number']} 题填写后复核失败。")
        return current

    def next_question(self, current):
        number = current["number"] + 1
        key = parse_qs(urlsplit(self._require_page().url).query).get("examId")
        self._click_target(_QUESTION_JS, {"expected": current},
                           f"未找到第 {current['number']} 题唯一可用的“下一题”按钮。")

        def ready():
            raw = self._read(_QUESTION_JS)
            if raw is None:
                return None
            active_key = parse_qs(urlsplit(self._require_page().url).query).get("examId")
            if (key and active_key and active_key != key) or raw["total"] != current["total"]:
                raise BrowserError("期末考试页面或题量已变化，已暂停。")
            if raw["number"] == current["number"]:
                return None
            if raw["number"] != number:
                raise BrowserError(f"第 {number} 题未显示，已停止向后翻题。")
            return raw

        return self._wait(ready, f"第 {number} 题尚未完整加载，已暂停。")


def run_final_exam(browser: FinalExamBrowser, solver: SolverPort, *, dry_run: bool, logger) -> dict:
    raw = browser.current_question(allow_entry=not dry_run)
    if raw is None:
        return {"status": "exam_ready", "summary": "已识别期末考试入场页。填写模式会先要求确认。"}
    answered = 0
    first = raw["number"]
    while True:
        browser._check_stopped()
        number, total = raw["number"], raw["total"]
        kind = QuestionType.from_text(raw["kind"])
        if not kind.supported or raw.get("hasImages"):
            raise BrowserError(f"第 {number} 题含图片或题型暂未适配，已停在本题。")
        if not 1 <= number <= total:
            raise BrowserError("期末考试题号超出题量范围。")
        options = [Option(o["letter"], o["text"], o["selected"]) for o in raw["options"]]
        if any(re.search(r"[\ue000-\uf8ff]", text) for text in [raw["stem"], *(o.text for o in options)]):
            raise BrowserError(f"第 {number} 题的显示字体无法按文本识别，已停在本题。")
        required = None
        if kind == QuestionType.MULTIPLE:
            count = re.search(r"(?:选出|选择)\s*([一两二三四五六\d]+)\s*项", raw["stem"])
            if count:
                value = count[1]
                required = int(value) if value.isdigit() else _CHOICE_COUNTS[value]
        question = Question(1, kind, raw["stem"], options, required_choices=required)
        quiz = Quiz(1, {kind.value: 1}, [question])
        if quiz.structural_issues():
            raise BrowserError(f"第 {number} 题题干或选项未完整提取。")
        selected = "".join(option.letter for option in options if option.selected)
        answer = normalize_answer(question, selected)
        logger(f"期末考试第 {number}/{total} 题。")
        if answer is None:
            answers = solver.solve(quiz)
            browser._check_stopped()
            validated, issues = validate_answers(quiz, answers)
            if issues:
                raise BrowserError(f"第 {number} 题未取得可用答案，已停在本题。")
            answer = validated[1]
        if dry_run:
            return {"status": "exam_preview", "summary": f"第 {number} 题预览选项 {answer}。"}
        current = browser.fill_question(raw, answer)
        answered += 1
        if number == total:
            return {"status": "exam_filled",
                    "summary": f"已复核第 {first} 至 {total} 题，共 {answered} 题。请在考试网页核对后交卷。"}
        raw = browser.next_question(current)
