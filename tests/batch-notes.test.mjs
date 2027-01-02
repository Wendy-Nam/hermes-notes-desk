import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const code = html.slice(html.indexOf('async function uploadFilesAsRollup('), html.indexOf('async function uploadFile(file)'));
async function run(mode, failed=[], incomplete=[]) {
  const uploaded=[], lessons=[], rollups=[], notices=[];
  const context = {
    closeIngestModal(){}, importProblem(){}, btoa, window:{}, toast:t=>notices.push(t),
    jobProgress:{ start:()=>({update(){},stop(){}}) },
    postJson: async(path,data)=>{
      if(path.endsWith('/upload')) {
        assert.equal(data.generate_notes,false);
        uploaded.push(data.filename);
        return {job_id:data.filename};
      }
      assert.equal(data.template_key,'study_guide');
      const id=path.split('/')[3]; lessons.push(id); return {job_id:id};
    },
    waitForFileImport:async key=>{if(failed.includes(key))throw Error('test');return {item_id:key};},
    pollJob:async key=>{if(incomplete.includes(key))throw Error('test');return {ok:true};},
    createRollup:async ids=>rollups.push([...ids]),
  };
  const upload=runInNewContext(code+'\nuploadFilesAsRollup',context);
  await upload(['a.pdf','b.pdf','c.pdf'].map(name=>({name,arrayBuffer:async()=>new Uint8Array([1])})),mode);
  return {uploaded,lessons,rollups,notices};
}
test('PDFs are saved individually before creating a single rollup',async()=>{
  const r=await run('both');assert.deepEqual(r.lessons,r.uploaded);assert.deepEqual(r.rollups,[r.uploaded]);
  assert.equal((await run('single')).rollups.length,0);assert.equal((await run('combined')).lessons.length,0);
});
test('missing sources and failed summaries have different fallbacks',async()=>{
  const r=await run('both',['b.pdf'],['c.pdf']);assert.deepEqual(r.rollups,[['a.pdf','c.pdf']]);
  assert.match(r.notices.at(-1),/b\.pdf/);assert.match(r.notices.at(-1),/c\.pdf/);
  assert.equal((await run('both',['a.pdf','b.pdf'])).rollups.length,0);
});
