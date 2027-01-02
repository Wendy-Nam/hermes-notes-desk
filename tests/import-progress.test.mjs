// Run with node --test tests/import-progress.test.mjs. No browser or server needed.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const start = html.indexOf('function announceJobDone(');
const end = html.indexOf('function toggleToolsMenu(', start);
assert.ok(start > 0 && end > start);

function fixture() {
  const stages = [];
  const stage = {
    get textContent() { return stages.at(-1); },
    set textContent(value) { stages.push(value); },
  };
  const clock = {}, name = {}, others = {};
  const fields = {'[data-job-stage]': stage, '[data-job-name]': name, time: clock, '[data-job-others]': others};
  const root = {querySelector: key => fields[key], hidden: true};
  const notice = {dataset: {}, style: {}, removeAttribute() {}};
  let now = 0, tick;
  const api = runInNewContext(html.slice(start, end) + '\n({jobProgress, pollJob, showImportStage});', {
    document: {getElementById: key => ({jobProgress: root, toast: notice})[key]},
    Date: {now: () => now},
    setInterval(fn) { assert.equal(tick, undefined); tick = fn; return 1; },
    clearInterval() { tick = undefined; },
    setTimeout(fn, delay) { if (delay <= 500) { now += delay; tick?.(); fn(); } },
    clearTimeout() {},
  });
  return {...api, root, stages, name, others, clock, notice, ticking: () => !!tick};
}

test('poll ticks, empty previews and generic stages do not rewrite the last real stage', async () => {
  const f = fixture();
  const steps = ['영상 분석 중', '', '시작하는 중…', '진행 중', '영상 분석 중'];
  const read = () => ({job: steps.length ? {status: 'running', preview_text: steps.shift()} : {status: 'done', result: {ok: true}}});
  await f.pollJob('1', '가져오기', read, null, f.showImportStage);
  assert.deepEqual(f.stages, ['진행 중', '영상 분석 중']);
  assert.equal(f.clock.textContent, '0:03');
  assert.equal(f.notice.textContent, '가져오기 완료');
  assert.ok(f.root.hidden && !f.ticking());
  const next = f.jobProgress.start('다음 파일');
  assert.equal(f.notice.style.display, 'none');
  next.stop();
});

test('parallel jobs keep one foreground label and release the clock on failure', async () => {
  const f = fixture();
  const first = f.jobProgress.start('링크');
  first.update('원문 분석');
  const second = f.jobProgress.start('PDF');
  second.update('OCR');
  assert.equal(f.name.textContent, '링크');
  assert.equal(f.others.textContent, '외 1건');
  assert.equal(f.stages.at(-1), '원문 분석');
  first.stop();
  assert.equal(f.name.textContent, 'PDF');
  assert.equal(f.stages.at(-1), 'OCR');
  await assert.rejects(f.pollJob('2', 'PDF', () => {throw Error('offline');}, null, null, 1000, {progress: second}), /offline/);
  assert.ok(f.root.hidden && !f.ticking());
});

test('no intermediate completion and no overwriting a retry or undo notification', async () => {
  const f = fixture();
  const done = () => ({job: {status: 'done', result: {ok: true}}});
  await f.pollJob('1', '1/2', done, null, null, 1000, {intermediate: true});
  assert.equal(f.notice.textContent, undefined);
  f.notice.style.display = 'block';
  f.notice.textContent = '다시 시도';
  await f.pollJob('2', '2/2', done);
  assert.equal(f.notice.textContent, '다시 시도');
  assert.equal(f.notice.style.display, 'block');
});
