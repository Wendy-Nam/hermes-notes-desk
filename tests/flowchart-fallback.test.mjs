import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

function load() {
  const window = {mermaid:{parse:async()=>true,render:async(_,s)=>s}};
  runInNewContext(readFileSync(new URL('../assets/render-mermaid.js',import.meta.url),'utf8'),
    {window, document:{querySelector:()=>null}});
  return text=>window.notesDeskMermaid.render('figure',text);
}

test('Mermaid edge-only notes gain a direction only at render time',async()=>{
  const text='A["개막 (1.6~1.9)"] --> B["발표와 토론"]\nB --> C["실습"]\nC --> D["행사장 (A3)"]';
  assert.equal(await load()(text),'flowchart TD\n'+text);
});

test('retain explicit layout and avoid guessing for directives and non-flowcharts',async()=>{
  for(const code of ['graph LR\nA --> B','sequenceDiagram\nA-->>B: Yes','%%{init: {}}%%\nA --> B','A --> B\nclick A test','메모: A --> B']){
    assert.equal(await load()(code),code);
  }
});
