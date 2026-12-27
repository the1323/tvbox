"""从 GitHub 上持续更新的仓库里收集候选采集接口。"""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from .net import FetchError, fetch, fetch_json, is_public_url

API_RE = re.compile(r"https?://[^\s\"'<>,，;\\|$]+?(?:/provide/vod|/inc/api\w*\.php)[^\s\"'<>,，;\\|$]*")
# 用文件内容搜索 GitHub，发现新出现的源
SEARCHES = ('"api_site" "provide/vod" extension:json', '"provide/vod" "searchable" extension:json',
            '"inc/apijson.php" extension:json')
ADULT_FILE_RE = re.compile(r"18|sex|jav|xxx|porn|成人|黄", re.I)
EMOJI_RE = re.compile(r"[^\w\u4e00-\u9fff .·+-]")


def clean_name(name):
    name = EMOJI_RE.sub("", str(name or "")).strip(" -._·")
    return re.sub(r"\s+", "", name)[:16]


def normalize(url):
    """去掉参数和 from/at 后缀，得到接口的基础地址。"""
    url = url.split("?")[0].split("#")[0]
    if url.count("://") != 1:  # 套了代理的地址不要
        return None
    scheme, rest = url.split("://")
    url = scheme + "://" + re.sub(r"/{2,}", "/", rest)
    m = re.match(r"(.*?(?:/provide/vod|/inc/api\w*\.php))(?:/|$)", url)
    return m.group(1) if m else None


def identity(api):
    return re.sub(r"^https?://", "", api).lower()


def extract(text):
    """返回 {接口地址: 名称}。JSON 能解析就取名称，否则用正则兜底。"""
    found = {}

    def add(url, name=""):
        api = normalize(url)
        if api and is_public_url(api) and (api not in found or not found[api]):
            found[api] = clean_name(name)

    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("api"), str):
                m = API_RE.search(o["api"])
                if m:
                    add(m.group(0), o.get("name"))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    try:
        walk(json.loads(text, strict=False))
    except (ValueError, RecursionError):
        pass
    for u in API_RE.findall(text):
        add(u)
    return found


def _read_repo_file(spec):
    """spec 形如 owner/repo@branch/path；raw 不通时改用 jsDelivr 镜像。"""
    repo, rest = spec.split("@", 1)
    branch, path = rest.split("/", 1)
    urls = [f"https://raw.githubusercontent.com/{repo}/{branch}/{quote(path)}",
            f"https://cdn.jsdelivr.net/gh/{repo}@{branch}/{quote(path)}"]
    err = None
    for u in urls:
        try:
            return fetch(u, tries=2)[0].decode("utf-8", "replace")
        except FetchError as e:
            err = e
    raise err


def search_github(token, log=print, limit=40):
    """返回搜索到的文件。没有 token 或被限流时返回空，不影响主流程。"""
    files = {}
    for q in SEARCHES:
        data = {}
        for wait in (20, 40, 0):  # 代码搜索限流很严，等一会儿再试
            try:
                data, _ = fetch_json("https://api.github.com/search/code", {"q": q, "per_page": limit}, tries=1,
                                     headers={"Authorization": f"Bearer {token}",
                                              "Accept": "application/vnd.github+json"})
                break
            except FetchError as e:
                if not wait or "429" not in str(e):
                    log(f"  GitHub 搜索失败：{e}")
                    return list(files)
                time.sleep(wait)
        for i in data.get("items") or []:
            if not ADULT_FILE_RE.search(i["path"]):
                ref = i["url"].rsplit("ref=", 1)[-1]
                files[f"{i['repository']['full_name']}@{ref}/{i['path']}"] = 1
    return list(files)


def discover_new(log=print):
    """多个仓库都收录的接口才算数，过滤掉没人用的死链。"""
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        return {}
    votes, names = {}, {}

    def one(spec):
        try:
            return spec.split("@")[0], extract(_read_repo_file(spec))
        except FetchError:
            return spec, {}

    files = search_github(token, log)
    with ThreadPoolExecutor(8) as ex:
        for repo, found in ex.map(one, files):
            for api, name in found.items():
                votes.setdefault(api, set()).add(repo)
                names[api] = names.get(api) or name
    picked = {a: names[a] for a, v in votes.items() if len(v) >= 3}
    log(f"  GitHub 搜索：{len(files)} 个文件，{len(picked)} 个常见接口")
    return picked


def discover(upstreams, log=print):
    merged = {}

    def one(spec):
        try:
            return spec, extract(_read_repo_file(spec)), None
        except FetchError as e:
            return spec, {}, e

    with ThreadPoolExecutor(4) as ex:
        for spec, found, err in ex.map(one, upstreams):
            log(f"  上游 {spec}: " + (f"读取失败 {err}" if err else f"{len(found)} 个接口"))
            for api, name in found.items():
                merged[api] = merged.get(api) or name
    return merged
