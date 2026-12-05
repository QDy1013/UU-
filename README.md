# UU 码率参谋（UU Stream Advisor）

一款面向 **Windows 被控端 + 平板/手机浏览器双端联动** 的极简轻量桌面工具，专为 **UU 远程（及 Moonlight / Sunshine / Parsec 等远程串流）** 场景设计：在**锁定「超清」画质**的前提下，实测真实网络链路并一键推荐最合适的 **自定义码率（Mbps）** 与 **帧率（FPS）**，同时提供「防翻车」系统体检。

> 内存占用约 **75 MB**（基于 Python + Windows 原生 WebView2），双击无黑框启动，平板端零安装。

---

## 核心功能

1. **三档精度自适应：支持「电脑 + 平板」双端实测联动**
   - **同网扫码端到端精测（最准）**：电脑内置轻量测速服务并生成本地二维码，平板浏览器扫码即测「**电脑 → 平板**」整条真实管道的传输带宽、往返延迟、抖动与丢包率，结果自动回传电脑桌面窗口，两边同时出推荐参数；
   - **外出 5G / 异地跨网同步**：提供独立静态测速页 `docs/tablet.html`（可直接用 GitHub Pages 托管），平板测完复制短口令贴回电脑，按「电脑实测上传 vs 平板实测下载」物理短板合并计算；
   - **单端快速估算**：不连平板时也能直接测本机上传，并自动优先直测当前 **UU 远程真实机房 IP（TLS 握手换算真实 RTT）**，绕过代理 TUN 网卡的假 `0 ms` Ping。

2. **固定超清画质 · 3D 游戏丝滑优先**
   - 端到端直测预留 22% 防抖余量、单端实测预留 28% 余量，吸收 3D 游戏转视角时的突发关键帧峰值；
   - 自动识别并规避高校校园网教育网内网虚高，且计入测速瞬间正在进行的串流基线带宽；
   - 默认优先保 **60 帧跟手**，仅在持续丢包或带宽严重受限时才降帧稳操作。

3. **后台盯梢（实时监控 + 波动提醒）**
   - 每 3.5 秒极低开销采样实时延迟走势与物理网卡实时上传速度（不抢游戏带宽）；
   - 网络抖动飙高或出现丢包时给出临时降码率建议，并支持系统托盘轻提醒。

4. **防翻车系统体检**
   - **虚拟内存余量**：直读 Windows `GetPerformanceInfo` 与分页文件最大弹性上限，预防虚拟内存撞顶导致的游戏连环闪退；
   - **显卡显存占用**：读取 NVIDIA 独显显存占用（非 N 卡自动跳过）；
   - **远程直连与代理检测**：扫描远程串流进程活跃连接，判断是否经物理网卡直连或误走了代理 TUN 虚拟网卡。

---

## 快速开始

### 环境要求
- Windows 10 / 11（系统已自带 Microsoft Edge WebView2 Runtime）
- Python 3.10+

### 运行方式
```bash
git clone https://github.com/<你的用户名>/uu-stream-advisor.git
cd uu-stream-advisor

# 方式一：双击 launch.bat（首次自动通过清华镜像安装依赖并启动）
# 方式二：手动安装依赖后运行
pip install -r requirements.txt
python app.py
```

日常使用直接双击 **`launch.pyw`** 或 **`launch.vbs`** 即可无黑框启动。

### 跨外网平板测速页（可选）
在 GitHub 仓库的 **Settings → Pages** 中将 Source 设为 `main` 分支的 `/docs` 目录，即可免费获得一个永久在线的跨网平板测速页 `https://<你的用户名>.github.io/uu-stream-advisor/tablet.html`。

---

## 项目结构

```text
uu-stream-advisor/
├── app.py                 # 桌面主窗口（pywebview）、系统托盘与双端 API
├── advisor/
│   ├── recommender.py     # 超清画质码率与帧率推荐算法（支持双端融合）
│   ├── network_probe.py   # UU 真实机房 TLS 延迟探测、稳态上传测速与后台盯梢
│   ├── pair_server.py     # 本机轻量双端测速 HTTP 服务与离线 SVG 二维码
│   └── system_health.py   # 虚拟内存、显存、物理网卡与代理路由体检
├── web/
│   ├── index.html         # 电脑桌面端极简清爽浅色界面
│   ├── style.css
│   ├── app.js
│   └── tablet.html        # 平板同网扫码端到端直测页面
├── docs/
│   └── tablet.html        # 跨外网（5G/异地）纯静态平板测速页（支持 GitHub Pages）
├── assets/                # 应用图标
├── launch.pyw / launch.vbs / launch.bat
├── requirements.txt
└── LICENSE                # MIT License
```

---

## 免责声明与许可

所有测速与系统体检均在本地及你主动触发的设备间完成，不收集、不上传任何个人隐私数据。项目基于 [MIT License](LICENSE) 开源。
