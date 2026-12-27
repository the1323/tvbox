import json

import pytest

from updater import publish
from updater.discover import clean_name, extract, identity, normalize
from updater.media import PlayError, container, count_ads, decrypt, parse_playlist
from updater.net import is_public_url
from updater.site import ADULT_RE, is_direct, is_mainstream, lines, playable_first


@pytest.mark.parametrize("url,ok", [
    ("https://a.com/x", True), ("http://8.8.8.8/x", True),
    ("http://192.168.1.1/x", False), ("http://127.0.0.1/x", False), ("http://169.254.169.254/x", False),
    ("http://localhost/x", False), ("file:///etc/passwd", False), ("http://a.com:bad/", False),
])
def test_only_public_urls(url, ok):
    assert is_public_url(url) is ok


def test_normalize():
    base = "https://a.com/api.php/provide/vod"
    assert normalize(base + "/from/xm3u8/at/json?ac=list") == base
    assert normalize("https://a.com//api.php/provide/vod/") == base
    assert normalize("https://a.com/inc/apijson.php?ac=list") == "https://a.com/inc/apijson.php"
    assert normalize("https://proxy.com/https://a.com/api.php/provide/vod") is None
    assert normalize("https://a.com/index.html") is None
    assert identity("http://A.com/x") == identity("https://a.com/x")


def test_extract_json_and_text():
    data = json.dumps({"api_site": {"x": {"name": "🎬红牛资源", "api": "https://hn.com/api.php/provide/vod"}},
                       "sites": [{"name": "内网", "api": "http://192.168.1.2/api.php/provide/vod"},
                                 {"name": "爬虫", "api": "csp_Foo"}]})
    assert extract(data) == {"https://hn.com/api.php/provide/vod": "红牛资源"}
    assert extract("红牛,https://hn.com/api.php/provide/vod/\n") == {"https://hn.com/api.php/provide/vod": ""}
    assert clean_name("【🎬】 iKun 资源 ") == "iKun资源"
    assert clean_name("[114ms|我的] 索尼资源") == "索尼资源"


def test_adult_filter():
    for n in ("伦理片", "倫理片", "港台三级", "福利", "里番动漫", "擦边短剧", "写真热舞"):
        assert ADULT_RE.search(n), n
    for n in ("国产剧", "动作片", "爱情片", "大陆综艺", "女频恋爱", "现代都市", "纪录片", "4K电影"):
        assert not ADULT_RE.search(n), n
    assert is_mainstream("国产剧 科幻片 恐怖片 战争片 喜剧片 大陆综艺 韩国剧 国产动漫".split())
    assert not is_mainstream("国产自拍 中文字幕 激情动漫 韩国主播 剧情".split())


def test_lines_and_direct():
    web = {"vod_play_from": "yun$$$m3u8", "vod_play_url": "1$https://a.com/share/abcdefghijk$$$1$https://a.com/longpath/index.m3u8"}
    good = {"vod_play_from": "m3u8", "vod_play_url": "第1集$https://a.com/longpath/1.m3u8#第2集$https://a.com/longpath/2.m3u8#"}
    assert lines(good) == [("m3u8", ["https://a.com/longpath/1.m3u8", "https://a.com/longpath/2.m3u8"])]
    assert not playable_first([web]) and playable_first([good]) and not playable_first([])
    assert not is_direct("https://jx.com/?url=https://a.com/longpath/1.m3u8")


def test_playlist_and_ads():
    kind, v = parse_playlist("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=8\nlow.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=9\n/hi.m3u8", "https://a.com/v/i.m3u8")
    assert kind == "master" and max(v)[1] == "https://a.com/hi.m3u8"
    text = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:5\n#EXT-X-KEY:METHOD=AES-128,URI=\"k.key\"\n#EXTINF:90,\na.ts\n" \
           "#EXT-X-DISCONTINUITY\n#EXT-X-KEY:METHOD=NONE\n#EXTINF:18,\n/ad/1.ts\n#EXT-X-DISCONTINUITY\n#EXTINF:90,\nb.ts"
    kind, s = parse_playlist(text, "https://a.com/v/i.m3u8")
    assert kind == "media" and s[0]["seq"] == 5 and s[0]["key"]["uri"] == "https://a.com/v/k.key" and s[1]["key"] is None
    assert count_ads(s) == 1
    assert count_ads([s[0], s[2]]) == 0
    for bad in ("<html>", "#EXTM3U\n"):
        with pytest.raises(PlayError):
            parse_playlist(bad, "https://a.com/")


def test_decrypt_and_container():
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    k, plain = b"k" * 16, b"hello world"
    e = Cipher(algorithms.AES(k), modes.CBC((7).to_bytes(16, "big"))).encryptor()
    data = e.update(plain + bytes([5]) * 5) + e.finalize()
    assert decrypt(data, {"method": "AES-128", "iv": None}, 7, k) == plain
    with pytest.raises(PlayError):
        decrypt(data, {"method": "SAMPLE-AES", "iv": None}, 7, k)
    with pytest.raises(PlayError):
        container(b"\xff\xd8\xff\xe0" + b"\0" * 3000)  # 真的是图片
    ts = (b"\x47" + b"\0" * 187) * 8
    assert container(ts) == container(b"\x89PNG" + b"\0" * 177 + ts) == "mpegts"
    with pytest.raises(PlayError):
        container(b"\0" * 200 + ts)  # 图片头太长，播放器认不出


def site(key, **kw):
    return {"key": key, "name": key, "api": "https://a.com/" + key, "categories": ["国产剧"], "searchable": True,
            "played": 12, "tested": 12, "speed": 5, "latency": 1, "ads": 0, "lines": {}, **kw}


def test_rank_and_build():
    s = [site("browse", searchable=False, speed=99), site("ads", ads=3, speed=50), site("weak", played=10), site("best")]
    state = {"sites": {"weak": {"history": [[10, 12]] * 3}}}
    ranked = publish.rank(s, state)
    assert [x["key"] for x in ranked] == ["best", "ads", "weak", "browse"]
    cfg = publish.build(ranked)
    assert cfg["sites"][0]["type"] == 1 and cfg["sites"][-1]["searchable"] == 0
    assert "lives" not in cfg  # 空的 lives 会让部分客户端崩溃


def test_outage_counts_as_a_full_run():
    assert publish.rate([[20, 20], [0, 3]]) == 0.5
    assert publish.rate([]) == 0


def test_safety_valve():
    assert publish.is_safe(10, 11, 5) and publish.is_safe(5, 0, 5)
    assert not publish.is_safe(4, 0, 5) and not publish.is_safe(5, 11, 5)
