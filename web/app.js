(() => {
  const $ = (id) => document.getElementById(id);

  let state = {
    scanning: false,
    monitoring: false,
    breakdownOpen: false,
    pairTab: "direct",
    pairUrl: "",
    remoteUrl: "",
    tabletSeq: 0,
    peerProfile: localStorage.getItem("uu_advisor_peer") || "wifi",
    lastRec: null,
    monitorTimer: null,
    pollTimer: null,
    historyRtt: [],
  };

  function setStatusBadge(el, level, text) {
    const cls = level === "ok" ? "text-ok" : level === "danger" ? "text-danger" : "text-warn";
    el.className = `check-right ${cls}`;
    el.innerHTML = `<span class="dot ${level}"></span>${text}`;
  }

  function formatBloat(val) {
    if (val == null) return { text: "--", cls: "" };
    if (val <= 15) return { text: `+${Math.round(val)} ms · 极稳`, cls: "text-ok" };
    if (val <= 40) return { text: `+${Math.round(val)} ms · 轻排队`, cls: "text-warn" };
    return { text: `+${Math.round(val)} ms · 易粘滞`, cls: "text-danger" };
  }

  function renderRecommendation(rec) {
    if (!rec) return;
    state.lastRec = rec;
    $("statusDot").className = `dot ${rec.level}`;
    $("statusText").textContent = rec.summary;
    $("statusReason").textContent = rec.reason;
    $("recBitrate").textContent = rec.bitrate_mbps;
    $("recFps").textContent = rec.fps;
    $("recFpsHint").textContent = rec.fps_hint;
    $("recTraffic").textContent =
      `稳妥 ${rec.bitrate_min}–${rec.bitrate_max}M · ${rec.speed_mbs} MB/s`;

    // 带宽安全刻度尺（清晰区分本机上限与接收端瓶颈，不造成“只留8%”误解）
    const pct = Math.min(96, Math.max(8, rec.utilization_pct || 50));
    $("gaugeFill").style.width = `${pct}%`;
    $("gaugeMarker").style.left = `${pct}%`;
    const headroom = Math.max(0, 100 - pct);
    if (rec.bottleneck === "peer_network" && rec.accuracy_mode === "preset") {
      $("gaugeCaption").textContent =
        `推荐 ${rec.bitrate_mbps}M / 接收端参考上限 ${rec.ceiling_mbps}M（连右侧平板可测真实上限）`;
    } else {
      $("gaugeCaption").textContent =
        `推荐 ${rec.bitrate_mbps}M / 通道上限 ${rec.ceiling_mbps}M（留 ${headroom}% 防抖余量）`;
    }

    // 透明算式拆解列表
    const list = $("breakdownList");
    list.innerHTML = "";
    (rec.breakdown || []).forEach((step) => {
      const li = document.createElement("li");
      li.textContent = step;
      list.appendChild(li);
    });

    const tag = $("accuracyTag");
    const isPaired = rec.accuracy_mode === "direct" || rec.accuracy_mode === "paired_remote";
    tag.textContent = rec.accuracy_label || (isPaired ? "双端实测" : "单端估算");
    tag.className = `accuracy-tag${isPaired ? " synced" : ""}`;

    $("peerSeg").classList.toggle("dimmed", isPaired);
    if (isPaired) {
      $("pairBadge").innerHTML = `<span class="text-ok">● 已同步</span>`;
      $("peerModeNote").textContent = "当前以右侧平板实测为准（点下方可切回预设）";
      $("btnClearTablet").classList.remove("hidden");
    } else {
      $("pairBadge").textContent = "推荐";
      $("peerModeNote").textContent = "已连平板时优先以实测为准";
      $("btnClearTablet").classList.add("hidden");
    }
  }

  function renderMetrics(m) {
    if (!m) return;
    $("lblUpload").textContent = "电脑上传";
    $("lblPing").textContent = "空载延迟";
    $("mUpload").textContent = m.upload_mbps != null ? `${m.upload_mbps.toFixed(1)} Mbps` : "--";
    $("mPing").textContent = m.ping_ms != null ? `${Math.round(m.ping_ms)} ms` : "--";
    $("mJitter").textContent = m.jitter_ms != null ? `${m.jitter_ms.toFixed(1)} ms` : "--";
    $("mLoss").textContent = m.loss_pct != null ? `${m.loss_pct.toFixed(1)}%` : "--";

    const bl = formatBloat(m.bufferbloat_ms);
    $("mBloat").textContent = bl.text;
    $("mBloat").className = `m-val ${bl.cls}`;

    if (m.node_label) {
      $("probeNode").textContent = m.node_label;
      $("probeNode").title = m.node_label;
    }
  }

  function renderTabletReport(report) {
    if (!report) return;
    if (report.mode === "direct") {
      $("lblUpload").textContent = "端到端带宽";
      $("lblPing").textContent = "双端延迟";
      if (report.throughput_mbps != null) $("mUpload").textContent = `${Number(report.throughput_mbps).toFixed(1)} Mbps`;
      if (report.rtt_ms != null) $("mPing").textContent = `${Math.round(report.rtt_ms)} ms`;
      if (report.jitter_ms != null) $("mJitter").textContent = `${Number(report.jitter_ms).toFixed(1)} ms`;
      if (report.loss_pct != null) $("mLoss").textContent = `${Number(report.loss_pct).toFixed(1)}%`;
      if (report.bufferbloat_ms != null) {
        const bl = formatBloat(Number(report.bufferbloat_ms));
        $("mBloat").textContent = bl.text;
        $("mBloat").className = `m-val ${bl.cls}`;
      }
      const hz = report.refresh_hz ? ` · ${report.refresh_hz}Hz` : "";
      $("probeNode").textContent = `电脑 ↔ ${report.device_label || "平板"}${hz} 端到端直测`;
      $("directSyncHint").innerHTML = `<span class="text-ok">已于 ${report.timestamp} 同步「${report.device_label}」端到端实测数据</span>`;
    } else if (report.mode === "paired_remote") {
      $("remoteHint").innerHTML =
        `<span class="text-ok">已合并平板实测下载 ${report.download_mbps} Mbps（${report.timestamp}）</span>`;
    }
  }

  function renderHealth(h) {
    if (!h) return;
    $("nicLabel").textContent = h.nic_label || "未知网络";

    if (h.memory) {
      $("cVmem").textContent = h.memory.detail;
      setStatusBadge($("cVmemState"), h.memory.level, h.memory.status);
    }
    if (h.gpu) {
      $("cVram").textContent = h.gpu.detail;
      setStatusBadge($("cVramState"), h.gpu.level, h.gpu.status);
    }
    if (h.route) {
      $("cRoute").textContent = h.route.detail;
      setStatusBadge($("cRouteState"), h.route.level, h.route.status);
    }
  }

  function renderSparkline(samples) {
    const poly = $("sparkPath");
    const area = $("sparkArea");
    const dot = $("sparkDot");
    const empty = $("sparkEmpty");

    if (!samples || samples.length < 2) {
      poly.setAttribute("points", "");
      area.setAttribute("points", "");
      dot.setAttribute("cx", "-10");
      $("sparkMax").textContent = "";
      empty.classList.remove("hidden");
      return;
    }

    empty.classList.add("hidden");
    const maxVal = Math.max(45, ...samples.map((v) => v || 0));
    const padX = 6;
    const width = 480 - padX * 2;
    const height = 52;
    const step = width / Math.max(1, samples.length - 1);
    const coords = samples.map((val, idx) => {
      const clamped = val == null ? maxVal : val;
      const x = Number((padX + idx * step).toFixed(1));
      const y = Number((height - (clamped / maxVal) * (height - 10) - 3).toFixed(1));
      return [x, y];
    });
    const pts = coords.map(([x, y]) => `${x},${y}`).join(" ");
    poly.setAttribute("points", pts);
    const first = coords[0];
    const last = coords[coords.length - 1];
    area.setAttribute("points", `${first[0]},${height + 6} ${pts} ${last[0]},${height + 6}`);
    dot.setAttribute("cx", String(last[0]));
    dot.setAttribute("cy", String(last[1]));
    $("sparkMax").textContent = `峰值 ${Math.round(Math.max(...samples.filter(Boolean), 0))} ms`;
  }

  async function api(method, ...args) {
    if (window.pywebview && window.pywebview.api && window.pywebview.api[method]) {
      return await window.pywebview.api[method](...args);
    }
    throw new Error("后端接口尚未就绪");
  }

  async function refreshHealthOnly() {
    try {
      const h = await api("get_health");
      renderHealth(h);
    } catch (err) {
      console.error(err);
    }
  }

  async function loadPairInfo() {
    try {
      const info = await api("get_pair_info");
      state.pairUrl = info.url || "";
      state.tabletSeq = info.seq || 0;
      if (info.url) {
        $("pairUrl").textContent = info.url;
        $("qrBox").innerHTML = info.qr_svg || "暂无二维码";
      } else {
        $("pairUrl").textContent = "未获取到局域网 IP";
        $("qrBox").textContent = "请检查联网";
      }
      if (info.remote_url) {
        state.remoteUrl = info.remote_url;
        $("remoteUrlText").textContent = info.remote_url.replace(/^https?:\/\//, "");
      }
      if (info.remote_qr_svg) {
        $("remoteQrBox").innerHTML = info.remote_qr_svg;
      }
      if (info.tablet_report) {
        renderTabletReport(info.tablet_report);
      }
    } catch (err) {
      console.error(err);
    }
  }

  async function pollTablet() {
    try {
      const res = await api("poll_tablet_report", state.tabletSeq);
      if (res && res.updated) {
        state.tabletSeq = res.seq;
        renderTabletReport(res.tablet_report);
        renderRecommendation(res.recommendation);
        $("lastTime").textContent = `平板同步：${res.tablet_report.timestamp}`;
      }
    } catch {}
  }

  async function runFullScan() {
    if (state.scanning) return;
    state.scanning = true;
    const btn = $("btnScan");
    const bar = $("topBar");
    btn.disabled = true;
    $("scanLabel").textContent = "测速体检中";
    $("scanIcon").classList.add("spinning");
    bar.classList.add("active");
    bar.style.width = "18%";
    $("statusDot").className = "dot warn";
    $("statusText").textContent = "正在直测远程机房延迟、稳态上传与负载膨胀（约 6 秒）...";

    const fakeTick = setInterval(() => {
      const cur = parseFloat(bar.style.width) || 18;
      if (cur < 86) bar.style.width = `${cur + 9}%`;
    }, 650);

    try {
      const res = await api("run_full_scan", state.peerProfile);
      bar.style.width = "100%";
      renderMetrics(res.metrics);
      renderHealth(res.health);
      if (res.tablet_report) renderTabletReport(res.tablet_report);
      renderRecommendation(res.recommendation);
      $("lastTime").textContent = `上次体检：${res.timestamp}`;
      if (res.metrics && res.metrics.ping_ms != null) {
        state.historyRtt.push(res.metrics.ping_ms);
        if (state.historyRtt.length > 24) state.historyRtt.shift();
        if (state.monitoring) renderSparkline(state.historyRtt);
      }
      await loadPairInfo();
    } catch (err) {
      $("statusDot").className = "dot danger";
      $("statusText").textContent = "体检出错，请检查网络连接后重试";
      $("statusReason").textContent = String(err);
    } finally {
      clearInterval(fakeTick);
      state.scanning = false;
      btn.disabled = false;
      $("scanLabel").textContent = "一键体检";
      $("scanIcon").classList.remove("spinning");
      setTimeout(() => {
        bar.classList.remove("active");
        bar.style.width = "0%";
      }, 320);
    }
  }

  async function selectPeer(peerKey) {
    state.peerProfile = peerKey;
    localStorage.setItem("uu_advisor_peer", peerKey);
    document.querySelectorAll("#peerSeg button").forEach((b) => {
      b.classList.toggle("active", b.dataset.peer === peerKey);
    });
    try {
      const rec = await api("recompute_recommendation", peerKey);
      renderRecommendation(rec);
    } catch (err) {
      console.error(err);
    }
  }

  async function monitorTick() {
    if (!state.monitoring || state.scanning) return;
    try {
      const tick = await api("monitor_tick", state.peerProfile);
      if (tick.ping_ms != null) $("mPing").textContent = `${Math.round(tick.ping_ms)} ms`;
      if (tick.jitter_ms != null) $("mJitter").textContent = `${tick.jitter_ms.toFixed(1)} ms`;
      if (tick.loss_pct != null) $("mLoss").textContent = `${tick.loss_pct.toFixed(1)}%`;
      if (tick.target_label) {
        $("monitorLabel").textContent = `${tick.target_label} · 每 3.5 秒采样`;
      }
      if (tick.live_tx_mbps != null) {
        const mbs = (tick.live_tx_mbps / 8).toFixed(1);
        $("liveTx").textContent = `实时上传：${mbs} MB/s (${tick.live_tx_mbps.toFixed(1)}M)`;
      }
      if (tick.history_rtt) {
        state.historyRtt = tick.history_rtt;
        renderSparkline(state.historyRtt);
      }
      if (tick.recommendation) renderRecommendation(tick.recommendation);
      if (tick.health) renderHealth(tick.health);

      const alertEl = $("alertStrip");
      if (tick.alert_message) {
        alertEl.textContent = tick.alert_message;
        alertEl.className = `alert-strip show${tick.alert_level === "danger" ? " danger" : ""}`;
      } else {
        alertEl.className = "alert-strip";
      }
    } catch (err) {
      console.error("monitorTick failed:", err);
    }
  }

  function setMonitoring(on) {
    state.monitoring = on;
    $("monitorSwitch").classList.toggle("on", on);
    $("btnMonitor").setAttribute("aria-checked", String(on));

    if (state.monitorTimer) {
      clearInterval(state.monitorTimer);
      state.monitorTimer = null;
    }
    if (on) {
      $("sparkEmpty").textContent = "正在采集延迟走势...";
      monitorTick();
      state.monitorTimer = setInterval(monitorTick, 3500);
    } else {
      $("monitorLabel").textContent = "开启右上角「后台盯梢」，每 3.5 秒实时监测机房延迟与上传流量";
      $("liveTx").textContent = "实时上传：未开启";
      $("sparkEmpty").textContent = "后台盯梢关闭中 · 打开开关即可查看实时延迟曲线";
      renderSparkline([]);
      $("alertStrip").className = "alert-strip";
    }
  }

  function toggleBreakdown() {
    state.breakdownOpen = !state.breakdownOpen;
    $("breakdownList").classList.toggle("hidden", !state.breakdownOpen);
    $("btnBreakdown").textContent = state.breakdownOpen ? "收起依据 ▴" : "测算依据 ▾";
  }

  function setPairTab(tab) {
    state.pairTab = tab;
    document.querySelectorAll(".pair-tabs button").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    $("panelDirect").classList.toggle("hidden", tab !== "direct");
    $("panelRemote").classList.toggle("hidden", tab !== "remote");
  }

  async function applyRemoteCode() {
    const raw = $("remoteCodeInput").value.trim();
    if (!raw) return;
    try {
      const res = await api("apply_remote_tablet_code", raw, state.peerProfile);
      if (!res.ok) {
        $("remoteHint").innerHTML = `<span class="text-danger">${res.error}</span>`;
        return;
      }
      state.tabletSeq = res.seq;
      renderTabletReport(res.tablet_report);
      renderRecommendation(res.recommendation);
      $("lastTime").textContent = `跨网同步：${res.tablet_report.timestamp}`;
    } catch (err) {
      $("remoteHint").innerHTML = `<span class="text-danger">${String(err)}</span>`;
    }
  }

  async function clearTablet() {
    try {
      const res = await api("clear_tablet_report", state.peerProfile);
      state.tabletSeq = res.seq;
      renderRecommendation(res.recommendation);
      $("remoteHint").textContent = "已切回单端预设估算";
      $("directSyncHint").textContent = "等待平板扫码…（如连不上请在防火墙弹窗点允许，或切右侧跨网模式）";
    } catch (err) {
      console.error(err);
    }
  }

  function bindEvents() {
    $("btnScan").addEventListener("click", runFullScan);
    $("btnHealthOnly").addEventListener("click", refreshHealthOnly);
    $("btnMonitor").addEventListener("click", () => setMonitoring(!state.monitoring));
    $("btnBreakdown").addEventListener("click", toggleBreakdown);
    $("btnApplyRemote").addEventListener("click", applyRemoteCode);
    $("btnClearTablet").addEventListener("click", clearTablet);

    $("remoteCodeInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") applyRemoteCode();
    });

    document.querySelectorAll(".pair-tabs button").forEach((btn) => {
      btn.addEventListener("click", () => setPairTab(btn.dataset.tab));
    });

    document.querySelectorAll("#peerSeg button").forEach((btn) => {
      btn.addEventListener("click", () => selectPeer(btn.dataset.peer));
    });

    $("btnCopy").addEventListener("click", async () => {
      if (!state.lastRec) return;
      const text = `画质：${state.lastRec.quality}｜自定义码率：${state.lastRec.bitrate_mbps} Mbps｜帧率：${state.lastRec.fps} 帧`;
      try {
        await navigator.clipboard.writeText(text);
        $("btnCopy").textContent = "已复制";
        setTimeout(() => { $("btnCopy").textContent = "复制推荐参数"; }, 1400);
      } catch {
        $("btnCopy").textContent = "复制失败";
      }
    });

    $("btnCopyUrl").addEventListener("click", async () => {
      if (!state.pairUrl) return;
      try {
        await navigator.clipboard.writeText(state.pairUrl);
        $("btnCopyUrl").textContent = "已复制";
        setTimeout(() => { $("btnCopyUrl").textContent = "复制网址"; }, 1400);
      } catch {}
    });

    $("btnCopyRemoteUrl").addEventListener("click", async () => {
      if (!state.remoteUrl) return;
      try {
        await navigator.clipboard.writeText(state.remoteUrl);
        $("btnCopyRemoteUrl").textContent = "已复制";
        setTimeout(() => { $("btnCopyRemoteUrl").textContent = "复制网址"; }, 1400);
      } catch {}
    });

    window.addEventListener("keydown", (e) => {
      if (e.key === "F5" || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "r")) {
        e.preventDefault();
        runFullScan();
      }
    });
  }

  async function initApp() {
    bindEvents();
    document.querySelectorAll("#peerSeg button").forEach((b) => {
      b.classList.toggle("active", b.dataset.peer === state.peerProfile);
    });
    await refreshHealthOnly();
    await loadPairInfo();
    state.pollTimer = setInterval(pollTablet, 2000);
    runFullScan();
  }

  window.addEventListener("pywebviewready", initApp);
})();
