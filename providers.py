"""Local provider profiles. Only model IDs and profile names leave this module."""
import getpass
import json
import os
import re
import sys
import tempfile
import threading
import urllib.request
from urllib.parse import urlencode, urlsplit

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
CONFIG_ERROR = "Cannot load providers.json. Using local mode. Back up and repair the file."
CONFIG_ERROR_ZH = "模型配置异常，已使用本地模式。请备份并修复 providers.json。"


class ModelError(ValueError):
    """Operator guidance, never a raw provider response."""

    def __init__(self, message, zh=None):
        super().__init__(message)
        self.zh = zh or message


class ConfigError(ModelError):
    """An unreadable or changed file must not be overwritten."""


def config_path():
    return store.DB.parent / "providers.json"


def valid_url(url):
    if not isinstance(url, str) or not url.isprintable() or any(c.isspace() for c in url):
        return False
    try:
        u = urlsplit(url)
        if u.port == 0:
            return False
    except ValueError:
        return False
    if not u.hostname or u.username is not None or u.query or u.fragment:
        return False
    return u.scheme == "https" or (
        u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")
    )


def valid_id(value, key=""):
    if not isinstance(value, str) or not value or not value.isprintable() or value != value.strip():
        return False
    # Do not surface credentials echoed in place of an ID by a misconfigured gateway.
    return not key or (value != key and "Bearer " + key not in value)


def valid_config(data):
    if not isinstance(data, dict) or "active" not in data or not isinstance(data.get("profiles"), dict):
        return False
    profiles = data["profiles"]
    for name, profile in profiles.items():
        if name in ("env", "local") or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
            return False
        if not isinstance(profile, dict) or not valid_url(profile.get("url")):
            return False
        key, models = profile.get("key"), profile.get("models")
        if not isinstance(key, str) or not key.isprintable():
            return False
        if not isinstance(models, list) or not all(valid_id(model, key) for model in models):
            return False
    active = data["active"]
    if active is None or active == []:
        return True
    if not isinstance(active, list) or len(active) != 2 or not all(isinstance(v, str) for v in active):
        return False
    name, model = active
    return name == "env" or (name in profiles and model in profiles[name]["models"])


def revision(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def load():
    try:
        with config_path().open(encoding="utf8") as f:
            data = json.load(f)
            version = revision(os.fstat(f.fileno()))
        if not valid_config(data):
            raise ValueError
    except FileNotFoundError:
        data = {"profiles": {}, "active": None}
        version = None
    except (OSError, ValueError, RecursionError):
        # Never route a command to a different provider on config failure.
        return dict(profiles={}, active=[], error=CONFIG_ERROR)
    # Older versions pinned the env model ID even after .env changed.
    if data["active"] and data["active"][0] == "env":
        data["active"] = None
    if os.getenv("MOLT_API"):
        model = os.getenv("MOLT_MODEL", "")
        data["profiles"]["env"] = dict(
            url=os.environ["MOLT_API"].rstrip("/"), key=os.getenv("MOLT_KEY", ""),
            models=[model] if model else [],
        )
        if data["active"] is None:
            data["active"] = ["env", model]
    return dict(profiles=data["profiles"], active=data["active"], version=version)


def save(data):
    if data.get("error"):
        raise ConfigError(CONFIG_ERROR)
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    profiles = {k: v for k, v in data["profiles"].items() if k != "env"}
    active = data["active"]
    if active and active[0] == "env":
        active = None  # Follow .env on restart. An explicit [] still means local.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as f:
        try:
            json.dump(dict(profiles=profiles, active=active), f)
            f.flush()
            # Setup and the HTTP server can be running in different processes.
            if "version" in data:
                try:
                    current = revision(path.stat())
                except FileNotFoundError:
                    current = None
                if current != data["version"]:
                    raise ConfigError(
                        "Model settings changed. Retry with the current configuration.",
                        "模型配置已更新，请重新选择。",
                    )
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
    if path.partition("?")[0] == "/models" and urlsplit(profile["url"]).hostname == "api.anthropic.com":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    elif key:
        headers["Authorization"] = "Bearer " + key
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(profile["url"] + path, body, headers)
    with urllib.request.build_opener(NoRedirect).open(req, timeout=45) as res:
        return json.loads(res.read(8 * 1024 * 1024))


def discover(profile):
    # Build every page on the same endpoint. Never follow a provider-supplied URL.
    ids, seen = set(), set()
    path = "/models"
    while True:
        if path in seen or len(seen) >= 20:
            raise ValueError("Incomplete model list")
        seen.add(path)
        page = request(profile, path)
        if not isinstance(page, dict) or not isinstance(page.get("data"), list) or page.get("error"):
            raise ValueError("Invalid model list")
        for row in page["data"]:
            if isinstance(row, dict) and valid_id(row.get("id"), profile.get("key")):
                ids.add(row["id"])
        if page.get("has_more"):
            param, cursor = "after_id", page.get("last_id")
        elif page.get("nextPageToken"):
            param, cursor = "pageToken", page["nextPageToken"]
        else:
            break
        if not valid_id(cursor, profile.get("key")):
            raise ValueError("Missing model cursor")
        path = "/models?" + urlencode({param: cursor})
    if not ids:
        raise ValueError("No models returned")
    return sorted(ids)


def chat(profile, model, system, message):
    messages = [dict(role="system", content=system), dict(role="user", content=message)]
    result = request(profile, "/chat/completions", dict(model=model, messages=messages))
    if result.get("error"):
        raise ValueError("Model request failed")
    text = result["choices"][0]["message"]["content"]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty model response")
    return text


def complete(system, message):
    data = load()
    if not data["active"]:
        raise ValueError("No model selected")
    name, model = data["active"]
    try:
        return chat(data["profiles"][name], model, system, message)
    except ValueError as exc:
        # urllib validation errors can contain the raw Authorization header.
        raise ModelError("Check the model and its configuration.", "请检查模型和服务商配置。") from exc


def catalog(data=None):
    data = load() if data is None else data
    if data.get("error"):
        return dict(active="local", models=[], error=CONFIG_ERROR)
    return dict(active=":".join(data["active"] or ["local"]),
                models=[name + ":" + model for name, p in data["profiles"].items()
                        for model in p["models"]])


def resolve(profiles, target):
    # IDs can contain colons themselves (e.g. vendor/model:free).
    prefix, sep, suffix = target.partition(":")
    if sep and prefix in profiles:
        profiles = {prefix: profiles[prefix]}
        target = suffix.strip()
    choices = [(name, model) for name, p in profiles.items() for model in p["models"]]
    matches = [pair for pair in choices if pair[1] == target]
    if not matches:
        matches = [pair for pair in choices if pair[1].casefold() == target.casefold()]
    if not matches and target and ":" not in target:
        matches = [pair for pair in choices if target.casefold() in pair[1].casefold()]
    if not target or not matches:
        raise ModelError("No match. Type models to see available IDs.", "未找到型号，请输入「模型列表」查看。")
    if len(matches) > 1:
        examples = [f"{name}:{model}" for name, model in matches[:3]]
        raise ModelError(
            "Use a unique provider:model ID. Matches include " + ", ".join(examples),
            "匹配到多个型号，请指定完整名称，例如" + "或".join(f"「换成 {item} 模型」" for item in examples),
        )
    return matches[0]


def select(target, data=None):
    if not isinstance(target, str) or not target.strip():
        raise ValueError("Model ID required")
    target = target.strip()
    with LOCK:
        data = load() if data is None else data
        if data.get("error"):
            raise ConfigError(CONFIG_ERROR, CONFIG_ERROR_ZH)
        if target == "local":
            data["active"] = []
        else:
            name, model = resolve(data["profiles"], target)
            try:
                chat(data["profiles"][name], model, "Reply only OK.", "Test")
            except Exception as exc:
                raise ModelError(
                    "Chat probe failed. Model unchanged. Check the endpoint, key and model.",
                    "试连失败，已保留原模型。请检查服务地址、密钥和型号。",
                ) from exc
            data["active"] = [name, model]
        try:
            save(data)
        except OSError as exc:
            raise ConfigError(
                "Could not save providers.json. Check permissions and free space.",
                "无法保存 providers.json，请检查文件权限和剩余空间。",
            ) from exc
        return catalog(data)["active"]


def command(text, english):
    if text in ("切换到本地模式", "换成本地模式"):
        text = "switch to local"
    if text.lower() in ("models", "模型列表", "查看模型", "当前模型"):
        info = catalog()
        if info.get("error"):
            return CONFIG_ERROR if english else CONFIG_ERROR_ZH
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
    if not valid_url(url):
        raise ModelError("Use HTTPS or a loopback URL")
    data = load()
    if data.get("error"):
        raise ConfigError(CONFIG_ERROR)
    old = data["profiles"].get(name, {})
    if old and old["url"] != url:
        raise ModelError("Profile already uses another endpoint. Choose a different profile name.")
    print(url)
    key = getpass.getpass("API key (hidden, Enter reuses same endpoint): ").strip()
    if not key and old:
        key = old["key"]
    profile = dict(url=url, key=key)
    try:
        models = discover(profile)
    except Exception:
        print("Could not list models. Enter a model ID manually or cancel.")
        models = []
    # A temporary discovery failure must not erase other switch targets.
    cached = old["models"] if not models and old.get("key") == key else []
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
        if visible and value.isdecimal():
            if not 1 <= int(value) <= len(visible):
                continue
            value = visible[int(value)-1]
        if not valid_id(value, key):
            print("Invalid model ID. Enter a model ID or press Enter to cancel.")
            continue
        break
    profile["models"] = sorted(set(models + cached + [value]))
    data["profiles"][name] = profile
    if input("Send one billable chat probe and save? / 试连并保存？[y/N] ").lower() == "y":
        print("Active:", select(name + ":" + value, data))
        print("Run ./setup.sh again to add another provider.")


if __name__ == "__main__":
    try:
        setup()
    except (EOFError, KeyboardInterrupt):
        sys.exit("Cancelled")
    except ModelError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Setup failed. Check endpoint, key and model. " + type(exc).__name__)
