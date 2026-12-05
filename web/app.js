(() => {
  const $ = (id) => document.getElementById(id);

  let state = {
    scanning: false,
    monitoring: false,
    peerProfile: localStorage.getItem("uu_advisor_peer") || "wifi",
    lastRec: null,
    monitorTimer: null,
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
  }

  function renderMetrics(m) {
    if (!m) return;
    $("mUpload").textContent = m.upload_mbps != null ? `${m.upload_mbps.toFixed(1)} Mbps` : "--";
    $("mPing").textContent = m.ping_ms != null ? `${Math.round(m.ping_ms)} ms` : "--";
    $("mJitter").textContent = m.jitter_ms != null ? `${m.jitter_ms.toFixed(1)} ms` : "--";
    $("mLoss").textContent = m.loss_pct != null ? `${m.loss_pct.toFixed(1)}%` : "--";
    if (m.node_label) {
      $("probeNode").textContent = m.node_label;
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
    const minVal = 0;
    const width = 420;
    const height = 42;
    const step = width / Math.max(1, samples.length - 1);
    const pts = samples
      .map((val, idx) => {
        const clamped = val == null ? maxVal : val;
        const x = (idx * step).toFixed(1);
        const y = (height - ((clamped - minVal) / (maxVal - minVal)) * (height - 6) - 2).toFixed(1);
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

  async function runFullScan() {
    if (state.scanning) return;
    state.scanning = true;
    const btn = $("btnScan");
    btn.disabled = true;
    btn.textContent = "测速体检中...";
    $("statusDot").className = "dot warn";
    $("statusText").textContent = "正在直连测速（测延迟、抖动与上传带宽，约 4 秒）...";

    try {
      const res = await api("run_full_scan", state.peerProfile);
      renderMetrics(res.metrics);
      renderHealth(res.health);
      renderRecommendation(res.recommendation);
      $("lastTime").textContent = `上次体检：${res.timestamp}`;
      if (res.metrics && res.metrics.ping_ms != null) {
        state.historyRtt.push(res.metrics.ping_ms);
        if (state.historyRtt.length > 20) state.historyRtt.shift();
        renderSparkline(state.historyRtt);
      }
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
      if (tick.ping_ms != null) {
        $("mPing").textContent = `${Math.round(tick.ping_ms)} ms`;
      }
      if (tick.jitter_ms != null) {
        $("mJitter").textContent = `${tick.jitter_ms.toFixed(1)} ms`;
      }
      if (tick.loss_pct != null) {
        $("mLoss").textContent = `${tick.loss_pct.toFixed(1)}%`;
      }
      if (tick.live_tx_mbps != null) {
        const mbs = (tick.live_tx_mbps / 8).toFixed(1);
        $("liveTx").textContent = `实时上传：${mbs} MB/s (${tick.live_tx_mbps.toFixed(1)} Mbps)`;
      }
      if (tick.history_rtt) {
        state.historyRtt = tick.history_rtt;
        renderSparkline(state.historyRtt);
      }
      if (tick.recommendation) {
        renderRecommendation(tick.recommendation);
      }
      if (tick.health) {
        renderHealth(tick.health);
      }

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

  function bindEvents() {
    $("btnScan").addEventListener("click", runFullScan);
    $("btnHealthOnly").addEventListener("click", refreshHealthOnly);
    $("btnMonitor").addEventListener("click", () => setMonitoring(!state.monitoring));

    $("btnCopy").addEventListener("click", async () => {
      if (!state.lastRec) return;
      const text = `画质：${state.lastRec.quality}｜自定义码率：${state.lastRec.bitrate_mbps} Mbps｜帧率：${state.lastRec.fps} 帧`;
      try {
        await navigator.clipboard.writeText(text);
        $("btnCopy").textContent = "已复制";
        setTimeout(() => {
          $("btnCopy").textContent = "复制参数";
        }, 1400);
      } catch {
        $("btnCopy").textContent = "复制失败";
      }
    });

    document.querySelectorAll("#peerSeg button").forEach((btn) => {
      btn.addEventListener("click", () => selectPeer(btn.dataset.peer));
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
    // 恢复上次选择的接收端预设
    document.querySelectorAll("#peerSeg button").forEach((b) => {
      b.classList.toggle("active", b.dataset.peer === state.peerProfile);
    });
    await refreshHealthOnly();
    // 打开软件自动执行首次体检
    runFullScan();
  }

  window.addEventListener("pywebviewready", initApp);
})();
