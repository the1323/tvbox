"""排序、生成 TVBox 配置和状态报告。写文件前有保护，不会用坏结果覆盖好结果。"""
import json
import os

HISTORY = 12


def rate(history):
    """每次检测权重相同：断线那次会提前停止、样本很少，不能被样本多的成功次数稀释。"""
    return sum(ok / n for ok, n in history) / len(history) if history else 0.0


def rank(sites, state):
    """能搜索的在前；跟不上播放速度的垫底；家里实测过的在前；再比长期播放成功率（按 5% 分档）、广告多少、速度。"""
    def score(s):
        home = state.get("home", {})
        r = rate(state["sites"].get(s["key"], {}).get("history", [])) or s["played"] / s["tested"]
        return (not s["searchable"], s["speed"] < 1, s["key"] not in home, -round(r * 20), s["ads"] >= 0.5, -min(s["speed"], 20), s["latency"], s["key"])
    return sorted(sites, key=score)


def build(sites):
    """只用 type 1 接口：无需 jar 插件，各版本 TVBox 都支持。"""
    return {
        "spider": "",
        "sites": [{"key": s["key"], "name": s["name"], "type": 1, "api": s["api"],
                   "searchable": int(s["searchable"]), "quickSearch": int(s["searchable"]), "filterable": 0, "changeable": 1,
                   "categories": s["categories"]} for s in sites],
        "parses": [],
    }


def is_safe(new_count, old_count, minimum):
    """可用源骤减多半是检测机器自己断网，保留旧文件更安全。"""
    return new_count >= minimum and new_count * 2 >= old_count


def write_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def show_lines(site):
    return "，".join(f"{f} {ok}/{n}" for f, (ok, n) in site["lines"].items()).replace("|", "/")


def report(sites, rejected, dropped, when, published):
    out = ["# 检测报告", "", f"检测时间：{when}（UTC）", ""]
    if not published:
        out += ["> 本次可用源异常偏少，已保留上一次的源文件。", ""]
    out += [f"## 可用源（{len(sites)}）", "", "| 名称 | 搜索 | 抽样播放 | 各线路成功/抽样 | 下载速度 | 平均每集插播广告 | 分类数 | 接口 |",
            "|---|---|---|---|---|---|---|---|"]
    out += [f"| {s['name']} | {'能' if s['searchable'] else '不能'} | {s['played']}/{s['tested']} | {show_lines(s)} | {s['speed']} 倍速 | "
            f"{s['ads'] or '无'} | {len(s['categories'])} | `{s['api']}` |"
            for s in sites]
    out += ["", f"## 接口正常但没有入选（{len(rejected)}）", "",
            f"另有 {dropped} 个候选接口已失效、没有直链或不是正规影视站，不再列出。", "", "| 接口 | 原因 |", "|---|---|"]
    out += [f"| `{a}` | {' '.join(str(r).replace('|', '/').replace('<', '‹').split())} |" for a, r in sorted(rejected.items())]
    return "\n".join(out) + "\n"
