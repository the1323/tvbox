import argparse
import datetime as dt
import shutil
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .discover import discover, discover_new, identity
from .publish import HISTORY, build, is_safe, rank, rate, read_json, report, write_json
from .site import SiteError, full_check, inspect

ROOT = Path(__file__).resolve().parent.parent


def pmap(fn, items, workers):
    def safe(x):
        try:
            return x, fn(x), None
        except SiteError as e:
            return x, None, str(e)
        except Exception as e:  # 单个源的意外错误不能拖垮整次运行
            return x, None, f"检测出错 {type(e).__name__}: {e}"
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(safe, items))


def check_group(group, cfg, history):
    """同一家资源的多个域名：接口有问题才换下一个；视频播不了说明片库服务器不行，换域名没用。

    返回 (结果或 None, {被排除的接口: 原因}, [播放成功数, 抽样数] 或 None)
    """
    failed = {}
    for info in group[:3]:
        try:
            r = full_check(info, cfg)
        except SiteError as e:
            failed[info["base"]] = str(e)
            continue
        # 单次抽样有运气成分，用最近多次的累计成功率决定去留，避免来回增删
        played = [r["played"], r["tested"]]
        good = rate([played]) >= cfg["min_run_rate"] and rate(history + [played]) >= cfg["min_play_rate"]
        if not good:
            why = Counter(r["failures"]).most_common(2)
            total = f"，累计 {rate(history + [played]):.0%}" if history else ""
            failed[info["base"]] = f"抽样播放成功 {r['played']}/{r['tested']}{total}（" + "，".join(w for w, _ in why) + "）"
        return (r if good else None), failed, played
    return None, failed, None


def run(root=ROOT, log=print):
    started = time.monotonic()
    now = dt.datetime.now(dt.timezone.utc)
    cfg = read_json(root / "config.json", None)
    if not cfg:
        raise SystemExit("config.json 缺失或格式错误")
    state = read_json(root / "state.json", {"candidates": {}, "sites": {}, "last_publish": None})

    log("1/4 收集候选源")
    found = {**discover_new(log), **discover(cfg["upstreams"], log)}
    known = {**state["candidates"], **{a: n for a, n in found.items() if n or a not in state["candidates"]}}
    for a, n in cfg["extra_apis"].items():
        known[a] = n
    # http/https 只差协议时视为同一个，优先 https
    apis = {}
    for a in sorted(known, key=lambda a: not a.startswith("https")):
        apis.setdefault(identity(a), a)
    apis = [a for a in apis.values() if not any(b in a for b in cfg["blocked"])]

    log(f"  用时 {time.monotonic() - started:.0f} 秒")
    log(f"2/4 初筛 {len(apis)} 个接口")
    rejected, dropped, groups = {}, 0, defaultdict(list)
    for api, info, err in pmap(lambda a: inspect(a, 2 if a in state["candidates"] else 1), apis, 64):
        if err:
            dropped += 1
        else:
            groups[info["key"]].append(info)
    log(f"  用时 {time.monotonic() - started:.0f} 秒")
    log(f"3/4 实测播放：{len(groups)} 家资源")
    good = []

    def history(key):
        return state["sites"].get(key, {}).get("history", [])

    for key, res, err in pmap(
            lambda k: check_group(sorted(groups[k], key=lambda i: i["latency"]), cfg, history(k)), list(groups), 24):
        if err:
            rejected[groups[key][0]["base"]] = err
            continue
        site, failed, played = res
        rejected.update(failed)
        if played:
            state["sites"].setdefault(key, {})["history"] = (history(key) + [played])[-HISTORY:]
        if site:
            site["name"] = cfg["names"].get(key) or known.get(site["base"]) or \
                next((known[i["base"]] for i in groups[key] if known.get(i["base"])), "") or key
            site["name"] += "" if site["searchable"] else "(仅浏览)"
            good.append(site)
        log(f"  {'✓' if site else '✗'} {key} " + (f"{site['played']}/{site['tested']} {site['speed']}倍速 广告{site['ads']}" if site else "; ".join(failed.values())[:110]))

    good = rank(good, state)[:cfg["max_sites"]]
    seen = defaultdict(int)
    for s in good:  # 电视上靠名称区分，不能重名
        seen[s["name"]] += 1
        if seen[s["name"]] > 1:
            s["name"] += str(seen[s["name"]])

    out = root / "tv.json"
    old = len(read_json(out, {}).get("sites", []))
    ok = is_safe(len(good), old, cfg["min_sites"])
    if ok:
        write_json(out, build(good))
        state["last_publish"] = now.isoformat(timespec="seconds")
    # 只记住正规影视站，避免候选列表无限膨胀
    alive = {i["base"] for g in groups.values() for i in g}
    state["candidates"] = {a: known[a] for a in sorted(alive | (set(state["candidates"]) & set(apis)))}
    write_json(root / "state.json", state)
    (root / "REPORT.md").write_text(report(good, rejected, dropped, f"{now:%Y-%m-%d %H:%M}", ok), encoding="utf-8", newline="\n")
    log(f"4/4 {'已更新' if ok else '可用源太少，保留旧文件'}：{len(good)} 个可用源，用时 {time.monotonic() - started:.0f} 秒")

    if ok:
        return 0
    last = state["last_publish"]
    stale = not last or now - dt.datetime.fromisoformat(last) > dt.timedelta(days=cfg["alert_after_days"])
    return 1 if stale else 0  # 连续多天失败才报错，偶发问题不打扰


def main():
    argparse.ArgumentParser(prog="updater", description="检测 TVBox 点播源并生成 tv.json").parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    if not shutil.which("ffmpeg"):
        raise SystemExit("需要先安装 ffmpeg")
    sys.exit(run())


if __name__ == "__main__":
    main()
