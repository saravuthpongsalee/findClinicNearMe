import concurrent.futures as futures
import json
import os
import re
import time
import urllib.request
from pathlib import Path

API = 'https://emedcert.dlt.go.th/api/back-office/registered-clinics'
SIZE = 50
FIELDS = ['registrationNo', 'name', 'address', 'licenseNo', 'province', 'district']
DAY = 86400000
MARKER = '<script id="seed" type="application/json">'

def now():
    return int(time.time() * 1000)

def check(ok, why):
    if not ok:
        raise ValueError(why)

def get_page(page):
    url = f'{API}?page={page}&pageSize={SIZE}'
    req = urllib.request.Request(url, headers={'Accept':'application/json','User-Agent':'ClinicNearMe/1.1 public-directory-sync'})
    with urllib.request.urlopen(req, timeout=20) as res:
        check(res.status == 200 and res.url == url, 'Invalid response')
        return json.load(res)

def parse_page(number, raw):
    d = raw['data']
    check(raw.get('success') is True and d['page'] == number and d['pageSize'] == SIZE, 'Invalid page')
    total = d['total']
    check(type(total) is int and 0 < total <= 100000, 'Invalid total')
    check(isinstance(d['items'],list) and len(d['items']) == min(SIZE,total - (number - 1)*SIZE), 'Missing records')
    rows = []
    for clinic in d['items']:
        row = []
        for field in FIELDS:
            val = clinic.get(field)
            val = '' if val is None else val
            check(isinstance(val,str) and len(val)<=1600, 'Invalid field')
            row.append(val.strip())
        check(re.fullmatch(r'EMC-[0-9]+',row[0]) and row[1],'Missing identifier or name')
        rows.append(row)
    return total, rows

def valid(d):
    try:
        rows = d['items']
        ids = {x[0] for x in rows}
        return (isinstance(d['checked'],int) and 1600000000000<d['checked']<=now()+300000
            and isinstance(rows,list) and len(rows)>0 and len(rows)==len(ids)
            and all(len(x)==6 and re.fullmatch(r'EMC-[0-9]+',x[0]) and x[1] and all(type(v)==str and len(v)<=1600 for v in x) for x in rows)
            and isinstance(d['added'],dict) and all(i in ids and type(t)==int and 0<t<=d['checked'] for i,t in d['added'].items())
            and d.get('total',len(rows))==len(rows))
    except (ValueError,IndexError,TypeError,KeyError):
        return False

def sync(previous, fetch=get_page):
    check(valid(previous),'Invalid previous data')
    total, rows = parse_page(1,fetch(1))
    def get(i):
        return parse_page(i,fetch(i))
    with futures.ThreadPoolExecutor(max_workers=3) as pool:
        for count,batch in pool.map(get,range(2,(total+SIZE-1)//SIZE+1)):
            check(count==total,'Total changed mid-scan')
            rows.extend(batch)
    ids={x[0] for x in rows}
    known={x[0] for x in previous['items']}
    check(len(ids)==len(rows)==total,'Duplicate EMC or incomplete response')
    check(total >= .80*len(known),'Unexpected drop in total')
    ts=now()
    added={}
    for code in sorted(ids):
        first = previous['added'].get(code,0) if code in known else ts
        if first>ts-7*DAY:
            added[code]=first
    result={'checked':ts,'total':total,'items':rows,'added':added}
    check(valid(result),'Failed final validation')
    print(f'Registry: {total} distinct EMC, {len(ids-known)} added, {len(known-ids)} removed')
    return result

def encode(d):
    return json.dumps(d,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')

def read_html(path):
    before,rest=path.read_text(encoding='utf-8-sig').split(MARKER,1)
    raw,after=rest.split('</script>',1)
    obj=json.loads(raw)
    check(valid(obj),'Bad embedded seed')
    return before+MARKER,obj,'</script>'+after

def save(path,body):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    tmp.write_text(body,encoding='utf-8')
    tmp.replace(path)

def build(root=Path('.'),fetch=get_page):
    before,seed,after=read_html(root/'index.html')
    prior=seed
    record=root/'.state'/'clinic-registry.json'
    if record.exists():
        candidate=json.loads(record.read_text(encoding='utf-8'))
        check(valid(candidate),'Invalid saved state')
        if candidate['checked']>seed['checked']:
            prior=candidate
    current=sync(prior,fetch)
    raw=encode(current)
    output=root/'_site'
    save(output/'clinic-registry.json',raw)
    save(output/'index.html',before+raw+after)
    save(record,raw)

import http.server
import threading
import webbrowser
import urllib.parse

LOCK = threading.Lock()
ROOT = Path(__file__).resolve().parent
JSON_FILE = ROOT / 'clinic-registry.json'
BASE = ROOT / 'index.html'
LAST_TRY = 0
ERROR = False

def current():
    prior = read_html(BASE)[1]
    if JSON_FILE.is_file():
        try:
            disk=json.loads(JSON_FILE.read_text(encoding='utf8'))
            if valid(disk) and disk['checked']>prior['checked']:
                prior=disk
        except (ValueError, OSError):
            pass
    return prior

def update():
    global LAST_TRY, ERROR
    with LOCK:
        previous=current()
        if time.monotonic()-LAST_TRY<60 and LAST_TRY:
            return previous | {'error':ERROR}
        try:
            data=sync(previous)
            save(JSON_FILE,encode(data))
            ERROR=False
            return data
        except Exception as exc:
            print('Cannot refresh; using saved copy:',exc,flush=True)
            ERROR=True
            return previous | {'error':True}
        finally:
            LAST_TRY=time.monotonic()

class LocalServer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path=urllib.parse.urlsplit(self.path).path
        if path in ('/','/index.html'):
            data=BASE.read_bytes()
            mime='text/html'
        elif path=='/clinic-registry.json':
            data=encode(update()).encode('utf8')
            mime='application/json'
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionError,TimeoutError):
            pass

if __name__=='__main__':
    current()
    with http.server.ThreadingHTTPServer(('127.0.0.1',8766),LocalServer) as srv:
        url='http://127.0.0.1:8766/'
        print('Clinic Near Me -',url,'- Press Ctrl+C to close',flush=True)
        threading.Timer(.4,webbrowser.open,args=(url,)).start()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
