import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import vm from 'node:vm';
const sample = '회의에서 다음 전시의 시작일과 행사 장소를 확정했다.';
const stamp='\n\n---\n_생성: 요약 · v3 · demo-model · 2026-01-01 15:54_\n';
for (const file of ['index.html', 'android/web/notes-mobile.js']) {
 const text = readFileSync(new URL('../'+file,import.meta.url),'utf8');
 const source = text.match(/function noteDisplayText\(value\)[\s\S]*?function notePreview\([\s\S]*?\n\}/)[0];
 const {noteDisplayText:clean,notePreview:preview}=vm.runInNewContext(source+'\n;({noteDisplayText,notePreview})');
 const read=(brief,body='## 진행 상황\n사진 촬영을 위한 추가 자료를 확인합니다.',view='detailed',retired=()=>false)=>preview({meta:{title:'봄 전시 기획 회의'},views:{brief,detailed:body}},view,retired);
 test(`${file}: hide generator footer without removing user text`,()=>{
  assert.equal(clean(sample+stamp),sample);assert.equal(clean('생성: 실습용 파일'),'생성: 실습용 파일');assert.equal(read(sample+stamp),sample);
 });
 test(`${file}: skip headings and fragments`,()=>{
  assert.equal(read('봄 전시 기획 회의\n세부 일정과 전시회 준비 작업\n## 다음 절\n'+sample+stamp),sample);
  assert.equal(read('### 빠른 요약'+stamp),'');assert.equal(read('문장이 끝나지 않은 제목 조각'),'');
 });
 test(`${file}: no repetition on summary tab or identical opening`,()=>{
  for(const key of ['brief','summary','brief__2','video_summary','google_meet_summary'])assert.equal(read(sample.repeat(20),'',key),'');
  assert.equal(read(sample,'# 제목\n'+sample+' 다음 일정은 미정이다.'),'');
  assert.equal(read(sample,'## 요약\n다른 내용으로 작성한 요약이 이미 있습니다.'),'');
  assert.equal(read(sample,undefined,'detailed',k=>k==='brief'),'');
 });
}
