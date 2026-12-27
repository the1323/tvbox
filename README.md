# 自动更新的 TVBox 点播源

每 6 小时自动找源、真实播放测试，只把在美国能播的写进 `tv.json`。

## 电视上怎么用

在 TVBox / 影视仓 / FongMi 影视的「配置地址」里填：

```
https://raw.githubusercontent.com/the1323/tvbox/main/tv.json
```

只需填一次，以后源的增减会自动生效。打不开时可换备用地址（更新会晚几小时）：

```
https://cdn.jsdelivr.net/gh/the1323/tvbox@main/tv.json
```

- 名称带「(仅浏览)」的源，资源站自己关掉了搜索，只能按分类找片。
- 每个源的检测结果见 [REPORT.md](REPORT.md)。

## 一个源要通过哪些检查

1. 接口能打开，是正规影视站；成人站整站排除，正规站里的成人分类和空分类会隐藏。
2. 默认线路是能直接播放的视频，不需要解析，也不需要第三方 jar 插件。
3. 影片详情能打开；搜索按 FongMi 和 TVBoxOS 两种请求方式测试。
4. 从新片、老片、热门片里抽 20 部，下载片段并解码，必须同时有画面和声音，速度不低于播放速度的 1.5 倍。
5. 在家里网络实测过播不了的源，即使 GitHub 服务器能播也不收录。
6. 最近多次检测的累计成功率不低于 90%。

可用源突然大量减少时（多半是检测机器断网），会保留上一次的文件。连续 3 天无法更新，GitHub 才会发邮件提醒。

## 在自己的 Linux 上运行

需要 Python 3.10+ 和 ffmpeg：

```
pip install -r requirements.txt
python -m updater
```

在看电视的那个网络里运行时加上 `--home`，结果会用来否决家里播不了的源。

定时运行（crontab）：`17 */6 * * * cd /path/to/tvbox && python3 -m updater`

## 可调的设置（config.json）

| 设置 | 作用 |
|---|---|
| `extra_apis` | 手动添加接口，格式 `{"接口地址": "名称"}` |
| `blocked` | 屏蔽不想要的接口，填域名即可 |
| `names` | 自定义显示名称 |
| `max_sites` | 最多保留几个源 |
