#!/usr/bin/env python3
"""Loopback-only worker dashboard; actions come from an owner-written manifest."""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time
from collections import deque

from scraper_feed import Desk, DEFAULT_CONFIG, HOME, clean, load_json,stamp,runner_matches

ACTION_IDS={'start','stop','qa','requeue','agents-pause','agents-resume'}


def runtime_health(runtime, now=None):
    now=time.time() if now is None else now
    alive=runtime.get('running') is True and runner_matches(runtime.get('pid'),'autonomous_worker.py')
    fresh=now-stamp(runtime.get('updated_at'))<30
    return {'process_alive':alive,'process_live':alive and fresh,'status_fresh':fresh}


def pipeline_panel(data, now=None):
    now=time.time() if now is None else now
    fresh=now-stamp(data.get('updated_at'))<30
    live=data.get('running') is True and fresh and runner_matches(data.get('pid'),'scraper_supervisor.py')
    jobs=data.get('agent_jobs',{})
    active=jobs.get('leased',0)
    waiting=data.get('agent_waiting')
    last=data.get('last_agent_decision') or {}
    details=[f"{data.get('extractions',0):,} parsed source versions; {data.get('registered_sources',0):,} sources with refresh contracts.",
             f"Agent jobs: {active:,} running, {jobs.get('ready',0):,} ready, {jobs.get('resolved',0):,} resolved, {jobs.get('engineering',0):,} need code.",
             'Source rows retain published values, dates, raw files and hashes. Site admission is separate.']
    if not data.get('agents_enabled',True):details.append('Agent management is paused; deterministic extraction continues.')
    elif waiting:details.append(waiting)
    elif not active and not jobs.get('ready',0):details.append('Agents are quiet until a new source problem arrives.')
    if last:details.append('Latest agent decision: '+str(last.get('action',''))+' · '+str(last.get('url','')))
    if data.get('waiting'):details.append(data['waiting'])
    return {'id':'extraction-agents','title':'Extraction and agent management',
            'state':'stale' if not live else 'waiting' if waiting else 'working',
            'summary':f"{data.get('structured_records',0):,} structured source rows · {data.get('captures',{}).get('extracted',0):,} captures parsed",
            'details':details}


class Dashboard:
    def __init__(self,config):
        self.config=config;self.desk=Desk(config,HOME/'.codex')
        self.lock=threading.Lock();self.action_lock=threading.Lock()
        self.token=secrets.token_urlsafe(32);self.current={};self.last_action={}
        self.runtime_signature=None;self.runtime_events=deque(maxlen=50)

    def manifest(self):
        path=self.config.get('control',{}).get('action_manifest')
        if not path:return {}
        try:
            stat=Path(path).stat()
            if stat.st_uid!=os.getuid() or stat.st_mode&0o022:return {}
            data=load_json(path)
            if data.get('schema')!='worker-feed-actions/1':return {}
            return {key:value for key,value in data.get('actions',{}).items() if key in ACTION_IDS and isinstance(value,dict)}
        except OSError:return {}

    def poll(self):
        while True:
            try:
                with self.lock:
                    self.desk.poll()
                    control=self.desk.control
                    runtime=load_json(self.config.get('control',{}).get('runtime_file',''))
                    runtime_path=self.config.get('control',{}).get('runtime_file')
                    control_state=load_json(Path(runtime_path).with_name('control.json')) if runtime_path else {}
                    events=[{'id':hashlib.sha256(repr(e.key).encode()).hexdigest()[:20],'at':e.at,'name':e.name,'text':e.text,'kind':e.kind,'group':self.desk.workers[e.worker].group if e.worker in self.desk.workers else 'Collection'} for e in reversed(self.desk.events()[:100])]
                    signature=json.dumps({k:runtime.get(k) for k in ('by_state','indexed_documents','last_job','last_result','waiting','running')},sort_keys=True)
                    if runtime and signature!=self.runtime_signature:
                        text='Queue: '+', '.join(f'{key} {value:,}' for key,value in runtime.get('by_state',{}).items())+f". Indexed documents: {runtime.get('indexed_documents',0):,}."
                        if runtime.get('last_result'):text+=' Latest result: '+str(runtime['last_result'])+'.'
                        if runtime.get('waiting'):text+=' Waiting: '+str(runtime['waiting'])+'.'
                        self.runtime_events.append({'id':hashlib.sha256(signature.encode()).hexdigest()[:20],'at':stamp(runtime.get('updated_at')) or time.time(),'name':'Autonomous collector / indexer','text':text,'kind':'runtime','group':'Collection'})
                        self.runtime_signature=signature
                    events=sorted(events+list(self.runtime_events),key=lambda e:e['at'])[-150:]
                    panels=[dict(p) for p in control.get('panels',[])]
                    for panel in panels:
                        if panel.get('id')=='budget':panel['title']='Cloud collector budget'
                    if runtime.get('daily_request_limit') is not None:
                        remaining=max(0,runtime['daily_request_limit']-runtime.get('reserved_attempts',0));byte_remaining=max(0,runtime.get('daily_byte_limit',0)-runtime.get('captured_bytes',0))
                        unlimited=runtime['daily_request_limit']==0 and runtime.get('daily_byte_limit')==0
                        panels.insert(0,{'id':'mac-budget','title':'Mac collector budget','state':'ready' if unlimited or remaining and byte_remaining else 'exhausted','summary':'No local daily attempt or download cap' if unlimited else f'{remaining:,} attempts / {byte_remaining/1048576:.1f} MiB remaining today','details':['Actual runtime limits and reserved attempts; source and host holds remain in force.']})
                    pipeline=load_json(Path(runtime_path).with_name('pipeline-status.json')) if runtime_path else {}
                    if pipeline:panels.insert(0,pipeline_panel(pipeline))
                    self.agents_enabled=pipeline.get('agents_enabled',True)
                    workers=[{'id':w.id,'name':w.name,'state':w.state(time.time()),'source':w.source,'group':w.group,'update':w.update} for w in self.desk.ordered_workers()]
                    self.current={'updated_at':time.time(),'workers':workers,'events':events,'panels':panels,'usage':control.get('usage',{}),'runtime':{**{k:runtime[k] for k in ('updated_at','running','pid','jobs','by_state','indexed_documents','held_hosts','reserved_attempts','captured_bytes','waiting','reason','daily_request_limit','daily_byte_limit') if k in runtime},**runtime_health(runtime),'paused':control_state.get('paused',False),'stop_requested':control_state.get('stop',False)},'last_action':self.last_action,'warning':self.desk.warning}
            except Exception as error:
                self.current['warning']=type(error).__name__
            time.sleep(1)

    def state(self):
        with self.lock:
            result=dict(self.current)
        manifest=self.manifest()
        result['actions']=[{'id':key,'label':manifest.get(key,{}).get('label',key.title()),'enabled':key in manifest and (key!='agents-pause' or getattr(self,'agents_enabled',True)) and (key!='agents-resume' or not getattr(self,'agents_enabled',True))} for key in ('start','stop','qa','requeue','agents-pause','agents-resume')]
        return result

    def action(self,key):
        spec=self.manifest().get(key)
        if not spec:raise ValueError('Controller action is not configured')
        argv=spec.get('argv')
        if not isinstance(argv,list) or not argv or not all(isinstance(v,str) and '\x00' not in v for v in argv):raise ValueError('Invalid controller command')
        if not Path(argv[0]).is_absolute():raise ValueError('Controller executable must be absolute')
        if not self.action_lock.acquire(False):raise RuntimeError('A controller action is already running')
        def execute():
            try:
                result=subprocess.run(argv,cwd=spec.get('cwd') or None,capture_output=True,text=True,timeout=min(75,max(1,spec.get('timeout',20))))
                report={'id':key,'state':'completed' if result.returncode==0 else 'failed','exit_code':result.returncode,'at':time.time()}
            except Exception as error:report={'id':key,'state':'failed','error':type(error).__name__,'at':time.time()}
            with self.lock:self.last_action=report
            self.action_lock.release()
        self.last_action={'id':key,'state':'running','at':time.time()}
        threading.Thread(target=execute,daemon=True).start()
        return self.last_action


HTML=r'''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Worker Feed</title><style>
:root{color-scheme:dark;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;background:#0b1016;color:#d9e2ed}*{box-sizing:border-box}body{margin:0}header{padding:26px 30px 18px;border-bottom:1px solid #2a3542}h1{font-size:23px;letter-spacing:-.8px;margin:0 0 9px}small,.muted{color:#8b9aac;font-size:12px}button,select,input{font:inherit;color:inherit;background:#17222e;border:1px solid #344657;border-radius:7px;padding:9px 13px}button{cursor:pointer}button:hover{border-color:#9edbd4}button:disabled{opacity:.35;cursor:not-allowed}.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:17px}button[data-action=start]{background:#153c36;border-color:#3b766b}main{display:grid;grid-template-columns:minmax(0,1fr) 350px;gap:24px;padding:22px 30px 80px}h2{font-size:12px;color:#9edbd4;font-weight:500;letter-spacing:1px;margin:0 0 16px}.feed{height:calc(100vh - 253px);min-height:360px;overflow:auto;scroll-behavior:auto;scrollbar-color:#344657 transparent;padding-right:14px}.entry{padding:0 0 20px;margin-bottom:17px;border-bottom:1px solid #202b37}.entry .byline{font-size:12px;color:#d8bd91;margin-bottom:9px;display:flex;gap:12px}.entry time{color:#7f90a5}.entry p{font:14px/1.65 system-ui,sans-serif;white-space:pre-wrap;overflow-wrap:anywhere;margin:0;max-width:890px}.card{border:1px solid #2b3847;padding:15px;border-radius:9px;margin-bottom:11px;background:#101923}.card summary{font-size:12px;cursor:pointer;display:flex;justify-content:space-between;gap:8px}.card .value{font-size:13px;line-height:1.6;margin:12px 0 0;overflow-wrap:anywhere}.card .detail{font:12px/1.65 system-ui,sans-serif;color:#98a7b8;margin:12px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}.badge{color:#8bd2c3;font-size:10px;text-transform:uppercase}.badge.stale,.badge.partial,.badge.waiting,.badge.held{color:#e4bd79}.notice{font:12px/1.5 system-ui,sans-serif;color:#e4bd79;margin:12px 0 0;min-height:18px}footer{position:fixed;bottom:0;width:100%;padding:13px 30px;background:#101923f5;border-top:1px solid #2b3847;font-size:11px;color:#9aabbd;display:flex;flex-wrap:wrap;gap:16px}#jump{position:fixed;bottom:57px;left:30px;display:none}aside{max-height:calc(100vh - 225px);overflow:auto}#runtime{display:flex;gap:14px;flex-wrap:wrap;color:#b8c7d8;font-size:12px;margin:13px 0 0}@media(max-width:760px){header{padding:20px 16px 14px}main{display:block;padding:20px 16px 90px}.feed{height:62vh;min-height:330px;padding-right:5px}aside{max-height:none;margin-top:24px}.toolbar{gap:7px}.toolbar button{font-size:12px;padding:8px 10px}footer{padding:11px 16px;gap:8px 15px}h1{font-size:21px}.entry p{font-size:14px}#jump{left:16px}}
body{height:100dvh;display:flex;flex-direction:column;overflow:hidden}header{flex:none}main{flex:1;min-height:0;overflow:hidden;padding-bottom:20px}main>section{display:flex;flex-direction:column;min-height:0}.feed{height:auto;flex:1;min-height:0}aside{max-height:none}footer{position:static;flex:none}#jump{bottom:57px}@media(max-width:760px){main{overflow-y:auto;padding-bottom:18px}main>section{height:100%;min-height:200px}.feed{height:auto;flex:1;min-height:0}aside{overflow:visible}}
</style></head><body><header><h1>Worker Feed <span style="color:#87bdb6">/ control desk</span></h1><small id="summary">Connecting to local workers…</small><div class="toolbar"><button data-action="start" disabled>Start</button><button data-action="stop" disabled>Stop</button><button data-action="qa" disabled>Run QA</button><button data-action="requeue" disabled>Requeue eligible</button><button data-action="agents-pause" disabled>Pause agents</button><button data-action="agents-resume" disabled>Resume agents</button><select id="topic" aria-label="Filter worker topic"><option>All</option><option>Collection</option><option>Search</option><option>Sites</option><option>Other</option></select><button id="pause">Pause stream</button></div><div id="runtime"></div><div class="notice" id="notice"></div></header><main><section><h2>LIVE STREAM · ALL WORKERS</h2><div class="feed" id="feed" role="log" aria-label="Worker progress stream"></div></section><aside id="panels"><h2>OPERATIONS</h2></aside></main><button id="jump">New updates · return live</button><footer><strong>USAGE</strong><span>Scroll to read history</span><span>Space pause / resume</span><span>Live buttons use the existing controller</span><span id="connection">Connecting</span></footer><script nonce="__TOKEN__">
const token='__TOKEN__',feed=document.querySelector('#feed'),jump=document.querySelector('#jump');let paused=false,following=true,lastState=null,seen=new Set(),unread=0,initial=true;
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
function draw(s){lastState=s;const workers=s.workers||[];document.querySelector('#summary').textContent=workers.length+' workers tracked · '+workers.filter(x=>x.state==='RECENT').length+' recent · updated '+new Date(s.updated_at*1000).toLocaleTimeString();document.querySelector('#connection').textContent='Local · connected';for(const a of s.actions||[]){const b=document.querySelector('[data-action='+a.id+']');if(b){b.disabled=!a.enabled;b.textContent=a.label}}
const r=s.runtime||{},runtime=document.querySelector('#runtime');runtime.replaceChildren();runtime.append(el('span',r.paused?'Intake paused':r.process_live?'Worker live':r.process_alive?'Worker running · awaiting source result':'Worker heartbeat pending'));if(r.pid)runtime.append(el('span','PID '+r.pid));for(const [k,v]of [['Jobs',r.jobs],['Indexed',r.indexed_documents],['Held hosts',r.held_hosts]])if(v!==undefined)runtime.append(el('span',k+' '+Number(v).toLocaleString()));if(r.reserved_attempts!==undefined)runtime.append(el('span','Today '+r.reserved_attempts+' attempts · '+Math.round((r.captured_bytes||0)/1024)+' KiB'));if(r.by_state)runtime.append(el('span',Object.entries(r.by_state).map(([k,v])=>k+' '+v).join(' / ')));
const action=s.last_action||{};document.querySelector('#notice').textContent=s.warning|| (action.state? action.id+': '+action.state+(action.error?' · '+action.error:'') : (s.actions||[]).some(a=>a.enabled)?'':'Runtime controls are waiting for their owner’s command manifest.');
if(!paused){const topic=document.querySelector('#topic').value;for(const e of s.events||[]){if(seen.has(e.id))continue;seen.add(e.id);if(topic!=='All'&&e.group!==topic)continue;const item=el('article',undefined,'entry'),by=el('div',undefined,'byline');by.append(el('time',new Date(e.at*1000).toLocaleTimeString()),el('strong',e.name));item.append(by,el('p',e.text));feed.append(item);if(!following)unread++}if(following)while(feed.children.length>150)feed.firstChild.remove();if(following)feed.scrollTop=feed.scrollHeight;else if(unread){jump.style.display='block';jump.textContent=unread+' new updates · return live'}}
const box=document.querySelector('#panels'),opened=[...box.querySelectorAll('details[open]')].map(x=>x.dataset.id);box.replaceChildren(el('h2','OPERATIONS'));for(const p of s.panels||[]){const card=el('details',undefined,'card');card.dataset.id=p.id;if(opened.includes(p.id))card.open=true;const title=el('summary');title.append(el('span',p.title),el('span',p.state,'badge '+p.state));card.append(title,el('div',p.summary,'value'),el('div',(p.details||[]).join('\n'),'detail'));box.append(card)}initial=false}
async function poll(){try{const r=await fetch('/api/state',{cache:'no-store'});if(!r.ok)throw Error();draw(await r.json())}catch(e){document.querySelector('#connection').textContent='Disconnected · retrying'}setTimeout(poll,1000)}
function live(){following=true;unread=0;jump.style.display='none';feed.scrollTop=feed.scrollHeight}feed.addEventListener('scroll',()=>{following=feed.scrollHeight-feed.scrollTop-feed.clientHeight<45});jump.onclick=live;document.querySelector('#pause').onclick=()=>{paused=!paused;document.querySelector('#pause').textContent=paused?'Resume stream':'Pause stream';if(!paused){following=true;draw(lastState)}};document.addEventListener('keydown',e=>{if(e.code==='Space'&&!['INPUT','SELECT','TEXTAREA','BUTTON'].includes(document.activeElement.tagName)){e.preventDefault();document.querySelector('#pause').click()}});document.querySelector('#topic').onchange=()=>{feed.replaceChildren();seen.clear();following=true;draw(lastState)};
for(const b of document.querySelectorAll('[data-action]'))b.onclick=async()=>{b.disabled=true;try{const r=await fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json','X-WorkerFeed-Token':token},body:JSON.stringify({action:b.dataset.action})});const v=await r.json();document.querySelector('#notice').textContent=v.error||v.state||'Requested';}catch(e){document.querySelector('#notice').textContent='Controller unavailable'};};poll();
</script></body></html>'''


def serve(config,port=8395):
    app=Dashboard(config)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def respond(self,status,data,kind='application/json'):
            payload=json.dumps(data).encode() if kind=='application/json' else data.encode()
            self.send_response(status);self.send_header('Content-Type',kind+'; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'nonce-"+app.token+"'; style-src 'unsafe-inline'; frame-ancestors 'none'");self.end_headers();self.wfile.write(payload)
        def trusted(self):return self.headers.get('Host') in (f'127.0.0.1:{port}',f'localhost:{port}')
        def do_GET(self):
            if not self.trusted():return self.respond(403,{'error':'Local host required'})
            if self.path=='/':return self.respond(200,HTML.replace('__TOKEN__',app.token),'text/html')
            if self.path=='/api/state':return self.respond(200,app.state())
            self.respond(404,{'error':'Not found'})
        def do_POST(self):
            origin=self.headers.get('Origin')
            if not self.trusted() or origin not in (f'http://127.0.0.1:{port}',f'http://localhost:{port}') or not secrets.compare_digest(self.headers.get('X-WorkerFeed-Token',''),app.token):return self.respond(403,{'error':'Local action token required'})
            if self.path!='/api/action':return self.respond(404,{'error':'Not found'})
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<1024:raise ValueError('Invalid request size')
                key=json.loads(self.rfile.read(size)).get('action')
                if key not in ACTION_IDS:raise ValueError('Unknown action')
                self.respond(202,app.action(key))
            except (ValueError,RuntimeError) as error:self.respond(400,{'error':str(error)})
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    threading.Thread(target=app.poll,daemon=True).start()
    print(f'Worker Feed: http://127.0.0.1:{port}',flush=True)
    try:server.serve_forever()
    finally:server.server_close();app.desk.close_control_job()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',type=Path,default=DEFAULT_CONFIG);parser.add_argument('--port',type=int,default=8395)
    args=parser.parse_args();serve(load_json(args.config),args.port)
