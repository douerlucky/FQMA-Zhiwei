#!/usr/bin/env python3
"""Per-user supervisor for one Zhiwei deployment."""
import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "run"
LOG = ROOT / "logs/watchdog.log"
STATE = RUN / "watchdog-status.json"
WEB = ROOT / "FQMA-Zhiwei"
ENV = ROOT / "envs/Zhiwei-Agent/bin"
HTTP = build_opener(ProxyHandler({}))
PORTS = {"mysql": 13306, "postgres": 15432, "neo4j": 17687, "backend": 9098, "frontend": 9097}
ONTO = {18081: "postgres", 18082: "mysql", 18083: "mysql", 18084: "postgres", 18085: "mysql"}
PORTS.update({f"ontop-{port}": port for port in ONTO})
DB = {"mysql", "postgres", "neo4j"}
STARTUP = 90

def log(message):
    with LOG.open("a") as f:
        print(time.strftime("%F %T"), message, file=f)

def request(port, path, accept, cap=128000):
    req = Request(f"http://127.0.0.1:{port}{path}", headers={"Accept": accept})
    with HTTP.open(req, timeout=5) as resp:
        if accept == "application/javascript" and not resp.headers.get_content_type().endswith("javascript"):
            raise ValueError("invalid-asset-content-type")
        return resp.read(cap)

def probe(name):
    port = PORTS[name]
    if name == "mysql":
        import pymysql
        with pymysql.connect(host="127.0.0.1", port=port, user=os.environ["FQMA_GMQA_MYSQL_USER"],
                             password=os.environ["FQMA_GMQA_MYSQL_PASSWORD"], connect_timeout=4,
                             read_timeout=4) as conn, conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone()[0] == 1
    if name == "postgres":
        import psycopg2
        with psycopg2.connect(host="127.0.0.1", port=port, dbname="kegg",
                              user=os.environ["FQMA_GMQA_POSTGRES_USER"], password=os.environ["FQMA_GMQA_POSTGRES_PASSWORD"],
                              connect_timeout=4, options="-c statement_timeout=4000") as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone()[0] == 1
    if name == "neo4j":
        from neo4j import GraphDatabase, Query
        with GraphDatabase.driver(f"bolt://127.0.0.1:{port}", connection_timeout=4,
                                  connection_acquisition_timeout=6,
                                  auth=(os.environ["FQMA_GMQA_NEO4J_USER"], os.environ["FQMA_GMQA_NEO4J_PASSWORD"])) as driver:
            with driver.session(database="neo4j") as session:
                return session.run(Query("RETURN 1 AS n",timeout=4)).single()["n"] == 1
    if port in ONTO:
        # One mapped value tests Ontop and JDBC without scanning the whole graph.
        prop = {18083:"food_microbiota_index",18085:"microbiota_gene_index"}.get(port,"gene_symbol")
        query = "SELECT ?v WHERE { ?s <http://www.semanticweb.org/ontologies/integrated_gut_microbiota_ontology#"+prop+"> ?v } LIMIT 1"
        data = request(port, "/sparql?"+urlencode({"query":query}), "application/sparql-results+json")
        return bool(json.loads(data)["results"]["bindings"])
    if name == "frontend":
        page = request(port, "/login", "text/html").decode()
        scripts = re.findall(r'<script\b[^>]*\bsrc="(/assets/[^"]+\.js)"', page)
        if not scripts or not request(port,scripts[0],"application/javascript",1):
            return False
    return json.loads(request(port,"/api/health","application/json"))["status"] == "healthy"

def pidfile(name):
    return {"postgres": ROOT/"var/postgres/postmaster.pid", "neo4j": RUN/"neo4j/neo4j.pid"}.get(name, RUN/f"{name}.pid")

def recorded(name):
    try:
        pid = int(pidfile(name).read_text().splitlines()[0])
        path = Path("/proc")/str(pid)
        args = (path/"cmdline").read_bytes().rstrip(b"\0").decode().split("\0")
        if pid <= 1 or not args[0]: return None, False
        owned = path.stat().st_uid == os.getuid()
        if name == "postgres":
            matched = str(ROOT/"var/postgres") in args and (path/"exe").resolve()==(ENV/"postgres").resolve()
        elif name == "mysql":
            matched = "--defaults-file="+str(ROOT/"config/mysql.cnf") in args and (path/"exe").resolve()==ROOT/"apps/mysql/bin/mysqld"
        elif name == "neo4j":
            matched = "org.neo4j.server.CommunityEntryPoint" in args and str(ROOT/"config/neo4j/*")+":"+str(ROOT/"apps/neo4j-deb/usr/share/neo4j/lib/*") in args
        elif name == "backend":
            matched = str(WEB/"backend/app.py") in args and (path/"cwd").resolve()==WEB/"backend"
        elif name == "frontend":
            matched = str(WEB/"frontend/node_modules/vite/bin/vite.js") in args and "preview" in args and (path/"cwd").resolve()==WEB/"frontend"
        else:
            matched = (str(ROOT/"apps/ontop/lib/*")+":"+str(ROOT/"apps/ontop/jdbc/*") in args and "endpoint" in args
                       and "--port" in args and args[args.index("--port")+1:][:1] == [str(PORTS[name])])
        return pid, owned and matched
    except (FileNotFoundError, ProcessLookupError, IndexError, ValueError):
        return None, False
    except (OSError, UnicodeError):
        return 0, False

def listening(port):
    return bool(subprocess.check_output(["ss","-Hln","sport","=",f":{port}"], text=True).strip())

def active_work(name):
    # Do not interrupt the web process or Ontop during a source/model request.
    rows = subprocess.check_output(["ss","-Hntp","state","established"],text=True)
    pid, owned = recorded("backend")
    if not owned: return False
    targets = {443,13306,15432,17687,*ONTO}
    if name.startswith("ontop-"): targets = {PORTS[name]}
    for line in rows.splitlines():
        fields = line.split()
        if f"pid={pid}," in line and int(fields[3].rsplit(":",1)[-1]) in targets:
            return True
    # A live client/proxy TCP connection can include an in-flight query. When
    # the HTTP health check itself hangs, preserve such work until it drains.
    if name == "frontend":
        front, ok = recorded("frontend")
        if ok and any(f"pid={front}," in line and line.split()[2].endswith(":9097") for line in rows.splitlines()):
            return True
    return False

def terminate(name,pid):
    # Pin the Linux process via pidfd, then recheck pidfile+uid+argv. PID reuse
    # cannot direct the signal at a new process between inspection and delivery.
    import select
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        descriptor=os.pidfd_open(pid)
        send=lambda fd: signal.pidfd_send_signal(fd, signal.SIGTERM)
    else:
        # The deployed Conda runtime was built against pre-pidfd headers.
        # Its Linux/x86_64 kernel supports both syscalls.
        import ctypes
        import platform
        if platform.system()!="Linux" or platform.machine()!="x86_64":
            raise RuntimeError("pidfd-unavailable")
        libc=ctypes.CDLL(None, use_errno=True)
        def syscall(number, *args):
            result=libc.syscall(number, *args)
            if result < 0: raise OSError(ctypes.get_errno(), "pidfd syscall failed")
            return result
        descriptor=syscall(434,pid,0)
        send=lambda fd: syscall(424,fd,int(signal.SIGTERM),ctypes.c_void_p(),0)
    try:
        if recorded(name)!=(pid,True): raise RuntimeError("process-identity-changed")
        send(descriptor)
        poll=select.poll();poll.register(descriptor,select.POLLIN)
        if not poll.poll(12000): raise RuntimeError("graceful-stop-timeout")
    finally: os.close(descriptor)

def start(name):
    cmd = {"mysql":[ROOT/"apps/mysql/bin/mysqld","--defaults-file="+str(ROOT/"config/mysql.cnf"),"--daemonize"],
           "postgres":[ENV/"pg_ctl","-D",ROOT/"var/postgres","-l",ROOT/"logs/postgres.log","-w","start"],
           "neo4j":[ROOT/"bin/start-neo4j"]}.get(name)
    if not cmd:
        cmd = [ROOT/"bin/start-ontop",str(PORTS[name])] if name.startswith("ontop-") else [ROOT/"bin/start-app"]
    if name in DB and not all((ROOT/".deploy"/f).is_file() for f in ("mysql-import.ok","pg-import.ok")):
        raise RuntimeError("initial-import-unconfirmed")
    with LOG.open("a") as f: subprocess.run(cmd,cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,timeout=STARTUP,check=True)

def recover(name,failures):
    pid,owned=recorded(name)
    if pid is not None:
        if not owned: return "pid-identity-conflict"
        if name in DB: return "live-database-needs-review"
        if failures < 3: return "waiting-for-repeat"
        try:
            if probe(name): return "recovered-before-restart"
        except Exception: pass
        if active_work(name): return "active-request-deferred"
        terminate(name,pid)
    if listening(PORTS[name]): return "port-in-use"
    start(name)
    return "started"

def save(status):
    temp=STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(status,ensure_ascii=False,indent=2)+"\n");temp.replace(STATE)

def main():
    os.umask(0o077)
    if (RUN/"watchdog.pause").exists(): return
    with (RUN/"watchdog.lock").open("a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        try: old=json.loads(STATE.read_text())
        except (OSError,ValueError): old={}
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        now=int(time.time())
        previous=old.get("services",{}) if old.get("boot")==boot else {}
        services={}
        for name,port in PORTS.items():
            before=previous.get(name,{})
            item={"failures":0,"attempts":0,"retry_after":0}
            try:
                if not probe(name): raise ValueError("invalid-health-response")
                item["state"]="healthy"
            except Exception as exc:
                pid,_=recorded(name)
                n=before.get("failures",0)+1 if pid==before.get("failed_pid") else 1
                item["failed_pid"]=pid
                tries=before.get("attempts",0); retry=before.get("retry_after",0)
                dependency=ONTO.get(port,"backend" if name=="frontend" else None)
                action="backoff"
                if dependency and services.get(dependency,{}).get("state")!="healthy" and (port in ONTO or listening(port)):
                    action="waiting-for-"+dependency
                elif now >= retry:
                    try: action=recover(name,n)
                    except Exception as error: action="recovery-error-"+type(error).__name__
                    if action=="started" or action.startswith("recovery-error"):
                        tries+=1
                        retry=now+min(900,60*2**min(4,tries-1))
                item.update(state="unhealthy",error=type(exc).__name__,failures=n,attempts=tries,retry_after=retry,action=action)
                if action in {"started","recovered-before-restart"}:
                    try:
                        if probe(name): item["state"]="healthy"
                    except Exception: pass
            if before.get("state")!=item["state"] or (item.get("action") and before.get("action")!=item.get("action")):
                log(f"{name} {item['state']} {item.get('action','')}")
            services[name]=item
        disk=os.statvfs(ROOT)
        free=disk.f_bavail*disk.f_frsize
        if free<5*1024**3 and old.get("free_bytes",free+10*1024**3)>=5*1024**3: log("data free space below 5 GiB")
        save({"checked_at":int(time.time()),"boot":boot,"free_bytes":free,"services":services})

if __name__=="__main__": main()
