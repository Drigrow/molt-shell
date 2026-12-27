import base64
import providers
import datetime
import html
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from agent import submit, summarize
from jobs import SCRIPT_WARNING, cron, execute
from store import SnapshotExpired, connection, read, recover, save

ROOT = Path(__file__).parent
NONCE = secrets.token_urlsafe(32)


def tick():
    with connection() as db:
        _, state = read(db)
    for j in state["jobs"]:
        schedule = j["schedule"]
        if not j["active"]:
            continue
        # A previous fetch/script may have taken us into the next minute.
        now = int(time.time())
        invalid = False
        if isinstance(schedule, int):
            if j["last"] and now - j["last"] < schedule * 60:
                continue
        elif j["last"] // 60 == now // 60:
            continue
        else:
            try:
                if not cron(schedule, datetime.datetime.fromtimestamp(now)):
                    continue
            except ValueError:
                # An older snapshot can contain a malformed expression.
                invalid = True
        with connection() as db:
            _, s = read(db)
            if j not in s["jobs"]:
                continue
            # Claim a run before doing IO.
            index = s["jobs"].index(j)
            if invalid:
                s["jobs"][index].update(active=False, status="Cron 无效，已暂停")
                save(db, s, "调度")
                continue
            j["last"] = now
            s["jobs"][index] = j
            save(db, s, "调度")
        try:
            digest, body = execute(j)
            if body and digest != j["digest"] and j.get("instruction"):
                body = summarize(j["instruction"], body)
            status = "正常"
        except Exception as exc:
            status = "失败 / " + type(exc).__name__
            digest, body = "", ""
        with connection() as db:
            _, s = read(db)
            if j not in s["jobs"]:
                continue
            current = s["jobs"][s["jobs"].index(j)]
            current["status"] = status
            if body and digest != j["digest"]:
                old = next((p for p in s["posts"] if p.get("job") == j["id"]), None)
                if old or len(s["posts"]) < 100:
                    if old:
                        s["posts"].remove(old)
                    s["posts"].insert(
                        0,
                        dict(
                            id=old["id"] if old else secrets.token_hex(5),
                            stamp=now,
                            title=j["name"],
                            body=body[:1800],
                            job=j["id"],
                            published=j.get("autoPublish", False),
                            pinned=old["pinned"] if old else False,
                        ),
                    )
                    current["digest"] = digest
                else:
                    current["status"] = "内容已满"
            save(db, s, "调度")


WAKE = threading.Event()


def next_delay(jobs, now):
    # Cron can change at a minute boundary. Intervals keep their own seconds.
    delay = 60 - now % 60
    for job in jobs:
        if job["active"] and isinstance(job["schedule"], int):
            due = job["last"] + job["schedule"] * 60
            if not job["last"] or due <= now:
                return 0
            if due < now + delay:
                delay = due - now
    return delay


def worker():
    while True:
        WAKE.clear()
        start = time.time()
        try:
            tick()
            with connection() as db:
                _, state = read(db)
            now = time.time()
            if start // 60 != now // 60:
                continue
            WAKE.wait(next_delay(state["jobs"], now))
        except Exception as e:
            print("scheduler:", type(e).__name__, file=sys.stderr)
            WAKE.wait(60 - time.time() % 60)


def rescue(message="", lang="zh"):
    with connection() as db:
        rows = db.execute(
            "SELECT id,stamp,reason FROM history ORDER BY id DESC"
        ).fetchall()
    page = (
        """<!doctype html><html lang="zh"><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
    <title>molt Rescue</title><h1>molt / 救援</h1><p>恢复界面保留内容和任务。回滚整个快照会暂停所有任务。</p>
    %s<form method=post><input type=hidden name=nonce value="%s">
    <button name=action value=reset>恢复默认界面</button>
    <button name=action value=pause>暂停全部任务</button>
    <p><a href="/">返回主站</a></p><hr>"""
        % (
            "".join(
                f'<p role="alert">{html.escape(note)}</p>'
                for note in (SCRIPT_WARNING, message)
                if note
            ),
            NONCE,
        )
    )
    for i, stamp, reason in rows:
        page += f'<p><button name=action value="{i}">回滚 #{i}</button> {time.strftime("%F %T", time.localtime(stamp))} {html.escape(reason)}</p>'
    if lang == "en":
        for zh, en in {
            'lang="zh"': 'lang="en"', 'href="/"': 'href="/?lang=en"',
            "恢复界面保留内容和任务。回滚整个快照会暂停所有任务。":
                "Reset keeps posts and jobs. Restoring a snapshot pauses all jobs.",
            "恢复默认界面": "Reset layout", "暂停全部任务": "Pause all jobs",
            "返回主站": "Back to molt", "回滚 #": "Restore #", "救援": "Recovery",
            "调度": "Scheduler", "撤销": "Undo",
            "表单已失效，请重试。": "Form expired. Please retry.",
            "救援请求无效，请重新选择。": "Invalid request. Choose again.",
            "快照已过期，请从最新列表选择": "Snapshot expired. Choose from the updated list.",
        }.items():
            page = page.replace(zh, en)
        if SCRIPT_WARNING:
            page = page.replace(html.escape(SCRIPT_WARNING), "Invalid MOLT_SCRIPTS. Scripts disabled until fixed and restarted.")
    return page + "</form></html>"


class Handler(BaseHTTPRequestHandler):
    def send(self, data, kind="text/html; charset=utf-8", code=200):
        if isinstance(data, str):
            data = data.encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        self.wfile.write(data)

    def language(self):
        lang = parse_qs(self.path.partition("?")[2]).get("lang", [""])[0]
        if lang in ("en", "zh"):
            return lang
        return "zh" if self.headers.get("Accept-Language", "zh").lower().startswith("zh") else "en"

    def recovery_path(self):
        return self.path.split("?", 1)[0].rstrip("/") in (
            "/shell",
            "/rescue",
            "/recovery",
        )

    def auth(self):
        rescue_path = self.recovery_path()
        user = "shell" if rescue_path else "admin"
        password = os.environ["MOLT_RESCUE" if rescue_path else "MOLT_PASSWORD"]
        expected = b"Basic " + base64.b64encode((user + ":" + password).encode())
        if secrets.compare_digest(
            self.headers.get("Authorization", "").encode(), expected
        ):
            return True
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.send_header("WWW-Authenticate", f'Basic realm="molt {user}"')
        self.end_headers()
        return False

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/board/":
            path = "/board"
        if path in ("/app.js", "/style.css", "/board"):
            file, kind = {
                "/app.js": ("app.js", "text/javascript"),
                "/style.css": ("style.css", "text/css"),
                "/board": ("index.html", "text/html"),
            }[path]
            return self.send((ROOT / file).read_bytes(), kind + "; charset=utf-8")
        public = path == "/feed"
        if not public and not self.auth():
            return
        if self.recovery_path():
            return self.send(rescue(lang=self.language()))
        if path == "/models":
            info = providers.catalog()
            return self.send(json.dumps(info), "application/json", 503 if "error" in info else 200)
        if path == "/":
            return self.send((ROOT / "index.html").read_bytes())
        if path in ("/state", "/feed"):
            with connection() as db:
                rev, s = read(db)
            if public:
                fields = ("id", "title", "body", "stamp", "published", "pinned")
                s["posts"] = [
                    {k: p[k] for k in fields} for p in s["posts"] if p["published"]
                ]
                s["jobs"] = []
                s["theme"] = {
                    k: v
                    for k, v in s["theme"].items()
                    if k
                    not in (
                        "hint",
                        "x",
                        "y",
                        "width",
                        "text",
                        "bar",
                        "barRadius",
                        "barSize",
                    )
                }
            else:
                info = providers.catalog()
                s["model"] = info["active"]
                if "error" in info:
                    s["modelError"] = info["error"]
                s["mode"] = "模型" if s["model"] != "local" else "本地"
            return self.send(json.dumps(dict(s, rev=rev)), "application/json")
        self.send_error(404)

    def submit_rescue(self, raw):
        try:
            form = parse_qs(raw.decode(), keep_blank_values=True)
            if form.get("nonce") != [NONCE]:
                return self.send(rescue("表单已失效，请重试。", self.language()), code=403)
            actions = form.get("action", [])
            if len(actions) != 1:
                raise ValueError
            recover(actions[0])
            WAKE.set()
        except SnapshotExpired as exc:
            return self.send(rescue(str(exc), self.language()), code=409)
        except ValueError:
            return self.send(rescue("救援请求无效，请重新选择。", self.language()), code=400)
        self.send_response(303)
        self.send_header("Location", self.path.partition("?")[0] + "?lang=" + self.language())
        self.end_headers()

    def do_POST(self):
        if not self.auth():
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self.send_error(400)
        if not 0 < length <= 20000:
            return self.send_error(413)
        raw = self.rfile.read(length)
        if self.recovery_path():
            return self.submit_rescue(raw)
        if self.path not in ("/ask", "/models") or self.headers.get("X-molt") != "1":
            return self.send_error(403)
        if self.path == "/models":
            try:
                active = providers.select(json.loads(raw)["model"])
            except providers.ModelError as exc:
                status = 503 if isinstance(exc, providers.ConfigError) else 400
                return self.send(json.dumps(dict(error=str(exc))), "application/json", status)
            except (ValueError, TypeError, KeyError, RecursionError):
                return self.send('{"error":"Model ID required"}', "application/json", 400)
            return self.send(json.dumps(dict(active=active)), "application/json")
        lang = self.language()
        try:
            payload = json.loads(raw)
            lang = payload.get("lang", lang)
            result = submit(payload["command"], lang, payload.get("focus"))
            WAKE.set()
        except providers.ModelError as exc:
            reply = ("Failed: " + str(exc) if lang == "en" else "未完成 · " + exc.zh)[:500]
        except Exception as e:
            reply = "未完成 · " + (
                str(e)[:100] if type(e) == ValueError else type(e).__name__
            )
            if lang == "en":
                detail = str(e) if type(e) == ValueError and str(e).isascii() else "Check the command, values and configuration."
                reply = "Failed: " + detail[:120]
        else:
            return self.send(json.dumps(dict(result, error=False)), "application/json")
        self.send(json.dumps(dict(reply=reply, error=True)), "application/json")


if __name__ == "__main__":
    os.umask(0o077)
    if "--tick" in sys.argv:
        tick()
        sys.exit()
    if (
        not all(len(os.getenv(k, "")) >= 16 for k in ("MOLT_PASSWORD", "MOLT_RESCUE"))
        or os.environ["MOLT_PASSWORD"] == os.environ["MOLT_RESCUE"]
    ):
        sys.exit("请运行 ./setup.sh，设置两个不同的强密码")
    http = ThreadingHTTPServer(
        (os.getenv("MOLT_HOST", "127.0.0.1"), int(os.getenv("MOLT_PORT", "8787"))),
        Handler,
    )
    if os.getenv("MOLT_EXTERNAL_CRON") != "1":
        threading.Thread(target=worker, daemon=True).start()
    try:
        http.serve_forever()
    except KeyboardInterrupt:
        http.server_close()
