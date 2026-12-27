"""Local provider profiles. Only model IDs and profile names leave this module."""
import getpass
import json
import os
import re
import sys
import tempfile
import threading
import urllib.request
from urllib.parse import urlsplit

import store

PRESETS = {
    "openai": "https://api.openai.com/v1",
    "claude": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "grok": "https://api.grok.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "compatible": "",
}
LOCK = threading.RLock()


def config_path():
    return store.DB.parent / "providers.json"


def load():
    try:
        data = json.loads(config_path().read_text(encoding="utf8"))
    except FileNotFoundError:
        data = {"profiles": {}, "active": None}
    if os.getenv("MOLT_API"):
        model = os.getenv("MOLT_MODEL", "")
        data["profiles"]["env"] = dict(
            url=os.environ["MOLT_API"].rstrip("/"), key=os.getenv("MOLT_KEY", ""),
            models=[model] if model else [],
        )
        if data["active"] is None:
            data["active"] = ["env", model]
    return data


def save(data):
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    profiles = {k: v for k, v in data["profiles"].items() if k != "env"}
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as f:
        try:
            json.dump(dict(profiles=profiles, active=data["active"]), f)
            f.flush()
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(profile, path, payload=None):
    headers = {"Content-Type": "application/json"}
    key = profile["key"]
    if path == "/models" and urlsplit(profile["url"]).hostname == "api.anthropic.com":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    elif key:
        headers["Authorization"] = "Bearer " + key
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(profile["url"] + path, body, headers)
    with urllib.request.build_opener(NoRedirect).open(req, timeout=45) as res:
        return json.loads(res.read(8 * 1024 * 1024))


def discover(profile):
    rows = request(profile, "/models")["data"]
    ids = sorted({row["id"] for row in rows if isinstance(row.get("id"), str)
                  and row["id"].isprintable() and row["id"].strip()})
    if not ids:
        raise ValueError("No models returned")
    return ids


def chat(profile, model, system, message):
    messages = [dict(role="system", content=system), dict(role="user", content=message)]
    result = request(profile, "/chat/completions", dict(model=model, messages=messages))
    text = result["choices"][0]["message"]["content"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty model response")
    return text


def complete(system, message):
    data = load()
    if not data["active"]:
        raise ValueError("No model selected")
    name, model = data["active"]
    return chat(data["profiles"][name], model, system, message)


def catalog(data=None):
    data = load() if data is None else data
    return dict(active=":".join(data["active"] or ["local"]),
                models=[name + ":" + model for name, p in data["profiles"].items()
                        for model in p["models"]])


def select(target, data=None):
    if not isinstance(target, str) or not target.strip():
        raise ValueError("Model ID required")
    with LOCK:
        data = load() if data is None else data
        if target == "local":
            data["active"] = []
        else:
            choices = catalog(data)["models"]
            matches = [x for x in choices if target in (x, x.split(":", 1)[1])]
            if not matches:
                matches = [x for x in choices if target.casefold() in x.casefold()]
            if not target.strip() or len(matches) != 1:
                raise ValueError("Use models to find a unique provider:model ID.")
            name, model = matches[0].split(":", 1)
            try:
                chat(data["profiles"][name], model, "Reply only OK.", "Test")
            except Exception as exc:
                raise ValueError("Chat probe failed. Model unchanged.") from exc
            data["active"] = [name, model]
        save(data)
        return catalog(data)["active"]


def command(text, english):
    if text in ("切换到本地模式", "换成本地模式"):
        text = "switch to local"
    if text.lower() in ("models", "模型列表", "查看模型", "当前模型"):
        info = catalog()
        title = "Current: " if english else "当前模型："
        return title + info["active"] + "\n" + "\n".join(info["models"])
    match = (
        re.fullmatch(r"(?:switch (?:model )?to |use model )(.+)", text, re.I)
        or re.fullmatch(r"(?:换成|切换到|切换为)\s*(.+?)\s*模型", text)
        or re.fullmatch(r"(?:把模型换成|模型切换到|切换模型到)\s*(.+)", text)
    )
    if match:
        target = match[1].strip()
        active = select("local" if target in ("本地", "本地模式") else target)
        return ("Switched to " if english else "已切换到 ") + active
    return None


def setup():
    if not sys.stdin.isatty():
        return
    print("Model setup / 模型配置 · Enter: keep current settings")
    names = list(PRESETS)
    for i, name in enumerate(names, 1):
        print(f"  {i}. {name}" + (" (OpenAI-compatible)" if name == "compatible" else ""))
    choice = input("Provider / 服务商 [Enter = skip]: ").strip()
    if not choice:
        return
    if not choice.isdigit() or not 1 <= int(choice) <= len(names):
        raise ValueError("Invalid provider number")
    name = names[int(choice) - 1]
    url = PRESETS[name]
    if not url:
        url = input("Base URL (including /v1): ").strip().rstrip("/")
        name = input("Profile name [compatible]: ").strip() or "compatible"
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or name in set(names[:-1]) | {"env", "local"}:
            raise ValueError("Choose a distinct profile name")
    u = urlsplit(url)
    if not u.hostname or u.username is not None or u.query or u.fragment or not (
        u.scheme == "https" or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"))
    ):
        raise ValueError("Use HTTPS or a loopback URL")
    data = load()
    old = data["profiles"].get(name, {})
    print(url)
    key = getpass.getpass("API key (hidden, Enter reuses same endpoint): ").strip()
    if not key and old.get("url") == url:
        key = old["key"]
    profile = dict(url=url, key=key)
    try:
        models = discover(profile)
    except Exception:
        print("Could not list models. Enter a model ID manually or cancel.")
        models = []
    while True:
        query = input("Filter / 筛选 [Enter = all]: ").strip().lower() if models else ""
        visible = [m for m in models if query in m.lower()]
        for i, model in enumerate(visible, 1):
            print(f"{i}. {model}")
        value = input("Number or model ID / 编号或型号 [/ = filter, Enter = cancel]: ").strip()
        if not value:
            return
        if value == "/":
            continue
        if value.isdigit():
            if not 1 <= int(value) <= len(visible):
                continue
            value = visible[int(value)-1]
        break
    profile["models"] = sorted(set(models + [value]))
    data["profiles"][name] = profile
    if input("Send one billable chat probe and save? / 试连并保存？[y/N] ").lower() == "y":
        print("Active:", select(name + ":" + value, data))
        print("Run ./setup.sh again to add another provider.")


if __name__ == "__main__":
    try:
        setup()
    except (EOFError, KeyboardInterrupt):
        sys.exit("Cancelled")
    except Exception as exc:
        sys.exit("Setup failed. Check endpoint, key and model. " + type(exc).__name__)
