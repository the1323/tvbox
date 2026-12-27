"""检测单个采集接口，请求方式与 TVBox 客户端逐一对应。"""
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from .media import PlayError, play
from .net import FetchError, fetch_json

ADULT_RE = re.compile(
    r"伦理|倫理|理论片|三级|福利|情色|色情|成人|无码|有码|乱伦|里番|禁漫|擦边|写真|两性|热舞|主播|偷拍|自拍|诱惑|"
    r"激情|麻豆|探花|人妻|巨乳|番号|女优|女同|男同|重口|调教|丝袜|性感|性爱|妹子|美女|套图|sm|av|18\+|r18", re.I)
# 正规影视站必备的分类；成人站凑不齐这些
MAINSTREAM = (r"国产剧|内地剧|大陆剧|电视剧", r"科幻", r"恐怖", r"战争", r"喜剧", r"大陆综艺|综艺", r"韩剧|韩国剧", r"动漫")
# 与 FongMi 影视的 Sniffer 规则一致：符合才会直接播放
VIDEO_RE = re.compile(r"https?://[^\s]{12,}\.(?:m3u8|mp4|mkv|flv)")
GENERIC_FLAGS = {"m3u8", "dplayer", "ckplayer", "videojs", "iframe", "ckm3u8", "player"}


class SiteError(Exception):
    pass


def is_direct(url):
    path = url.split("?")[0]
    return bool(VIDEO_RE.search(url)) and ".html" not in path and "url=http" not in url and "v=http" not in url


def lines(vod):
    """拆出 [(线路名, [视频地址])]。"""
    flags = str(vod.get("vod_play_from") or "").split("$$$")
    groups = str(vod.get("vod_play_url") or "").split("$$$")
    out = []
    for i, g in enumerate(groups):
        urls = [e.split("$")[-1].strip() for e in g.split("#") if e.strip()]
        if urls:
            out.append((flags[i].strip() if i < len(flags) else "", urls))
    return out


def vods(data):
    v = data.get("list")
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def is_mainstream(names):
    text = " ".join(names)
    return sum(bool(re.search(p, text)) for p in MAINSTREAM) >= 6


def playable_first(items):
    """TVBox 默认用第一条线路，所以第一条必须是直链。"""
    with_lines = [l for l in map(lines, items) if l]
    good = sum(is_direct(l[0][1][0]) for l in with_lines)
    return bool(with_lines) and good >= 0.9 * len(with_lines)


def inspect(api, tries=2):
    """第一阶段：接口是否存活、是否正规影视站、线路能否直接播放。"""
    start = time.monotonic()
    try:
        home, _ = fetch_json(api, tries=tries)
        classes = [(str(c.get("type_id")), str(c.get("type_name") or "").strip())
                   for c in home.get("class") or [] if isinstance(c, dict)]
        if not is_mainstream([n for _, n in classes]):
            raise SiteError("不是正规影视站（成人站或内容不全）")
        first = fetch_json(api, {"ac": "detail", "pg": 1})[0]
        latest = vods(first)
        if not latest:
            raise SiteError("没有内容")
        flags = {f for v in latest for f, u in lines(v) if is_direct(u[0])}
        chosen = api
        if not playable_first(latest):
            chosen = None
            for f in sorted(flags):
                for variant in (f"{api}/from/{f}", f"{api}/?from={f}"):
                    try:
                        items = vods(fetch_json(variant, {"ac": "detail", "pg": 1})[0])
                        if playable_first(items):
                            chosen, latest = variant, items
                            break
                    except FetchError:
                        continue
                if chosen:
                    break
            if not chosen:
                raise SiteError("默认线路是网页，不能直接播放")
            flags = {f}
        flag = next(iter(flags)).lower() if len(flags) == 1 else ""
        key = flag if re.fullmatch(r"\w{3,20}", flag) and flag not in GENERIC_FLAGS else \
            re.sub(r"\W", "_", urlsplit(api).hostname)
        return {"api": chosen, "base": api, "key": key, "classes": classes, "latest": latest,
                "pages": max(10, int(first.get("pagecount") or 10)),
                "latency": round(time.monotonic() - start, 2)}
    except FetchError as e:
        raise SiteError(str(e))
    except (AttributeError, TypeError, KeyError, ValueError) as e:
        raise SiteError(f"数据格式异常 {type(e).__name__}")


def check_search(api, keywords):
    """FongMi 不带 ac 参数，TVBoxOS 带 ac=detail，两种都要搜得到。

    返回 (能否搜索, 搜到的影片)。有些站禁用搜索，或者不管搜什么都返回最新列表。
    """
    hits, usable, errors, calls = [], True, 0, 0
    for extra in ({"quick": "false", "extend": ""}, {"ac": "detail"}):
        ok = 0
        for wd in keywords:
            calls += 1
            try:
                found = [v for v in vods(fetch_json(api, {"wd": wd, **extra})[0]) if wd in str(v.get("vod_name"))]
            except FetchError as e:
                if "不是 JSON" in str(e):  # “暂不支持搜索”
                    return False, []
                errors += 1
                continue
            ok += bool(found)
            if "ac" in extra:
                hits += found[:1]
        usable = usable and ok * 4 >= len(keywords) * 3  # 热门片都搜不全说明片库太薄
    if not usable and errors * 2 > calls:
        raise SiteError("接口不稳定，搜索经常超时")
    return usable, hits if usable else []


def check_detail(api, items):
    """点开影片时客户端会用 ids 再请求一次详情。"""
    for v in items:
        vid = str(v.get("vod_id"))
        got = vods(fetch_json(api, {"ac": "detail", "ids": vid})[0])
        if not got or str(got[0].get("vod_id")) != vid or not playable_first(got):
            raise SiteError("影片详情打不开")


def check_category(api, cls):
    tid, name = cls
    if ADULT_RE.search(name):
        return name, []
    try:
        items = vods(fetch_json(api, {"ac": "detail", "t": tid, "pg": 1})[0])
    except FetchError:
        return name, []
    return name, [v for v in items if lines(v) and is_direct(lines(v)[0][1][0])]


def sample(pools, n, rng):
    """轮流从各类内容里抽样，避免只测到最新的几部。"""
    picked, seen = [], set()
    pools = [rng.sample(p, len(p)) for p in pools if p]
    while pools and len(picked) < n:
        for p in list(pools):
            v = p.pop()
            if not p:
                pools.remove(p)
            vid = str(v.get("vod_id"))
            if vid not in seen and not ADULT_RE.search(str(v.get("type_name") or "")):
                seen.add(vid)
                picked.append(v)
                if len(picked) == n:
                    break
    return picked


def try_play(vod, rng, min_speed):
    """返回 (片名, 速度, 广告次数, 失败原因)。"""
    ls = lines(vod)
    name = str(vod.get("vod_name"))[:20]
    if not ls or not is_direct(ls[0][1][0]):
        return name, None, 0, "没有可直接播放的线路"
    try:
        speed, ads = play(rng.choice(ls[0][1]))
    except PlayError as e:
        return name, None, 0, str(e)
    if speed < min_speed:
        return name, None, 0, "下载太慢，会卡顿"
    return name, speed, ads, ""


def full_check(info, cfg, rng=None):
    """第二阶段：抽样真实播放、详情、搜索、分类。越容易淘汰的检查越靠前。"""
    rng = rng or random.Random()
    api, latest, total = info["api"], info["latest"], cfg["samples"]
    allowed = total * (1 - cfg["min_run_rate"])

    def watch(v):
        return try_play(v, rng, cfg["min_speed"])

    def failed(results):
        return sum(s is None for _, s, _, _ in results)

    def page(pg):
        try:
            return vods(fetch_json(api, {"ac": "detail", "pg": pg})[0])
        except FetchError:
            return []

    with ThreadPoolExecutor(3) as ex:
        # 先试三部，全都播不了（通常是屏蔽地区）就不再浪费时间
        results = list(ex.map(watch, sample([latest], 3, rng)))
        if failed(results) == len(results):
            return summary(info, [], False, results)
        try:
            check_detail(api, latest[:2])
            searchable, hits = check_search(api, cfg["search_keywords"])
        except FetchError as e:
            raise SiteError(str(e))
        # 热门片 + 整个片库的新旧各页：老片常放在另外的服务器上，必须单独测到
        n = info["pages"]
        pages = list(ex.map(page, [rng.randint(2, 1 + n // 10), *(rng.randint(1, n) for _ in range(5))]))
        todo = sample([hits], 3, rng)
        todo += sample(pages, total - len(results) - len(todo), rng)
        while todo and failed(results) <= allowed:
            results += ex.map(watch, todo[:3])
            todo = todo[3:]
        if failed(results) > allowed:
            return summary(info, [], searchable, results)
        cats = [n for n, v in ex.map(lambda c: check_category(api, c), info["classes"]) if v]
    if len(cats) < 5:
        raise SiteError("有内容的分类太少")
    return summary(info, cats, searchable, results)


def summary(info, categories, searchable, results):
    speeds = sorted(s for _, s, _, _ in results if s)
    return {**{k: info[k] for k in ("api", "base", "key", "latency")},
            "categories": list(dict.fromkeys(categories)), "searchable": searchable,
            "tested": len(results), "played": len(speeds),
            "speed": round(speeds[len(speeds) // 2], 1) if speeds else 0,
            "ads": round(sum(a for _, s, a, _ in results if s) / len(speeds), 1) if speeds else 0,
            "failures": [e for _, s, _, e in results if not s]}
