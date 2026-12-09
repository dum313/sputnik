"""Настройки ролей меняются независимо и сохраняются без скрытых черновиков."""
from pathlib import Path
import shutil
import subprocess


def test_переключение_ролей_переживает_перезагрузку_и_хранит_только_настройки():
    node = shutil.which('node')
    assert node, 'Node необходим для проверки исполняемого JavaScript'
    source = Path(__file__).parents[1] / 'interface/assets/agent-team.js'
    script = r'''
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const code=fs.readFileSync(process.argv[1],'utf8'),store=new Map(),events=[];
class Element{
 constructor(tag){this.tag=tag;this.children=[];this.attrs={};this.listeners={};}
 setAttribute(k,v){this.attrs[k]=v;} addEventListener(k,v){this.listeners[k]=v;}
 append(...items){this.children.push(...items);} set innerHTML(v){throw Error('Unsafe HTML insertion');}
}
function boot(){const window={dispatchEvent:e=>events.push(e)};vm.runInNewContext(code,{window,localStorage:{getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v)},CustomEvent:class{constructor(type,o){this.type=type;this.detail=o.detail;}},document:{createElement:t=>new Element(t)}});return window.JarvisAgentTeam;}
const flatten=e=>[e,...e.children.flatMap(flatten)];
let team=boot();assert.equal(team.isNew,true);assert.deepEqual(JSON.parse(JSON.stringify(team.get())),{enabled:true,reasoning:{assistant:false,analyst:true,editor:false}});
team.rememberMode('fast');team.setEnabled(false);team=boot();assert.equal(team.isNew,false);assert.equal(team.getMode(),'fast');team.setEnabled(true);
const leaked=team.get();leaked.reasoning.analyst=false;assert.equal(team.get().reasoning.analyst,true);
const rows=[{id:'assistant',label:'Исполнитель',description:'Данные'},{id:'analyst',label:'Аналитик',description:'Проверка'},{id:'editor',label:'Редактор',description:'Итог'}];
const inputs=flatten(team.controls(rows)).filter(x=>x.tag==='input');assert.equal(inputs.length,4);
inputs[1].checked=true;inputs[1].listeners.change();assert.equal(team.get().reasoning.assistant,true);assert.equal(team.get().reasoning.analyst,true);
inputs[2].checked=false;inputs[2].listeners.change();inputs[0].checked=false;inputs[0].listeners.change();
team=boot();assert.equal(team.isNew,false);assert.equal(team.get().enabled,false);assert.equal(team.get().reasoning.assistant,true);assert.equal(team.get().reasoning.analyst,false);
assert.equal(store.size,2);const saved=JSON.parse(store.get('jarvis-agent-team-v1'));assert.deepEqual(Object.keys(saved).sort(),['enabled','reasoning']);assert.equal(events.length,5);
store.set('jarvis-agent-team-v1',JSON.stringify({enabled:'false',reasoning:{assistant:'true',unknown:true}}));team=boot();assert.equal(team.get().enabled,true);assert.equal(team.get().reasoning.assistant,false);assert.equal(team.get().reasoning.unknown,undefined);
const denyWindow={dispatchEvent:()=>{}};vm.runInNewContext(code,{window:denyWindow,localStorage:{getItem:()=>{throw Error('denied');},setItem:()=>{throw Error('denied');}},CustomEvent:class{},document:{createElement:t=>new Element(t)}});assert.equal(denyWindow.JarvisAgentTeam.getMode(),'team');assert.equal(denyWindow.JarvisAgentTeam.rememberMode('fast'),false);denyWindow.JarvisAgentTeam.setEnabled(false);assert.equal(denyWindow.JarvisAgentTeam.getMode(),'fast');
'''
    result = subprocess.run([node, '-e', script, str(source)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_тщательный_режим_сохраняется_при_выходе_из_команды():
    node = shutil.which('node')
    assert node, 'Node необходим для проверки исполняемого JavaScript'
    interface = Path(__file__).parents[1] / 'interface'
    script = r'''
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const html = fs.readFileSync(process.argv[2], 'utf8');
const modeCode = html.slice(html.indexOf('  const teamPreferences='), html.indexOf('  function appendSafeRichText'));
function boot(store, teamDefault) {
  const listeners = new Map();
  const window = {
    JarvisAgentTeamDefaultEnabled: teamDefault,
    addEventListener: (name, listen) => listeners.set(name, listen),
    dispatchEvent: event => listeners.get(event.type)?.(event),
  };
  const context = vm.createContext({
    window,
    localStorage: {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v)},
    CustomEvent: class { constructor(type, {detail}) { this.type = type; this.detail = detail; } },
    root: {querySelectorAll: () => []},
  });
  vm.runInContext(code + modeCode + 'setMode(mode);', context);
  return expression => vm.runInContext(expression, context);
}
const store = new Map();
let run = boot(store, true);
assert.equal(run('mode'), 'team');
run('setMode("thorough")');
assert.equal(run('mode'), 'thorough');
assert.equal(store.get('jarvis-chat-mode'), 'thorough');
run = boot(store, true);
assert.equal(run('mode'), 'thorough');
run('setMode("team")');
assert.equal(run('mode'), 'team');
assert.equal(run('teamPreferences.get().enabled'), true);
const embedded = boot(new Map(), false);
assert.equal(embedded('mode'), 'fast');
assert.equal(embedded('teamPreferences.get().reasoning.analyst'), true);
'''
    result = subprocess.run(
        [node, '-e', script, str(interface / 'assets/agent-team.js'), str(interface / 'index.html')],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
