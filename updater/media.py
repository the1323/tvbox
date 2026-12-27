"""真实播放测试：解析 m3u8，下载片段，解密，用 ffmpeg 解码出画面和声音。"""
import re
import subprocess
from urllib.parse import urljoin

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .net import FetchError, fetch, is_public_url

AD_MAX_SECONDS = 45
ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


class PlayError(Exception):
    pass


def attrs(line):
    return {k: v.strip('"') for k, v in ATTR_RE.findall(line.split(":", 1)[1])}


def parse_playlist(text, base):
    """返回 ("master", [(带宽, 网址)]) 或 ("media", [片段])。"""
    if not text.lstrip("\ufeff \r\n\t").startswith("#EXTM3U"):
        raise PlayError("不是 m3u8 文件")
    variants, segs = [], []
    bw, dur, key, init, rng, seq = None, 0.0, None, None, None, 0
    for line in (l.strip() for l in text.splitlines()):
        if line.startswith("#EXT-X-STREAM-INF:"):
            bw = int(attrs(line).get("BANDWIDTH") or 0)
        elif line.startswith("#EXTINF:"):
            m = re.match(r"[\d.]+", line[8:].strip())
            dur = float(m.group(0)) if m else 0.0
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            seq = int(line.split(":")[1])
        elif line.startswith("#EXT-X-KEY:"):
            a = attrs(line)
            key = None if a.get("METHOD") == "NONE" else {
                "method": a.get("METHOD"), "uri": urljoin(base, a.get("URI", "")), "iv": a.get("IV")}
        elif line.startswith("#EXT-X-MAP:"):
            init = urljoin(base, attrs(line).get("URI", ""))
        elif line.startswith("#EXT-X-BYTERANGE:"):
            rng = line.split(":", 1)[1]
        elif line and not line.startswith("#"):
            url = urljoin(base, line)
            if bw is not None:
                variants.append((bw, url))
                bw = None
            else:
                segs.append({"url": url, "dur": dur, "key": key, "init": init, "range": rng, "seq": seq + len(segs)})
                rng = None
    if variants:
        return "master", variants
    if not segs:
        raise PlayError("m3u8 是空的")
    return "media", segs


def count_ads(segs):
    """插播广告的特征：夹在正片里的短片段，而且来自和正片不同的目录。"""
    by_dir = {}
    for s in segs:
        d = s["url"].rsplit("/", 1)[0]
        by_dir[d] = by_dir.get(d, 0) + s["dur"]
    main = max(by_dir, key=by_dir.get)
    ads, run = 0, 0.0
    for s in segs + [None]:
        if s and s["url"].rsplit("/", 1)[0] != main:
            run += s["dur"]
            continue
        ads += 0 < run <= AD_MAX_SECONDS
        run = 0.0
    return ads


def _get(url, **kw):
    if not is_public_url(url):
        raise PlayError("视频地址无效")
    try:
        return fetch(url, tries=3, **kw)
    except FetchError as e:
        raise PlayError(str(e))


def load_segments(url):
    for _ in range(3):
        body, final, _t = _get(url, max_bytes=8 << 20)
        try:
            kind, items = parse_playlist(body.decode("utf-8", "replace"), final)
        except (ValueError, IndexError):
            raise PlayError("m3u8 格式错误")
        if kind == "media":
            return items
        url = max(items)[1]  # 播放器带宽够时会选最高清晰度
    raise PlayError("m3u8 嵌套过深")


def decrypt(data, key, seq, key_bytes):
    if key["method"] != "AES-128":
        raise PlayError(f"不支持的加密 {key['method']}")
    if len(key_bytes) != 16 or not data or len(data) % 16:
        raise PlayError("解密失败")
    iv = bytes.fromhex(key["iv"][2:].zfill(32)) if key["iv"] else seq.to_bytes(16, "big")
    d = Cipher(algorithms.AES(key_bytes), modes.CBC(iv)).decryptor()
    out = d.update(data) + d.finalize()
    return out[:-out[-1]] if 1 <= out[-1] <= 16 else out


def container(data):
    """识别真实封装格式，规则与安卓播放器 ExoPlayer 的 TsExtractor.sniff 一致：

    前 188 字节内能找到连续 5 个 TS 包就能播，所以带一小段图片头伪装的片段也没问题。
    """
    if len(data) >= 188 * 6 and any(all(data[i + 188 * k] == 0x47 for k in range(5)) for i in range(188)):
        return "mpegts"
    if data[4:8] in (b"ftyp", b"styp", b"moof", b"sidx", b"moov"):
        return "mov"
    raise PlayError("片段不是标准视频格式")


def decode(data):
    """解码几秒，必须同时有画面和声音。固定格式且只读管道，不让 ffmpeg 访问网络或文件。"""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", "pipe",
           "-f", container(data), "-i", "pipe:0", "-map", "0:v:0", "-map", "0:a:0",
           "-t", "3", "-threads", "1", "-progress", "pipe:1", "-f", "null", "-"]
    try:
        p = subprocess.run(cmd, input=data, capture_output=True, timeout=40)
    except subprocess.TimeoutExpired:
        raise PlayError("解码超时")
    frames = [int(x) for x in re.findall(rb"frame=\s*(\d+)", p.stdout)]
    if p.returncode or not frames or frames[-1] < 10:
        raise PlayError("无法解码出画面和声音")


def play(url):
    """像播放器一样播放开头和中间各一段，返回 (下载速度是播放速度的几倍, 插播广告次数)。"""
    segs = load_segments(url)
    if sum(s["dur"] for s in segs) < 30:
        raise PlayError("视频太短，可能是占位片")
    seconds, spent, keys = 0.0, 0.0, {}
    for i in sorted({0, len(segs) // 2}):
        s = segs[i]
        headers = None
        if s["range"]:
            n, _, off = s["range"].partition("@")
            if not off:
                raise PlayError("不支持的分段方式")
            headers = {"Range": f"bytes={off}-{int(off) + int(n) - 1}"}
        data, _, took = _get(s["url"], max_bytes=40 << 20, deadline=30, headers=headers)
        if s["key"]:
            uri = s["key"]["uri"]
            if uri not in keys:
                keys[uri] = _get(uri, max_bytes=1024)[0]
            data = decrypt(data, s["key"], s["seq"], keys[uri])
        if s["init"]:
            data = _get(s["init"], max_bytes=4 << 20)[0] + data
        decode(data)
        seconds += s["dur"] or 1
        spent += took
    return seconds / max(spent, 0.05), count_ads(segs)
