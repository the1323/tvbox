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
BROAD = {"电影", "剧集", "电视剧", "连续剧", "国剧", "外剧", "综艺", "动漫", "短剧", "少儿", "纪录片"}
# 与 FongMi 影视的 Sniffer 规则一致：符合才会直接播放
VIDEO_RE = re.compile(r"https?://[^\s]{12,}\.(?:m3u8|mp4|mkv|flv)")
GENERIC_FLAGS = {"m3u8", "dplayer", "ckplayer", "videojs", "iframe", "ckm3u8", "player"}


class SiteError(Exception):
    pass


MIN_ITEMS = 5  # 少于这么多部的分类不显示：点进去只有一两部，看着像坏了
SLOW = 1.5  # 低于这个倍速要单独重测，确认是不是真的慢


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
    # 有些聚合站只有“电影 剧集 综艺 动漫”几个大类；必须一个成人分类都没有
    if sum(n in BROAD for n in names) >= 4 and not any(ADULT_RE.search(n) for n in names):
        return True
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
        if not flags:
            raise SiteError("没有可直接播放的线路")
        chosen = api
        if not playable_first(latest) and len(flags) == 1:
            chosen, found = line_api(api, next(iter(flags)))
            if not chosen:
                raise SiteError("默认线路是网页，不能直接播放")
            latest = found
        flag = next(iter(flags)).lower() if len(flags) == 1 else ""
        key = flag if re.fullmatch(r"\w{3,20}", flag) and flag not in GENERIC_FLAGS else \
            re.sub(r"\W", "_", urlsplit(api).hostname)
        return {"api": chosen, "base": api, "key": key, "classes": classes, "latest": latest,
                "first_line": lines(latest[0])[0][0] if lines(latest[0]) else "",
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
        if not got or str(got[0].get("vod_id")) != vid or not direct_lines(got[0]):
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


def direct_lines(vod):
    return [(f, urls) for f, urls in lines(vod) if is_direct(urls[0])]


def try_play(vod, rng, tally=None):
    """每条线路各抽一集播放。返回 {线路名: (速度或 None, 广告次数, 失败原因)}。

    tally 记录各线路的 [成功, 抽样]；连续测 4 部全失败的线路视为已坏，不再浪费时间。
    """
    tally = {} if tally is None else tally
    out = {}
    for flag, urls in direct_lines(vod):
        n = tally.setdefault(flag, [0, 0])
        if len(tally) > 1 and n[1] >= 4 and not n[0]:
            out[flag] = (None, 0, "线路已坏")
            continue
        try:
            speed, ads = play(rng.choice(urls))
            out[flag] = (speed, ads, "")
        except PlayError as e:
            out[flag] = (None, 0, str(e))
        n[0] += out[flag][0] is not None
        n[1] += 1
    return out or {"": (None, 0, "没有可直接播放的线路")}


def is_slow(result):
    return any(s is not None and s < SLOW for s, _, _ in result.values())


def playable(result):
    """有一条线路能播就算能播：客户端里可以换线路。"""
    return any(s is not None for s, _, _ in result.values())


def full_check(info, cfg, rng=None):
    """第二阶段：抽样真实播放、详情、搜索、分类。越容易淘汰的检查越靠前。"""
    rng = rng or random.Random()
    api, latest, total = info["api"], info["latest"], cfg["samples"]
    allowed = total * (1 - cfg["min_run_rate"])
    tally = {}

    def watch(v):
        return try_play(v, rng, tally)

    def watch_all(vods_):
        """并发抽样；电视一次只放一部，所以测出慢的要单独重测，速度才准。"""
        out = list(ex.map(watch, vods_))
        return [watch(v) if is_slow(r) else r for v, r in zip(vods_, out)]

    def failed(results):
        return sum(not playable(r) for r in results)

    def page(pg):
        try:
            return vods(fetch_json(api, {"ac": "detail", "pg": pg})[0])
        except FetchError:
            return []

    with ThreadPoolExecutor(3) as ex:
        # 先试三部，全都播不了（通常是屏蔽地区）就不再浪费时间
        results = watch_all(sample([latest], 3, rng))
        if failed(results) == len(results):
            return summary(info, [], False, results, tally)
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
            results += watch_all(todo[:3])
            todo = todo[3:]
        if failed(results) > allowed:
            good = [f for f, (ok, n) in tally.items() if n >= 3 and ok >= cfg["min_play_rate"] * n]
            if len(tally) > 1 and good:  # 坏线路太多但有好线路：只取好线路，从头再测一遍
                for f in sorted(good, key=lambda f: -tally[f][1]):
                    variant, items = line_api(info["base"], f)
                    if variant:
                        return full_check({**info, "api": variant, "latest": items, "first_line": f}, cfg, rng)
            return summary(info, [], searchable, results, tally)
        api, line = choose_line(info, tally, cfg["min_play_rate"])
        info = {**info, "api": api}
        cats = [n for n, v in ex.map(lambda c: check_category(api, c), info["classes"]) if len(v) >= MIN_ITEMS]
    if len(cats) < 4:
        raise SiteError("有内容的分类太少")
    return summary(info, cats, searchable, results, tally, line)


def line_api(api, flag):
    """只返回某一条线路的接口变体，让它成为默认线路。返回 (地址或 None, 影片)。"""
    for variant in (f"{api}/from/{flag}", f"{api}/?from={flag}"):
        try:
            items = vods(fetch_json(variant, {"ac": "detail", "pg": 1})[0])
        except FetchError:
            continue
        if playable_first(items) and all(lines(v)[0][0] == flag for v in items if lines(v)):
            return variant, items
    return None, []


def choose_line(info, tally, minimum):
    """默认线路能播就保留全部线路；默认线路不行，就换成最稳的那条。"""
    if len(tally) < 2:
        return info["api"], None
    first = info["first_line"]
    if first in tally and tally[first][0] >= minimum * tally[first][1]:
        return info["api"], None
    ranked = sorted((f for f, (ok, n) in tally.items() if n >= 5 and ok >= minimum * n),
                    key=lambda f: tally[f][0] / tally[f][1], reverse=True)
    for f in ranked:
        api, _ = line_api(info["base"], f)
        if api:
            return api, f
    raise SiteError("默认线路放不了，也没有稳定的备用线路")


def summary(info, categories, searchable, results, tally, line=None):
    good = [r for r in results if playable(r)]
    best = [max((x for x in r.values() if x[0] is not None), key=lambda x: x[0]) for r in good]
    speeds = sorted(s for s, _, _ in best)
    played, tested = tally[line] if line else (len(good), len(results))
    return {**{k: info[k] for k in ("base", "key", "latency")}, "api": info["api"],
            "categories": list(dict.fromkeys(categories)), "searchable": searchable,
            "tested": tested, "played": played, "lines": tally,
            "speed": round(speeds[len(speeds) // 2], 1) if speeds else 0,
            "ads": round(sum(a for _, a, _ in best) / len(best), 1) if best else 0,
            "failures": [next(iter(r.values()))[2] for r in results if not playable(r)]}
