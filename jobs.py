"""Single-worker scheduler helpers. No shell or credentials in model input."""

import datetime
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit


def load_scripts(raw):
    scripts = json.loads(raw)
    if not isinstance(scripts, dict):
        raise ValueError
    for name, argv in scripts.items():
        if (
            not name.strip()
            or not isinstance(argv, list)
            or not argv
            or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
            or not os.path.isabs(argv[0])
        ):
            raise ValueError
    return scripts


SCRIPT_WARNING = ""
try:
    SCRIPTS = load_scripts(os.getenv("MOLT_SCRIPTS", "{}"))
except (ValueError, RecursionError):
    # Bad configuration must not take the independent rescue page offline.
    SCRIPTS = {}
    SCRIPT_WARNING = "MOLT_SCRIPTS 配置无效，本地脚本已停用。请修正配置并重启。"
    print(SCRIPT_WARNING, file=sys.stderr)


def cron(expr, now=None):
    now = now or datetime.datetime.now()
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("Cron 需要五个字段")
    matches = []
    for field, val, lo, hi in zip(
        fields,
        [now.minute, now.hour, now.day, now.month, now.isoweekday() % 7],
        [0, 0, 1, 1, 0],
        [59, 23, 31, 12, 7],
    ):
        values = set()
        for part in field.split(","):
            match = re.fullmatch(r"(\*|[0-9]+(?:-[0-9]+)?)(?:/([0-9]+))?", part)
            if not match:
                raise ValueError("Cron 格式错误")
            span, stride = match.groups()
            step = int(stride or "1")
            if span == "*":
                a, b = lo, hi
            elif "-" in span:
                a, b = map(int, span.split("-"))
            elif stride:
                raise ValueError("Cron 步长需要星号或范围")
            else:
                a = b = int(span)
            if not lo <= a <= b <= hi or step <= 0:
                raise ValueError("Cron 范围错误")
            values.update(range(a, b + 1, step))
        matches.append(val in values or (hi == 7 and val == 0 and 7 in values))
    minute, hour, day, month, week = matches
    # A leading wildcard counts even with a step, as in */2.
    wildcard = fields[2].startswith("*") or fields[4].startswith("*")
    date = day and week if wildcard else day or week
    return minute and hour and month and date


def target(url):
    u = urlsplit(url)
    if (
        u.scheme not in ("https", "http")
        or not u.hostname
        or u.username is not None
        or u.port not in (None, 80, 443)
    ):
        raise ValueError("只接受 HTTP(S) 公开地址，端口 80/443")
    return u


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def fetch(url):
    for _ in range(4):
        u = target(url)
        host = u.hostname.encode("idna").decode()
        secure = u.scheme == "https"
        port = u.port or (443 if secure else 80)
        # Pin the connection to the checked address, including on redirects.
        ip = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0]
        addr = ipaddress.ip_address(ip)
        trusted = {
            x.strip().lower()
            for x in os.getenv("MOLT_FAKEIP_HOSTS", "").split(",")
            if x.strip()
        }
        fakeip = (
            secure
            and port == 443
            and host in trusted
            and addr in ipaddress.ip_network("198.18.0.0/15")
        )
        if not fakeip and (
            not addr.is_global
            or addr.is_multicast
            or addr.is_reserved
            or getattr(addr, "ipv4_mapped", None)
        ):
            raise ValueError("拒绝访问内部地址")
        conn = http.client.HTTPConnection(host, port, timeout=10)
        try:
            conn.sock = socket.create_connection((ip, port), timeout=10)
            if secure:
                conn.sock = ssl.create_default_context().wrap_socket(
                    conn.sock, server_hostname=host
                )
            conn.request(
                "GET",
                (u.path or "/") + ("?" + u.query if u.query else ""),
                headers={
                    "User-Agent": "molt/0.1",
                    "Host": u.netloc.encode("idna").decode(),
                },
            )
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                url = urljoin(url, r.getheader("Location", ""))
                continue
            if r.status != 200:
                raise ValueError("HTTP %s" % r.status)
            raw = r.read(524288).decode(
                r.headers.get_content_charset() or "utf8", "replace"
            )
            if (
                "html" in r.headers.get_content_type()
                or "xml" in r.headers.get_content_type()
            ):
                parser = Text()
                parser.feed(raw)
                raw = " ".join(parser.parts)
            return " ".join(raw.split())
        finally:
            conn.close()
    raise ValueError("重定向过多")


def execute(job):
    kind, source = job["kind"], job["source"]
    if kind == "script":
        argv = SCRIPTS[source]
        if not isinstance(argv, list) or not os.path.isabs(argv[0]):
            raise ValueError("脚本需配置绝对路径")
        subprocess.run(
            argv,
            env={"PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=True,
        )
        return "", ""
    if kind == "search":
        endpoint = os.getenv("MOLT_SEARCH")
        if not endpoint:
            raise ValueError("缺少 MOLT_SEARCH")
        results = json.loads(
            fetch(endpoint + "?" + urlencode(dict(q=source, format="json")))
        )
        body = "\n".join(f"{x['title']} — {x['url']}" for x in results["results"][:6])
    else:
        body = fetch(source)
    if not body:
        raise ValueError("没有可读结果")
    return hashlib.sha256(body.encode()).hexdigest(), body[:10000]
