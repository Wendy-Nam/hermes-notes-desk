import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const code = html.slice(html.indexOf('function noteDisplayText('), html.indexOf('function glanceParagraph('));
const preview = runInNewContext(`${code}\nnotePreview`);

test('easy opens on the story, not on a separate summary of the outcome', () => {
  const brief = '## 요약\n\n주문번호가 같은 두 행을 제외하자 집계가 맞았다.';
  const story = '## 주문 내역\n\n그날 주문은 열 건인데 표에는 열두 줄이 있었어.';
  const note = {views: {brief, easy: story, detailed: story}};
  const neverRetired = () => false;
  assert.equal(preview(note, 'easy', neverRetired), '');
  assert.equal(preview(note, 'detailed', neverRetired), brief.split('\n').at(-1));
  assert.equal(note.views.brief, brief);
  assert.equal(note.views.easy, story);
});
