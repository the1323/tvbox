"""起一个本地假资源站，用 ffmpeg 生成真视频，走完整流程。"""
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from updater import __main__ as app
from updater import media, net, site

CLASSES = ["电影", "国产剧", "科幻片", "恐怖片", "战争片", "喜剧片", "大陆综艺", "韩国剧", "国产动漫", "伦理片"]
MODE = {}


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    d = tmp_path_factory.mktemp("hls")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=160x90:r=15:d=40", "-f", "lavfi",
                    "-i", "sine=d=40", "-c:v", "libx264", "-preset", "ultrafast", "-g", "15", "-c:a", "aac",
                    "-hls_time", "10", "-hls_list_size", "0", str(d / "index.m3u8")], check=True, timeout=60)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body):
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            host = f"http://{self.headers['Host']}"
            name = u.path.split("/")[1]
            mode = MODE.get(name, "ok")
            if isinstance(mode, int):  # 前几次请求失败，之后恢复
                MODE[name] = mode - 1 if mode > 1 else "ok"
                return self.send(404, b"")
            if "missing" in u.path:
                return self.send(404, b"")
            if "hls" in u.path:
                if mode == "geo":
                    return self.send(403, b"<p>The region has been denied.</p>")
                return self.send(200, (d / u.path.rsplit("/", 1)[1]).read_bytes())
            if "wd" in q and mode == "nosearch":
                return self.send(200, "暂不支持搜索".encode())
            if mode == "dead":
                return self.send(200, b"<html>")
            if q.get("t") == "1":
                items = []  # 空分类
            else:
                base = int(q.get("t", 0)) * 1000 + int(q.get("pg", 0)) * 10
                ids = [q["ids"]] if "ids" in q else [base + i for i in range(5)]
                url = f"1${host}/{name}/hls/somelongpath/index.m3u8"
                flags = name + "m3u8"
                if name == "multi":  # 默认线路坏了，第二条能播
                    flag = u.path.partition("/from/")[2]
                    bad = f"1${host}/{name}/missing/somelongpath/index.m3u8"
                    flags, url = ("goodline", url) if flag == "goodline" else ("badline$$$goodline", bad + "$$$" + url)
                items = [{"vod_id": i, "vod_name": q.get("wd", "片") + str(i), "vod_play_from": flags,
                          "vod_play_url": url} for i in ids]
            if name == "mixed" and "/from/" not in u.path:
                bad = f"1${host}/{name}/missing/somelongpath/index.m3u8"
                for v in items:
                    odd = int(v["vod_id"]) % 2
                    v["vod_play_from"] = "badline" if odd else "badline$$$goodline"
                    v["vod_play_url"] = bad if odd else bad + "$$$" + v["vod_play_url"]
            elif name == "mixed":
                for v in items:
                    v["vod_play_from"] = "goodline"
            classes = [{"type_id": i + 1, "type_name": n} for i, n in enumerate(CLASSES)]
            self.send(200, json.dumps({"class": classes, "list": items}).encode())

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}"
    s.shutdown()


@pytest.fixture
def root(server, tmp_path, monkeypatch):
    monkeypatch.setattr(media, "is_public_url", lambda u: True)
    monkeypatch.setattr(net, "PER_HOST", 16)
    monkeypatch.setattr(net.time, "sleep", lambda s: None)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    MODE.clear()
    net._gates.clear()

    def setup(names, **cfg):
        apis = {f"{server}/{n}/api.php/provide/vod": n for n in names}
        (tmp_path / "config.json").write_text(json.dumps({
            "upstreams": [], "extra_apis": apis, "blocked": [], "names": {}, "search_keywords": ["庆余年", "仙逆"],
            "samples": 6, "retry_wait": 0, "min_play_rate": 0.9, "min_run_rate": 0.75, "min_sites": 1, "max_sites": 20,
            "alert_after_days": 3, "trust_home_days": 30, **cfg}), encoding="utf-8")
        return tmp_path
    return setup


def test_full_run(root):
    MODE.update(geo="geo", dead="dead", browse="nosearch")
    r = root(["good", "browse", "geo", "dead"])
    assert app.run(r, log=lambda *_: None) == 0
    sites = json.loads((r / "tv.json").read_text(encoding="utf-8"))["sites"]
    assert [(s["key"], s["searchable"]) for s in sites] == [("goodm3u8", 1), ("browsem3u8", 0)]
    assert sites[0]["categories"] == CLASSES[1:-1]  # 去掉空分类和成人分类
    text = (r / "REPORT.md").read_text(encoding="utf-8")
    assert "屏蔽了本地区" in text and "另有 1 个" in text


def test_home_result_vetoes_source(root):
    r = root(["good", "blocked"])
    MODE.update(blocked="geo")
    app.run(r, log=lambda *_: None, home=True)  # 家里：blocked 播不了
    MODE.clear()
    app.run(r, log=lambda *_: None)  # GitHub：两个都能播
    sites = json.loads((r / "tv.json").read_text(encoding="utf-8"))["sites"]
    assert [s["key"] for s in sites] == ["goodm3u8"]
    assert "在家里的网络" in (r / "REPORT.md").read_text(encoding="utf-8")


def keys_after_run(r, **kw):
    app.run(r, log=lambda *_: None, **kw)
    return {s["key"] for s in json.loads((r / "tv.json").read_text(encoding="utf-8"))["sites"]}


def test_home_result_keeps_source_github_cannot_reach(root):
    r = root(["good", "homeonly"])
    both = keys_after_run(r, home=True)
    MODE.update(homeonly="geo")  # GitHub 从来播不了：一直以家里为准
    for _ in range(3):
        assert keys_after_run(r) == both


def test_one_failure_is_tolerated_two_are_not(root):
    r = root(["good", "shaky"])
    both = keys_after_run(r, home=True)
    assert keys_after_run(r) == both
    MODE.update(shaky="geo")
    assert keys_after_run(r) == both  # 第一次失败：保留
    assert keys_after_run(r) == {"goodm3u8"}  # 连续两次：移除
    MODE.clear()
    assert keys_after_run(r) == both  # 恢复后立刻回来


def test_dead_api_is_removed(root):
    r = root(["good", "gone"])
    both = keys_after_run(r, home=True)
    MODE.update(gone="dead")
    assert keys_after_run(r) == both
    assert keys_after_run(r) == {"goodm3u8"}


def test_published_source_gets_a_second_chance(root):
    r = root(["good", "flaky"])
    app.run(r, log=lambda *_: None)
    MODE.update(flaky=1)  # 初筛时接口恰好出错一次
    app.run(r, log=lambda *_: None)
    sites = json.loads((r / "tv.json").read_text(encoding="utf-8"))["sites"]
    assert {s["key"] for s in sites} == {"goodm3u8", "flakym3u8"}


def test_switches_to_working_line(root):
    r = root(["multi"])
    app.run(r, log=lambda *_: None)
    s = json.loads((r / "tv.json").read_text(encoding="utf-8"))["sites"]
    assert len(s) == 1 and s[0]["api"].endswith("/from/goodline")


def test_line_is_rescued_when_most_films_fail(root):
    r = root(["mixed"], samples=20)  # 一半影片只有坏线路；样本要够多，结果才不靠运气
    app.run(r, log=lambda *_: None)
    s = json.loads((r / "tv.json").read_text(encoding="utf-8"))["sites"]
    assert len(s) == 1 and s[0]["api"].endswith("/from/goodline")


def test_keeps_old_file_when_everything_fails(root):
    r = root(["good", "good2"])
    assert app.run(r, log=lambda *_: None) == 0
    before = (r / "tv.json").read_bytes()
    MODE.update(good="geo", good2="geo")
    assert app.run(r, log=lambda *_: None) == 0  # 偶发故障不报错
    assert (r / "tv.json").read_bytes() == before
    st = json.loads((r / "state.json").read_text(encoding="utf-8"))
    st["last_publish"] = "2020-01-01T00:00:00+00:00"
    (r / "state.json").write_text(json.dumps(st), encoding="utf-8")
    assert app.run(r, log=lambda *_: None) == 1  # 长期失败才报错


def test_nearly_empty_category_is_hidden(root, monkeypatch):
    real = site.check_category
    monkeypatch.setattr(site, "check_category", lambda api, c: (c[1], real(api, c)[1][:1 if c[1] == CLASSES[1] else None]))
    r = root(["good"])
    app.run(r, log=lambda *_: None)
    shown = json.loads((r / "tv.json").read_text(encoding="utf-8"))["sites"][0]["categories"]
    assert CLASSES[1] not in shown and CLASSES[2] in shown
