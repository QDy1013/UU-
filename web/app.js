(() => {
  const $ = (id) => document.getElementById(id);

  let state = {
    scanning: false,
    monitoring: false,
    pairOpen: false,
    pairTab: "direct",
    pairUrl: "",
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
      `稳妥 ${rec.bitrate_min}–${rec.bitrate_max}M · 约 ${rec.speed_mbs} MB/s`;

    const tag = $("accuracyTag");
    const isPaired = rec.accuracy_mode === "direct" || rec.accuracy_mode === "paired_remote";
    tag.textContent = rec.accuracy_label || (isPaired ? "双端实测" : "单端估算");
    tag.className = `accuracy-tag${isPaired ? " synced" : ""}`;

    const btnPair = $("btnPairToggle");
    if (isPaired) {
      btnPair.innerHTML = `<span class="dot ok" style="margin-right:4px;vertical-align:1px;"></span>已连平板`;
      $("btnClearTablet").classList.remove("hidden");
    } else {
      btnPair.textContent = "连平板精测";
      $("btnClearTablet").classList.add("hidden");
    }
  }

  function renderMetrics(m) {
    if (!m) return;
    $("lblUpload").textContent = "电脑上传";
    $("lblPing").textContent = "往返延迟";
    $("mUpload").textContent = m.upload_mbps != null ? `${m.upload_mbps.toFixed(1)} Mbps` : "--";
    $("mPing").textContent = m.ping_ms != null ? `${Math.round(m.ping_ms)} ms` : "--";
    $("mJitter").textContent = m.jitter_ms != null ? `${m.jitter_ms.toFixed(1)} ms` : "--";
    $("mLoss").textContent = m.loss_pct != null ? `${m.loss_pct.toFixed(1)}%` : "--";
    if (m.node_label) {
      $("probeNode").textContent = m.node_label;
    }
  }

  function renderTabletReport(report) {
    if (!report) return;
    if (report.mode === "direct") {
      $("lblUpload").textContent = "端到端带宽";
      $("lblPing").textContent = "双端真延迟";
      if (report.throughput_mbps != null) $("mUpload").textContent = `${Number(report.throughput_mbps).toFixed(1)} Mbps`;
      if (report.rtt_ms != null) $("mPing").textContent = `${Math.round(report.rtt_ms)} ms`;
      if (report.jitter_ms != null) $("mJitter").textContent = `${Number(report.jitter_ms).toFixed(1)} ms`;
      if (report.loss_pct != null) $("mLoss").textContent = `${Number(report.loss_pct).toFixed(1)}%`;
      $("probeNode").textContent = `电脑 ↔ ${report.device_label || "平板"} 端到端直测`;
      $("directSyncHint").innerHTML = `<span class="text-ok">已于 ${report.timestamp} 同步「${report.device_label}」实测数据</span>`;
    } else if (report.mode === "paired_remote") {
      $("remoteHint").innerHTML =
        `<span class="text-ok">已合并平板下载 ${report.download_mbps} Mbps（${report.timestamp}）</span>`;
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
    if (!samples || samples.length < 2) {
      poly.setAttribute("points", "");
      $("sparkMax").textContent = "";
      return;
    }
    const maxVal = Math.max(40, ...samples.map((v) => v || 0));
    const width = 420;
    const height = 42;
    const step = width / Math.max(1, samples.length - 1);
    const pts = samples
      .map((val, idx) => {
        const clamped = val == null ? maxVal : val;
        const x = (idx * step).toFixed(1);
        const y = (height - (clamped / maxVal) * (height - 6) - 2).toFixed(1);
        return `${x},${y}`;
      })
      .join(" ");
    poly.setAttribute("points", pts);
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
    } catch {
      // 忽略偶发轮询异常
    }
  }

  async function runFullScan() {
    if (state.scanning) return;
    state.scanning = true;
    const btn = $("btnScan");
    btn.disabled = true;
    btn.textContent = "测速体检中...";
    $("statusDot").className = "dot warn";
    $("statusText").textContent = "正在直测远程机房延迟与本机上传带宽（约 5 秒）...";

    try {
      const res = await api("run_full_scan", state.peerProfile);
      renderMetrics(res.metrics);
      renderHealth(res.health);
      if (res.tablet_report) renderTabletReport(res.tablet_report);
      renderRecommendation(res.recommendation);
      $("lastTime").textContent = `上次体检：${res.timestamp}`;
      if (res.metrics && res.metrics.ping_ms != null) {
        state.historyRtt.push(res.metrics.ping_ms);
        if (state.historyRtt.length > 20) state.historyRtt.shift();
        renderSparkline(state.historyRtt);
      }
      await loadPairInfo();
    } catch (err) {
      $("statusDot").className = "dot danger";
      $("statusText").textContent = "体检出错，请检查网络连接后重试";
      $("statusReason").textContent = String(err);
    } finally {
      state.scanning = false;
      btn.disabled = false;
      btn.textContent = "一键体检";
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
      if (tick.live_tx_mbps != null) {
        const mbs = (tick.live_tx_mbps / 8).toFixed(1);
        $("liveTx").textContent = `实时上传：${mbs} MB/s (${tick.live_tx_mbps.toFixed(1)} Mbps)`;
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
    $("monitorPane").classList.toggle("hidden", !on);

    if (state.monitorTimer) {
      clearInterval(state.monitorTimer);
      state.monitorTimer = null;
    }
    if (on) {
      monitorTick();
      state.monitorTimer = setInterval(monitorTick, 3500);
    }
  }

  function togglePairDrawer() {
    state.pairOpen = !state.pairOpen;
    $("pairDrawer").classList.toggle("hidden", !state.pairOpen);
    if (state.pairOpen) {
      loadPairInfo();
    }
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
      $("directSyncHint").textContent = "等待平板扫码测速…";
    } catch (err) {
      console.error(err);
    }
  }

  function bindEvents() {
    $("btnScan").addEventListener("click", runFullScan);
    $("btnHealthOnly").addEventListener("click", refreshHealthOnly);
    $("btnMonitor").addEventListener("click", () => setMonitoring(!state.monitoring));
    $("btnPairToggle").addEventListener("click", togglePairDrawer);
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
        setTimeout(() => { $("btnCopy").textContent = "复制参数"; }, 1400);
      } catch {
        $("btnCopy").textContent = "复制失败";
      }
    });

    $("btnCopyUrl").addEventListener("click", async () => {
      if (!state.pairUrl) return;
      try {
        await navigator.clipboard.writeText(state.pairUrl);
        $("btnCopyUrl").textContent = "已复制";
        setTimeout(() => { $("btnCopyUrl").textContent = "复制"; }, 1400);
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
