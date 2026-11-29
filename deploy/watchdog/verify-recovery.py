#!/usr/bin/env python3
"""Exercise the installed watchdog against one isolated localhost service."""
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

production=Path(os.environ["APP_DATA_DIR"]).resolve()
spec=importlib.util.spec_from_file_location("watchdog",production/"bin/zhiwei-watchdog.py")
watch=importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)
root=Path(tempfile.mkdtemp(prefix="fault-",dir=production/".deploy"))
with socket.socket() as sock:
    sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
for d in ("run","logs","bin","FQMA-Zhiwei/backend"):
    (root/d).mkdir(parents=True)
watch.ROOT=root
watch.RUN=root/"run"
watch.STATE=watch.RUN/"watchdog-status.json"
watch.LOG=root/"logs/watchdog.log"
watch.WEB=root/"FQMA-Zhiwei"
watch.PORTS={"backend":port}
f=watch.WEB/"backend/app.py"
marker=root/"failing"
f.write_text("""from http.server import BaseHTTPRequestHandler, HTTPServer
import os,sys
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        failure=os.path.exists(sys.argv[2])
        self.send_response(503 if failure else 200)
        self.end_headers()
        self.wfile.write(b'{"status":"healthy"}')
HTTPServer(('127.0.0.1',int(sys.argv[1])),Handler).serve_forever()
""")
launcher=root/"bin/start-app"
launcher.write_text(f"""#!/bin/bash
set -e
cd '{f.parent}'
rm -f -- '{marker}'
nohup '{sys.executable}' '{f}' '{port}' '{marker}' >'{root}/logs/server.log' 2>&1 < /dev/null &
echo $! > '{watch.RUN}/backend.pid'
for i in {{1..40}};do curl --noproxy '*' -fsS --max-time 1 -o /dev/null 'http://127.0.0.1:{port}/api/health' 2>/dev/null && exit 0;sleep .1;done
exit 1
""")
launcher.chmod(0o700)
def check():
    watch.main()
    return json.loads(watch.STATE.read_text())["services"]["backend"]
def finish():
    pid,owned=watch.recorded("backend")
    if owned: watch.terminate("backend",pid)
try:
    status=check()
    assert status.get("state")=="healthy" and status.get("action")=="started",status
    originally,owned=watch.recorded("backend");assert owned
    assert check()["state"]=="healthy"
    marker.touch()
    assert check()["action"]=="waiting-for-repeat"
    assert check()["action"]=="waiting-for-repeat"
    assert watch.recorded("backend")== (originally,True)
    status=check();assert status["state"]=="healthy" and status["action"]=="started",status
    restarted,owned=watch.recorded("backend");assert owned and restarted!=originally
    print("PASS missing service started and responding; two transient errors kept PID; third failed probe recovered HTTP at new PID")
    assert check()["state"]=="healthy"
    finish()
    (watch.RUN/"backend.pid").write_text(str(os.getpid()))
    assert check().get("action")=="pid-identity-conflict"
    (watch.RUN/"backend.pid").unlink()
    with socket.socket() as other:
        other.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        other.bind(("127.0.0.1",port));other.listen(1)
        # The listener is occupied and deliberately does not answer HTTP.
        assert watch.recover("backend",3)=="port-in-use"
    launcher.write_text("#!/bin/sh\nexit 7\n")
    status=check();assert status["action"].startswith("recovery-error-") and status["attempts"]==1
    assert check().get("action")=="backoff"
    print("PASS unrelated PID and foreign listener preserved; failing launcher entered retry backoff")
finally:
    finish()
print("All tests used only the temporary port",port)
