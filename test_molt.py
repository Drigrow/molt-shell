import base64
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import agent
import providers
import jobs
import server
import store


class SiteTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for change in [
            patch.dict(agent.pending, clear=True),
            patch.dict(jobs.SCRIPTS, clear=True),
            patch.object(store, "DB", Path(temp.name) / "test.sqlite"),
            patch.dict(
                os.environ,
                dict(MOLT_API="", MOLT_PASSWORD="a" * 20, MOLT_RESCUE="b" * 20),
            ),
        ]:
            change.start()
            self.addCleanup(change.stop)

    def state(self):
        with store.connection() as db:
            return store.read(db)[1]

    def confirm(self, answer):
        self.assertIn("确认 ", answer)
        agent.ask(re.search("确认 [0-9a-f]+", answer)[0])

    def start_web(self):
        http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

        def request(path, user="", data=None, **headers):
            client = HTTPConnection(*http.server_address, timeout=5)
            if user:
                creds = user + ":" + ("a" if user == "admin" else "b") * 20
                headers["Authorization"] = (
                    "Basic " + base64.b64encode(creds.encode()).decode()
                )
            client.request("POST" if data else "GET", path, data, headers)
            resp = client.getresponse()
            body = resp.read().decode()
            client.close()
            return resp.status, body

        return request


class App(SiteTest):
    def test_cron(self):
        monday = datetime.datetime(2026, 12, 28, 8, 30)
        self.assertTrue(jobs.cron("*/15 7-9 * 12 1,3", monday))
        self.assertFalse(jobs.cron("0 * * * *", monday))
        with self.assertRaises(ValueError):
            jobs.cron("60 * * * *")

    def test_cron_calendar_and_syntax(self):
        sunday = datetime.datetime(2026, 12, 27, 8)
        monday = sunday + datetime.timedelta(days=1)
        for spec in ("0 8 * * 7", "0 8 * * 0", "0 8 27 * 1", "0 8 */2 * 0"):
            with self.subTest(spec=spec):
                self.assertTrue(jobs.cron(spec, sunday))
        self.assertTrue(jobs.cron("0 8 27 * 1", monday))
        self.assertFalse(jobs.cron("0 8 */1 * 1", sunday))
        self.assertFalse(jobs.cron("0 8 28 * */1", sunday))
        self.assertFalse(jobs.cron("0 8 */2 * 1", monday))
        for field in ("*/", "5-", "5-/2", "1/5", "*/0", "1,,2", "+1", "0-60"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                jobs.cron(field + " * * * *", monday)

    def test_tick_claims_the_minute_it_matched(self):
        # A slow first job crosses a minute boundary before we check the next.
        agent.ask("监测 第二 https://example.org 1 8 * * *")
        agent.ask("监测 第一 https://example.org 1")
        start = int(datetime.datetime(2026, 12, 27, 8, 0, 59).timestamp())
        with (
            patch.object(server, "time") as clock,
            patch.object(server, "execute", return_value=("hash", "text")) as run,
        ):
            clock.time.side_effect = [start, start + 2, start + 3, start + 3]
            server.tick()
            server.tick()
        names = [a.args[0]["name"] for a in run.call_args_list]
        self.assertEqual(names, ["第一", "第二"])
        self.assertEqual(self.state()["jobs"][1]["last"], start + 2)

    def test_invalid_legacy_cron_does_not_block_other_jobs(self):
        agent.ask("监测 正常 https://example.org 1")
        agent.ask("监测 旧任务 https://example.org 1")
        with store.connection() as db:
            state = store.read(db)[1]
            state["jobs"][0]["schedule"] = "*/ * * * *"
            store.save(db, state, "Agent")
        with patch.object(server, "execute", return_value=("hash", "ok")) as run:
            server.tick()
        run.assert_called_once()
        self.assertFalse(self.state()["jobs"][0]["active"])
        self.assertEqual(self.state()["posts"][0]["title"], "正常")

    def test_bounds(self):
        for n in [0, -1]:
            with self.assertRaises(ValueError):
                agent.ask(f"监测 测试 https://example.org {n}")
        for n in [1, 1440, 1441, 4320]:
            agent.ask(f"监测 测试 https://example.org {n}")
        self.assertEqual(len(self.state()["jobs"]), 4)
        for url in [
            "http://127.0.0.1",
            "http://[::1]",
            "file:///etc/passwd",
            "http://169.254.169.254",
        ]:
            with self.assertRaises(ValueError):
                jobs.fetch(url)

    def test_local_composer_position(self):
        for label, coords in [
            ("顶部居中", (50, 0)),
            ("底部居中", (50, 100)),
            ("居中", (50, 50)),
            ("右上角", (100, 0)),
        ]:
            with self.subTest(label=label):
                agent.ask("输入框移到" + label + "，宽 420")
                theme = self.state()["theme"]
                self.assertEqual((theme["x"], theme["y"]), coords)
                self.assertEqual(theme["width"], 420)
        with self.assertRaises(ValueError):
            agent.ask("输入框宽度 -420")

    def test_fake_ip_requires_exact_https_host(self):
        fake = [(None, None, None, None, ("198.18.0.100", 443))]
        with (
            patch("socket.getaddrinfo", return_value=fake),
            patch.dict(os.environ, dict(MOLT_FAKEIP_HOSTS="example.org")),
            patch("socket.create_connection", side_effect=TimeoutError),
        ):
            for url in (
                "http://example.org",
                "https://other.example.org",
                "https://example.org:80",
            ):
                with self.assertRaises(ValueError):
                    jobs.fetch(url)
            with self.assertRaises(TimeoutError):
                jobs.fetch("https://example.org")

    def test_model(self):
        actions = [
            dict(op="theme", set=dict(x=90, width=400)),
            dict(op="post", title="测试", body="文本"),
        ]
        with (
            patch.dict(os.environ, dict(MOLT_API="https://example.org/v1")),
            patch.object(
                agent,
                "complete",
                return_value=json.dumps(dict(reply="完成", actions=actions)),
            ),
        ):
            self.assertEqual(agent.ask("移动并写文章"), "完成")
        self.assertEqual(self.state()["theme"]["width"], 400)
        self.assertEqual(self.state()["posts"][0]["title"], "测试")
        actions.append(dict(op="theme", set={"css": "bad"}))
        with self.assertRaises(ValueError):
            agent.apply(self.state(), actions)
        self.assertEqual(len(self.state()["posts"]), 1)

    def test_model_http_round_trip_and_atomic_rejection(self):
        request = self.start_web()
        agent.ask("草稿 私有|这段正文不应发给模型")
        calls = []
        plan = dict(
            reply="完成",
            actions=[
                dict(op="theme", set=dict(y=0, columns=3, name="晨报")),
                dict(op="post", title="今天", body="晴", published=True),
                dict(
                    op="job",
                    name="天气",
                    source="https://example.org",
                    schedule="15 8 * * 1-5",
                ),
            ],
        )

        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                payload = json.loads(self.rfile.read(length))
                calls.append((self.path, payload))
                content = "```json\n" + json.dumps(plan) + "\n```"
                result = dict(choices=[dict(message=dict(content=content))])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

        def command():
            code, body = request(
                "/ask",
                "admin",
                json.dumps({"command": "调整首页并安排日报"}),
                **{"X-Molt": "1", "Content-Type": "application/json"},
            )
            self.assertEqual(code, 200)
            return json.loads(body)["reply"]

        model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=model.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        with patch.dict(
            os.environ,
            MOLT_API=f"http://127.0.0.1:{model.server_port}/v1",
            MOLT_MODEL="test",
            MOLT_KEY="",
            no_proxy="127.0.0.1",
        ):
            prompt = command()
            self.assertIn("公开文章", prompt)
            self.assertIn("3 个动作", prompt)
            self.assertEqual(self.state()["theme"], store.DEFAULT)
            self.assertEqual(json.loads(request("/feed")[1])["posts"], [])
            self.confirm(prompt)
            path, payload = calls[0]
            self.assertEqual(path, "/v1/chat/completions")
            context = json.loads(payload["messages"][1]["content"])["context"]
            self.assertNotIn("body", context["posts"][0])
            state = json.loads(request("/state", "admin")[1])
            self.assertEqual(state["theme"]["y"], 0)
            self.assertEqual(state["jobs"][0]["schedule"], "15 8 * * 1-5")
            feed = json.loads(request("/feed")[1])
            self.assertEqual(feed["theme"]["name"], "晨报")
            self.assertEqual([p["body"] for p in feed["posts"]], ["晴"])
            # Invalid later actions must not commit earlier changes or claim success.
            plan["actions"] = [
                dict(op="post", title="意外发布", published=True),
                dict(op="theme", set=dict(y=50), unknown=True),
            ]
            self.assertIn("未完成", command())
            plan["actions"] = None
            self.assertIn("未完成", command())
            self.assertEqual(json.loads(request("/state", "admin")[1]), state)

    def test_stale_confirmation_cannot_reapply_after_rescue(self):
        agent.ask("草稿 日报|原文")
        answer = agent.ask("删除 日报")
        store.recover("reset")
        with self.assertRaisesRegex(ValueError, "已过期"):
            self.confirm(answer)
        self.assertEqual(self.state()["posts"][0]["body"], "原文")

    def test_slow_model_cannot_overwrite_a_rescue(self):
        agent.ask("监测 报告 https://example.org 1")

        def slow_plan(command, state):
            store.recover("pause")
            return dict(reply="完成", actions=[dict(op="theme", set=dict(x=1))])

        with patch.object(agent, "plan", side_effect=slow_plan):
            with self.assertRaisesRegex(ValueError, "数据已更新"):
                agent.ask("调整布局")
        self.assertEqual(self.state()["theme"], store.DEFAULT)
        self.assertFalse(self.state()["jobs"][0]["active"])

    def test_script_confirmation(self):
        action = dict(
            op="job", kind="script", name="demo", source="demo", schedule="*/5 * * * *"
        )
        with self.assertRaises(ValueError):
            agent.apply(self.state(), [action])
        with (
            patch.dict(jobs.SCRIPTS, dict(demo=["/usr/bin/true"])),
            patch.object(
                agent, "plan", return_value=dict(reply="ok", actions=[action])
            ),
        ):
            answer = agent.ask("demo")
            self.assertFalse(self.state()["jobs"])
            agent.ask(re.search("确认 [0-9a-f]+", answer)[0])
            self.assertTrue(self.state()["jobs"][0]["active"])

    def test_offline_management(self):
        agent.ask("监测 文档 https://example.org 30")
        agent.ask("暂停 文档")
        self.assertFalse(self.state()["jobs"][0]["active"])
        agent.ask("改周期 文档|15 8 * * *")
        agent.ask("恢复 文档")
        self.assertEqual(self.state()["jobs"][0]["schedule"], "15 8 * * *")
        agent.ask("草稿 测试|旧文")
        agent.ask("改稿 测试|新文")
        agent.ask("公开 测试")
        self.assertEqual(self.state()["posts"][0]["body"], "新文")
        answer = agent.ask("删除 测试")
        self.assertTrue(self.state()["posts"])
        agent.ask(re.search("确认 [0-9a-f]+", answer)[0])
        self.assertFalse(self.state()["posts"])

    def test_delete_task_keeps_the_article_and_detaches_it(self):
        agent.ask("监测 日报 https://example.org 30")
        with patch.object(server, "execute", return_value=("abc", "正文")):
            server.tick()
        with self.assertRaisesRegex(ValueError, "同名"):
            agent.ask("删除 日报")
        answer = agent.ask("删除任务 日报")
        self.assertIn("保留", answer)
        self.assertTrue(self.state()["jobs"])
        self.confirm(answer)
        state = self.state()
        self.assertFalse(state["jobs"])
        self.assertNotIn("job", state["posts"][0])
        self.assertEqual(state["posts"][0]["body"], "正文")

    def test_same_names_can_be_targeted_by_id(self):
        agent.ask("草稿 日报|第一篇")
        agent.ask("草稿 日报|第二篇")
        with self.assertRaisesRegex(ValueError, "同名"):
            agent.ask("删除内容 日报")
        ref = "#" + self.state()["posts"][1]["id"]
        agent.ask("置顶 " + ref)
        self.assertTrue(self.state()["posts"][1]["pinned"])
        agent.ask("取消置顶 " + ref)
        self.assertFalse(self.state()["posts"][1]["pinned"])
        with self.assertRaises(ValueError):
            agent.ask("删除任务 " + ref)
        answer = agent.ask("删除内容 " + ref)
        self.assertIn(ref, answer)
        self.confirm(answer)
        self.assertEqual([p["body"] for p in self.state()["posts"]], ["第二篇"])

    def test_delete_post_while_refreshing_stops_auto_publish(self):
        create = dict(
            op="job",
            name="日报",
            source="https://example.org",
            schedule=1,
            autoPublish=True,
        )
        plan = dict(reply="ok", actions=[create])
        with patch.object(agent, "plan", return_value=plan):
            answer = agent.ask("自动发布日报")
        self.confirm(answer)
        with patch.object(server, "execute", return_value=("one", "第一版")):
            server.tick()
        self.assertTrue(self.state()["posts"][0]["published"])

        def delete_while_running(job):
            answer = agent.ask("删除内容 日报")
            self.assertIn("关闭自动公开", answer)
            self.confirm(answer)
            return "two", "迟到的结果"

        last = self.state()["jobs"][0]["last"]
        with patch.object(server, "time") as clock:
            clock.time.return_value = last + 60
            with patch.object(server, "execute", side_effect=delete_while_running):
                server.tick()
            self.assertFalse(self.state()["posts"])
            self.assertFalse(self.state()["jobs"][0]["autoPublish"])
            clock.time.return_value += 60
            with patch.object(server, "execute", return_value=("two", "第二版")):
                server.tick()
        self.assertFalse(self.state()["posts"][0]["published"])

    def test_scheduler(self):
        agent.ask("监测 测试 https://example.org 1")
        with patch.object(server, "execute", return_value=("hash", "ok")) as run:
            server.tick()
            server.tick()
            run.assert_called_once()
        self.assertEqual(self.state()["posts"][0]["body"], "ok")
        self.assertFalse(self.state()["posts"][0]["published"])
        with store.connection() as db:
            for i in range(60):
                store.save(db, store.read(db)[1], "调度")
            self.assertEqual(
                db.execute("select count(*) from history").fetchone()[0], 2
            )
        store.recover("1")
        self.assertFalse(self.state()["jobs"][0]["active"])

    def test_rescheduling_preserves_edits_and_last_run(self):
        agent.ask("监测 版本 https://example.org 5")
        with patch.object(server, "execute", return_value=("same", "原文")) as run:
            server.tick()
            last = self.state()["jobs"][0]["last"]
            agent.ask("改稿 版本|勘误")
            agent.ask("公开 版本")
            agent.ask("改周期 版本|60")
            agent.ask("暂停 版本")
            agent.ask("恢复 版本")
            server.tick()
            run.assert_called_once()
            with patch.object(server, "time") as clock:
                clock.time.return_value = last + 3600
                server.tick()
            self.assertEqual(run.call_count, 2)
        post = self.state()["posts"][0]
        self.assertEqual(post["body"], "勘误")
        self.assertTrue(post["published"])

    def test_change_of_source_refreshes_even_if_body_matches(self):
        agent.ask("监测 版本 https://example.org 5")
        with patch.object(server, "execute", return_value=("same", "原文")) as run:
            server.tick()
            agent.ask("改稿 版本|勘误")
            job = self.state()["jobs"][0]
            edit = dict(op="job", id=job["id"], source="https://example.com/news")
            plan = dict(reply="ok", actions=[edit])
            with patch.object(agent, "plan", return_value=plan):
                agent.ask("换来源")
            server.tick()
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.state()["posts"][0]["body"], "原文")

    def test_script_reschedule_does_not_run_twice_in_the_same_minute(self):
        with (
            patch.dict(jobs.SCRIPTS, dict(demo=["/usr/bin/true"])),
            patch.object(server, "execute", return_value=("", "")) as run,
            patch.object(server, "time") as clock,
        ):
            clock.time.return_value = 1800000000
            answer = agent.ask("脚本 汇总|demo|* * * * *")
            agent.ask(re.search("确认 [0-9a-f]+", answer)[0])
            server.tick()
            answer = agent.ask("改周期 汇总|*/1 * * * *")
            agent.ask(re.search("确认 [0-9a-f]+", answer)[0])
            server.tick()
            run.assert_called_once()
        # Even if the alias is no longer available, an owner can stop a job.
        agent.ask("暂停 汇总")
        self.assertFalse(self.state()["jobs"][0]["active"])
        with self.assertRaises(ValueError):
            agent.ask("恢复 汇总")

    def test_web(self):
        request = self.start_web()
        agent.ask("草稿 隐私|秘密")
        agent.ask("发布 公开|hello")
        agent.ask("输入框右上角")
        self.assertEqual(request("/state")[0], 401)
        self.assertEqual(request("/shell", "admin")[0], 401)
        self.assertEqual(request("/ask", "admin", "{}")[0], 403)
        self.assertNotIn("秘密", request("/feed")[1])
        self.assertIn("hello", request("/feed")[1])
        for url in ("/shell", "/rescue/", "/recovery?test"):
            code, page = request(url, "shell")
            self.assertEqual(code, 200)
            self.assertNotIn("<script", page)
            self.assertEqual(request(url, "shell", "action=reset")[0], 403)
            self.assertEqual(
                request(
                    url, "shell", urlencode(dict(action="reset", nonce=server.NONCE))
                )[0],
                303,
            )
        self.assertEqual(self.state()["theme"], store.DEFAULT)
        self.assertEqual(len(self.state()["posts"]), 2)

    def test_public_links_with_query_keep_private_data_private(self):
        request = self.start_web()
        agent.ask("监测 示例 https://example.org 1")
        with patch.object(server, "execute", return_value=("abc", "正文")):
            server.tick()
        agent.ask("公开 示例")
        agent.ask("草稿 私有|秘密")
        public = ("/board?utm_source=demo", "/board/", "/app.js?v=2", "/style.css?v=1")
        for url in public:
            self.assertEqual(request(url)[0], 200)
        for url in ("/?from=bookmark", "/state?rev=1", "/board/private"):
            self.assertEqual(request(url)[0], 401)
        self.assertEqual(request("/?from=bookmark", "admin")[0], 200)
        status, body = request("/feed?format=json")
        self.assertEqual(status, 200)
        feed = json.loads(body)
        self.assertEqual([p["title"] for p in feed["posts"]], ["示例"])
        self.assertNotIn("job", feed["posts"][0])
        self.assertNotIn("hint", feed["theme"])
        self.assertFalse(feed["jobs"])
        self.assertNotIn("example.org", body)

    def test_rescue_handles_stale_and_invalid_snapshots_in_html(self):
        request = self.start_web()
        agent.ask("监测 版本 https://example.org 1")
        with store.connection() as db:
            store.save(db, store.read(db)[1], "调度")
            stale, state = store.read(db)
        _, page = request("/shell", "shell")
        nonce = re.search('name=nonce value="([^"]+)"', page)[1]
        self.assertIn(f"回滚 #{stale}", page)
        with store.connection() as db:
            store.save(db, state, "调度")
            current = store.read(db)[0]
        for action, expected in [
            (str(stale), 409),
            ("0", 400),
            ("-1", 400),
            ("9" * 60, 400),
            ("", 400),
            ("pause&action=reset", 400),
        ]:
            with self.subTest(action=action):
                data = f"nonce={nonce}&action={action}"
                code, page = request("/rescue", "shell", data)
                self.assertEqual(code, expected)
                self.assertIn(f"回滚 #{current}", page)
                self.assertNotIn("<script", page)
        with store.connection() as db:
            self.assertEqual(store.read(db), (current, state))

    def test_rescue_without_frontend_or_model(self):
        request = self.start_web()
        agent.ask("监测 版本 https://example.org 1")
        agent.ask("深色 三列")
        agent.ask("发布 稿件|正文")
        with (
            patch.object(server, "ROOT", store.DB.parent),
            patch.dict(os.environ, MOLT_API="unavailable"),
            patch.object(agent, "complete", side_effect=AssertionError) as api,
        ):
            def submit(url, action):
                code, page = request(url, "shell")
                self.assertEqual(code, 200)
                nonce = re.search('name=nonce value="([^"]+)"', page)[1]
                data = urlencode(dict(action=action, nonce=nonce))
                self.assertEqual(request(url, "admin", data)[0], 401)
                self.assertEqual(request(url, "shell", data)[0], 303)

            submit("/rescue/", "reset")
            self.assertEqual(self.state()["theme"], store.DEFAULT)
            self.assertTrue(self.state()["jobs"][0]["active"])
            submit("/shell", "pause")
            self.assertFalse(self.state()["jobs"][0]["active"])
            self.assertEqual(self.state()["posts"][0]["body"], "正文")
            submit("/recovery?from=test", "2")
            self.assertFalse(self.state()["jobs"][0]["active"])
            self.assertFalse(self.state()["posts"])
            self.assertEqual(self.state()["theme"]["columns"], 3)
            api.assert_not_called()

    def test_bad_script_config_still_allows_recovery(self):
        for config in ('{"secret":', '[]', '{"demo":[]}', '{"demo":["relative"]}'):
            with self.subTest(config=config):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        "import jobs, server\nassert jobs.SCRIPTS == {}\n"
                        "print(server.rescue())",
                    ],
                    env=dict(os.environ, MOLT_DB=str(store.DB), MOLT_SCRIPTS=config),
                    cwd=Path(__file__).resolve().parent,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("MOLT_SCRIPTS", result.stdout)
                self.assertNotIn("secret", result.stdout + result.stderr)

    def test_english_commands_and_confirmation(self):
        for command in (
            "bar top-right width 420", "dark grid 3",
            "post Note|Light 原文", "watch Source https://example.org 30",
            "schedule Source|15 8 * * *", "pause Source",
        ):
            self.assertEqual(agent.ask(command, "en"), "Done.")
        state = self.state()
        self.assertEqual(state["posts"][0]["body"], "Light 原文")
        self.assertEqual(state["theme"]["columns"], 3)
        self.assertEqual(state["theme"]["x"], 100)
        self.assertFalse(state["jobs"][0]["active"])
        answer = agent.ask("delete-post Note", "en")
        agent.ask(re.search("confirm [a-f0-9]{6}", answer)[0], "en")
        self.assertFalse(self.state()["posts"])
        agent.ask("undo", "en")
        self.assertEqual(self.state()["posts"], state["posts"])
        self.assertIn("已恢复", agent.ask("恢复默认界面"))

    def test_language_per_request(self):
        request = self.start_web()
        headers = {"Accept-Language": "en-US,en;q=0.9"}
        for page in ("/shell", "/rescue", "/recovery"):
            self.assertIn("Reset layout", request(page, "shell", **headers)[1])
            self.assertIn("恢复默认界面", request(page+"?lang=zh", "shell", **headers)[1])
        body = json.dumps(dict(command="draft Test|正文", lang="en"))
        result = request("/ask", "admin", body, **{"X-Molt": "1"})
        self.assertEqual(json.loads(result[1])["reply"], "Done.")

    def test_adaptive_wake(self):
        job = dict(active=True, schedule=1, last=101)
        self.assertEqual(server.next_delay([job], 150.5), 10.5)
        self.assertEqual(server.next_delay([job], 161), 0)
        job["active"] = False
        self.assertEqual(server.next_delay([job], 161), 19)
        self.assertEqual(server.next_delay([], 179.75), 0.25)

    def test_multiday_interval_and_first_run(self):
        agent.ask("watch Docs https://example.org 4320")
        with (
            patch.object(server, "time") as clock,
            patch.object(server, "execute", return_value=("hash", "ok")) as run,
        ):
            clock.time.side_effect = [100, 100 + 259199, 100 + 259200]
            server.tick()
            server.tick()
            self.assertEqual(run.call_count, 1)
            server.tick()
            self.assertEqual(run.call_count, 2)

    def search_fixture(self):
        changes = [
            patch.dict(os.environ, MOLT_EXA_KEY="test-secret",
                       MOLT_EXA_MONTHLY_LIMIT="2500",
                       MOLT_SEARCH="https://search.example.org/search"),
            patch.object(jobs.http.client, "HTTPSConnection"),
            patch.object(jobs, "fetch", return_value=json.dumps(
                {"results": [{"title": "Backup", "url": "https://example.org"}]})),
        ]
        for change in changes:
            change.start()
            self.addCleanup(change.stop)
        conn = jobs.http.client.HTTPSConnection.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "20"
        response.read.return_value = b'{"results":[{"title":"Exa","url":"https://example.org"}]}'
        return conn, response

    def test_exa_budget_persists_across_rollback(self):
        conn, _ = self.search_fixture()
        os.environ["MOLT_EXA_MONTHLY_LIMIT"] = "1"
        agent.ask("search News|open source|60")
        self.assertIn("Exa", jobs.execute(self.state()["jobs"][0])[1])
        method, path, body, headers = conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/search"))
        self.assertEqual(json.loads(body), dict(type="lite", query="open source", numResults=6))
        self.assertEqual(headers["x-api-key"], "test-secret")
        store.recover("1")
        self.assertIn("Backup", jobs.search("open source"))
        conn.request.assert_called_once()
        jobs.fetch.assert_called_once_with("https://search.example.org/search?q=open+source&format=json")

    def test_exa_402_and_month_rollover(self):
        conn, response = self.search_fixture()
        response.status = 402
        with patch.object(jobs.time, "strftime", return_value="2026-12") as month:
            self.assertIn("Backup", jobs.search("news"))
            response.status = 200
            self.assertIn("Backup", jobs.search("news"))
            month.return_value = "2027-01"
            self.assertIn("Exa", jobs.search("news"))
        self.assertEqual(conn.request.call_count, 2)

    def test_exa_rate_limit_recovers(self):
        conn, response = self.search_fixture()
        response.status = 429
        with patch.object(jobs.time, "time", return_value=100) as clock:
            self.assertIn("Backup", jobs.search("news"))
            response.status = 200
            clock.return_value = 119
            self.assertIn("Backup", jobs.search("news"))
            clock.return_value = 120
            self.assertIn("Exa", jobs.search("news"))
        self.assertEqual(conn.request.call_count, 2)

    def test_search_provider_failover(self):
        conn, response = self.search_fixture()
        response.read.return_value = b'{"results":[]}'
        self.assertIn("Backup", jobs.search("news"))
        os.environ["MOLT_EXA_KEY"] = ""
        self.assertIn("Backup", jobs.search("news"))
        conn.request.assert_called_once()
        os.environ.update(MOLT_EXA_KEY="test-secret", MOLT_SEARCH="")
        agent.ask("search Docs|docs|30")
        response.status = 402
        with self.assertRaisesRegex(ValueError, "402"):
            jobs.search("news")
        with self.assertRaisesRegex(ValueError, "budget"):
            jobs.search("news")

    def test_model_switch_and_failure(self):
        profiles = {
            name: dict(url="https://example.org/v1", key="hidden-key",
                       models=["shared", name + "-chat"])
            for name in ("claude", "gemini")
        }
        providers.save(dict(profiles=profiles, active=["claude", "shared"]))
        request = self.start_web()
        self.assertEqual(request("/models")[0], 401)
        self.assertEqual(request("/models", "shell")[0], 401)
        self.assertEqual(request("/models", "admin", "{}")[0], 403)
        self.assertNotIn("hidden-key", request("/models", "admin")[1])
        self.assertNotIn("model", json.loads(request("/feed")[1]))
        self.assertIn("gemini-chat", agent.ask("模型列表"))
        self.assertIsNone(providers.command("换成深色", False))
        with patch.object(providers, "chat", return_value="OK") as chat:
            with self.assertRaises(ValueError):
                agent.ask("换成 shared 模型")
            chat.assert_not_called()
            self.assertIn("gemini:gemini-chat", agent.ask("换成 gemini-chat 模型"))
            self.assertEqual(providers.catalog()["active"], "gemini:gemini-chat")
            chat.side_effect = TimeoutError
            with self.assertRaises(ValueError):
                agent.ask("switch to claude:shared")
            self.assertEqual(providers.catalog()["active"], "gemini:gemini-chat")
            code, _ = request("/models", "admin", '{"model":"local"}', **{"X-Molt":"1"})
            self.assertEqual(code, 200)
            self.assertEqual(providers.catalog()["active"], "local")
        self.assertEqual(providers.config_path().stat().st_mode & 0o777, 0o600)

    def test_provider_wizard(self):
        with (
            patch.object(providers.sys.stdin, "isatty", return_value=True),
            patch("builtins.input", side_effect=["1", "chat", "1", "y"]),
            patch.object(providers.getpass, "getpass", return_value="fake"),
            patch.object(providers, "request", side_effect=[
                {"data": [{"id": "a-image"}, {"id": "b-chat"}]},
                {"choices": [{"message": {"content": "OK"}}]},
            ]) as api,
        ):
            providers.setup()
        self.assertEqual(providers.catalog()["active"], "openai:b-chat")
        self.assertEqual(api.call_args_list[0].args[1], "/models")
        self.assertEqual(api.call_args_list[1].args[2]["model"], "b-chat")

    def test_broken_profiles_keep_local_admin_and_recovery_available(self):
        request = self.start_web()
        path = providers.config_path()
        raw = b'{"profiles":{"demo":{"key":"damaged-secret"'
        path.write_bytes(raw)
        headers = {"X-Molt": "1"}
        with patch.object(providers, "request") as api:
            status, body = request("/state", "admin")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["model"], "local")
            self.assertIn("modelError", json.loads(body))
            self.assertNotIn("damaged-secret", body)
            self.assertNotIn("modelError", json.loads(request("/feed")[1]))
            for data in (None, '{"model":"local"}'):
                status, body = request("/models", "admin", data, **headers)
                self.assertEqual(status, 503)
                self.assertNotIn("damaged-secret", body)
                self.assertIn("providers.json", json.loads(body)["error"])
            self.assertIn("providers.json", agent.ask("模型列表"))
            agent.ask("draft Test|Stored offline")
            self.assertEqual(self.state()["posts"][0]["body"], "Stored offline")
            for page in ("/shell", "/rescue"):
                self.assertEqual(request(page, "shell")[0], 200)
            self.assertEqual(path.read_bytes(), raw)
            api.assert_not_called()
        path.rename(path.with_suffix(".bak"))
        self.assertNotIn("modelError", json.loads(request("/state", "admin")[1]))
        self.assertEqual(request("/models", "admin")[0], 200)

    def test_panel_model_switch_routes_next_command_and_survives_restart(self):
        calls = []

        class Model(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                model = payload["model"]
                text = payload["messages"][-1]["content"]
                calls.append((self.path, model, text == "Test"))
                if model == "offline":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error":"Never echo mock-secret"}')
                    return
                content = "OK" if text == "Test" else json.dumps(dict(reply=model, actions=[]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(choices=[dict(message=dict(content=content))])).encode())

        http = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        profiles = {
            name: dict(url=f"http://127.0.0.1:{http.server_port}/{name}/v1",
                       key="mock-secret", models=["shared", "offline", name + "-chat"])
            for name in ("first", "second")
        }
        providers.save(dict(profiles=profiles, active=["first", "shared"]))
        request = self.start_web()
        headers = {"X-Molt": "1"}

        def submit(command):
            data = json.dumps(dict(command=command, lang="zh-CN"))
            status, body = request("/ask", "admin", data, **headers)
            self.assertEqual(status, 200)
            self.assertNotIn("mock-secret", body)
            return json.loads(body)

        with patch.dict(os.environ, no_proxy="127.0.0.1", MOLT_DB=str(store.DB)):
            for raw in ("{", "[]", '{"model":false}'):
                self.assertEqual(request("/models", "admin", raw, **headers)[0], 400)
            reply = submit("换成 shared 模型")
            self.assertTrue(reply["error"])
            self.assertIn("换成 second:shared 模型", reply["reply"])
            self.assertEqual(calls, [])
            self.assertFalse(submit("换成 second-chat 模型")["error"])
            self.assertEqual(submit("现在用哪个模型")["reply"], "second-chat")
            path = "/second/v1/chat/completions"
            self.assertEqual(calls, [(path, "second-chat", True), (path, "second-chat", False)])
            saved = providers.config_path().read_bytes()
            self.assertIn("已保留原模型", submit("换成 first:offline 模型")["reply"])
            self.assertEqual(providers.config_path().read_bytes(), saved)
            current = subprocess.check_output(
                [sys.executable, "-B", "-c",
                 'import providers; print(providers.catalog()["active"]); providers.complete("sys", "next")'],
                cwd=Path(__file__).parent, text=True,
            )
            self.assertEqual(current.strip(), "second:second-chat")
            self.assertEqual(calls[-1], (path, "second-chat", False))
