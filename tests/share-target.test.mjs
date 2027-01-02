import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {strict as assert} from 'node:assert';
import vm from 'node:vm';
const read = file => readFileSync(new URL('../'+file, import.meta.url),'utf8');
const source = read('index.html');
const fn = name => source.match(new RegExp('function '+name+'\\([^]*?\\n}'))[0];
const hosts = source.match(/const ingestYoutubeHosts = [^]*?;/)[0];
const link = vm.runInNewContext([hosts,fn('validImportLink'),fn('isYoutubeIngestUrl'),fn('sharedDeskLink'),'sharedDeskLink'].join('\n'), {URL});
const root = 'https://example.org/sub/notes/';
const manifest = JSON.parse(read('assets/desk.webmanifest'));
let receive;
vm.runInNewContext(read('assets/share-worker.js'),{URL, URLSearchParams, Response, self:{registration:{scope:root},addEventListener(name,cb){if(name==='fetch')receive=cb;}}});
function share(fields,override={}) {
  let pending;
  receive({request:{url:new URL(manifest.share_target.action,root).href, method:manifest.share_target.method, mode:'navigate',formData:async()=>new Map(Object.entries(fields)), ...override},respondWith(v){pending=v;}});
  return pending;
}
test('web share accepts URL or title + video in text without URL parameters on the server', async()=>{
  for (const path of ['youtu.be/dem0Vide0_1?si=test','m.youtube.com/watch?v=dem0Vide0_1','www.youtube.com/shorts/dem0Vide0_1','youtube.com/live/dem0Vide0_1']) {
    const url='https://'+path;
    for (const fields of [{url},{text:'공유한 영상\n'+url}]) {
      const res=await share(fields);assert.equal(res.status,303);
      const target=new URL(res.headers.get('location'));
      assert.equal(target.origin+target.pathname,root);assert.equal(target.search,'');
      assert.equal(link(new URLSearchParams(target.hash.slice(1)).get('nd-share')),url);
    }
  }
});
test('no intercept of normal navigation, APIs or other origins',()=>{
  for(const override of [{method:'GET'},{mode:'cors'},{url:root+'api/ingest/url'},{url:'https://example.net/sub/notes/share'}])assert.equal(share({},override),undefined);
});
test('avoid ambiguous or untrusted shares',()=>{
  for (const t of ['','javascript:alert(1)','file:///demo', 'https://a@b.com', 'video https://youtu.be.example.com/abc', 'https://a.com/ https://b.com/'])assert.equal(link(t),'');
});
