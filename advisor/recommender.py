"""固定超清画质下的远程串流码率与帧率推荐算法（含负载延迟膨胀 Bufferbloat、双端融合与透明拆解）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

PEER_PROFILES: Dict[str, Dict[str, object]] = {
    "lan": {
        "label": "同局域网",
        "cap_mbps": 50.0,
        "stability": 1.00,
        "desc": "局域网内高速直连",
    },
    "wifi": {
        "label": "宿舍 Wi-Fi",
        "cap_mbps": 24.0,
        "stability": 0.94,
        "desc": "跨网 Wi-Fi，按常见稳态带宽估算",
    },
    "5g": {
        "label": "外出 5G",
        "cap_mbps": 18.0,
        "stability": 0.88,
        "desc": "蜂窝网络存在基站切换波动",
    },
    "weak": {
        "label": "弱网 / 4G",
        "cap_mbps": 8.0,
        "stability": 0.80,
        "desc": "窄带或弱信号环境，优先稳住操作",
    },
}


@dataclass
class Recommendation:
    quality: str
    bitrate_mbps: int
    bitrate_min: int
    bitrate_max: int
    fps: int
    fps_hint: str
    level: str  # ok | warn | danger
    summary: str
    reason: str
    speed_mbs: float
    hourly_gb: float
    peer_profile: str
    peer_label: str
    bottleneck: str  # host_upload | peer_network | stability | bufferbloat | direct_e2e | balanced
    accuracy_mode: str  # direct | paired_remote | preset
    accuracy_label: str
    ceiling_mbps: float = 30.0
    utilization_pct: int = 60
    bufferbloat_ms: Optional[float] = None
    breakdown: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def _round_bitrate(val: float) -> int:
    """将连续估算值映射为直观顺手的 UU 远程滑块整数值（4 ~ 50 Mbps）。"""
    clamped = max(4.0, min(50.0, val))
    if clamped <= 20.0:
        return int(round(clamped))
    if clamped <= 32.0:
        return int(round(clamped / 2.0) * 2)
    return int(round(clamped / 5.0) * 5)


def _stability_and_bloat_factors(
    ping: float,
    jitter: float,
    loss: float,
    bufferbloat: Optional[float] = None,
) -> tuple[float, float, List[str]]:
    """返回 (稳定性综合系数, 缓冲膨胀系数, 中文扣减拆解步骤)。"""
    steps: List[str] = []

    if jitter <= 6.0:
        j_f = 1.00
    elif jitter <= 15.0:
        j_f = 1.00 - (jitter - 6.0) * (0.12 / 9.0)
        steps.append(f"延迟抖动 {jitter:.1f} ms（轻度波动，×{j_f:.2f}）")
    elif jitter <= 30.0:
        j_f = 0.88 - (jitter - 15.0) * (0.18 / 15.0)
        steps.append(f"延迟抖动 {jitter:.1f} ms（明显抖动，×{j_f:.2f}）")
    else:
        j_f = 0.62
        steps.append(f"延迟抖动 {jitter:.1f} ms（剧烈抖动，×{j_f:.2f}）")

    if loss <= 0.1:
        l_f = 1.00
    elif loss <= 1.0:
        l_f = 0.85
        steps.append(f"存在 {loss:.1f}% 轻微丢包（×0.85 防重传卡顿）")
    elif loss <= 3.0:
        l_f = 0.68
        steps.append(f"存在 {loss:.1f}% 丢包（×0.68 防画面雪崩）")
    else:
        l_f = 0.50
        steps.append(f"持续丢包 {loss:.1f}%（×0.50 优先保操作响应）")

    if ping <= 55.0:
        p_f = 1.00
    elif ping <= 95.0:
        p_f = 0.92
        steps.append(f"往返延迟 {ping:.0f} ms 偏高（×0.92）")
    else:
        p_f = 0.82
        steps.append(f"往返延迟 {ping:.0f} ms 过高（×0.82）")

    b_f = 1.00
    if bufferbloat is not None:
        if bufferbloat <= 15.0:
            b_f = 1.00
            steps.append(f"满载延迟膨胀 +{bufferbloat:.0f} ms（队列极稳，无排队粘滞）")
        elif bufferbloat <= 40.0:
            b_f = 0.88
            steps.append(f"满载延迟膨胀 +{bufferbloat:.0f} ms（路由器轻度排队，×0.88）")
        elif bufferbloat <= 80.0:
            b_f = 0.76
            steps.append(f"满载延迟膨胀 +{bufferbloat:.0f} ms（明显排队发粘，×0.76）")
        else:
            b_f = 0.66
            steps.append(f"满载延迟膨胀 +{bufferbloat:.0f} ms（严重缓冲膨胀，×0.66）")

    return j_f * l_f * p_f, b_f, steps


def recommend_stream_settings(
    upload_mbps: Optional[float],
    ping_ms: Optional[float],
    jitter_ms: Optional[float],
    loss_pct: Optional[float],
    peer_profile: str = "wifi",
    proxy_warning: bool = False,
    bufferbloat_ms: Optional[float] = None,
    tablet_report: Optional[Dict[str, object]] = None,
) -> Recommendation:
    """综合电脑端与平板端实测数据，输出「固定超清」下的最优码率、帧率与透明算式拆解。"""
    profile_key = peer_profile if peer_profile in PEER_PROFILES else "wifi"
    profile = PEER_PROFILES[profile_key]
    peer_cap = float(profile["cap_mbps"])
    peer_stability = float(profile["stability"])
    peer_label = str(profile["label"])

    tablet_mode = str((tablet_report or {}).get("mode") or "")

    # ------------------------------------------------------------------
    # 模式 1（最高精度）：电脑 <-> 平板同网端到端直连实测（含满载膨胀与刷新率）
    # ------------------------------------------------------------------
    if tablet_report and tablet_mode == "direct" and tablet_report.get("throughput_mbps"):
        e2e_mbps = float(tablet_report["throughput_mbps"])
        ping = float(tablet_report.get("rtt_ms") if tablet_report.get("rtt_ms") is not None else (ping_ms or 15.0))
        jitter = float(tablet_report.get("jitter_ms") if tablet_report.get("jitter_ms") is not None else (jitter_ms or 3.0))
        loss = max(0.0, float(tablet_report.get("loss_pct") if tablet_report.get("loss_pct") is not None else (loss_pct or 0.0)))
        e2e_bloat = tablet_report.get("bufferbloat_ms")
        bloat_val = float(e2e_bloat) if e2e_bloat is not None else bufferbloat_ms
        dev_name = str(tablet_report.get("device_label") or "平板")
        refresh_hz = int(tablet_report.get("refresh_hz") or 60)

        breakdown = [f"电脑 → {dev_name} 端到端实测带宽：{e2e_mbps:.1f} Mbps"]
        base_safe = e2e_mbps * 0.78
        breakdown.append(f"预留 22% 关键帧防抖余量 → {base_safe:.1f} Mbps")

        stab_f, bloat_f, st_steps = _stability_and_bloat_factors(ping, jitter, loss, bloat_val)
        breakdown.extend(st_steps)

        ideal = base_safe * stab_f * bloat_f
        bitrate = _round_bitrate(ideal)
        breakdown.append(f"综合映射超清档位 → 推荐 {bitrate} Mbps")

        if loss >= 4.0 or bitrate <= 5 or ping >= 130.0:
            fps, fps_hint = 30, "先稳住操作不卡顿"
        elif (loss >= 2.0 and bitrate <= 9) or (bitrate <= 7 and jitter >= 20.0):
            fps, fps_hint = 45, "折中流畅（无45档选30）"
        elif bitrate >= 32 and ping <= 20.0 and jitter <= 5.0 and loss <= 0.1 and (bloat_val is None or bloat_val <= 15.0):
            if refresh_hz >= 90:
                fps, fps_hint = 60, f"极速稳跑（{refresh_hz}Hz 屏可冲 90/120）"
            else:
                fps, fps_hint = 60, "满帧极速稳跑"
        else:
            fps, fps_hint = 60, "丝滑跟手"

        if fps == 30 or loss >= 3.0 or bitrate <= 6:
            level = "danger"
            summary = f"双端直测链路较拥堵，建议先调至 {bitrate} Mbps + {fps} 帧稳住操作"
        elif fps == 45 or loss >= 0.8 or jitter >= 15.0 or bitrate <= 10 or (bloat_val is not None and bloat_val > 40.0):
            level = "warn"
            summary = f"双端直测存在抖动或排队延迟，建议 {bitrate} Mbps 保 {fps} 帧跟手"
        else:
            level = "ok"
            summary = f"已完成与{dev_name}的端到端精测，建议 {bitrate} Mbps 稳跑 {fps} 帧"

        reasons = [f"端到端实测 {e2e_mbps:.1f} Mbps", f"延迟 {ping:.0f} ms / 抖动 {jitter:.1f} ms"]
        if bloat_val is not None:
            reasons.append(f"满载延迟膨胀 +{bloat_val:.0f} ms")
        if loss > 0.1:
            reasons.append(f"丢包 {loss:.1f}%")

        ceiling = max(float(bitrate), min(50.0, e2e_mbps))
        util_pct = int(min(96, max(12, round((bitrate / ceiling) * 100)))) if ceiling > 0 else 60
        span = 2 if bitrate <= 14 else (3 if bitrate <= 24 else 5)
        return Recommendation(
            quality="超清",
            bitrate_mbps=bitrate,
            bitrate_min=max(4, bitrate - span),
            bitrate_max=min(50, bitrate + span),
            fps=fps,
            fps_hint=fps_hint,
            level=level,
            summary=summary,
            reason=" · ".join(reasons),
            speed_mbs=round(bitrate / 8.0, 2),
            hourly_gb=round(bitrate * 0.45, 1),
            peer_profile="direct",
            peer_label=f"{dev_name}（直连实测）",
            bottleneck="bufferbloat" if bloat_f < 0.85 else ("stability" if stab_f < 0.82 else "direct_e2e"),
            accuracy_mode="direct",
            accuracy_label="双端直连精测",
            ceiling_mbps=round(ceiling, 1),
            utilization_pct=util_pct,
            bufferbloat_ms=bloat_val,
            breakdown=breakdown,
        )

    # ------------------------------------------------------------------
    # 模式 2（高精度）：跨外网双端实测同步（电脑上传 + 平板下载实测木桶）
    # ------------------------------------------------------------------
    if tablet_report and tablet_mode == "paired_remote" and tablet_report.get("download_mbps"):
        peer_dl = float(tablet_report["download_mbps"])
        peer_ping = float(tablet_report.get("rtt_ms") or 30.0)
        peer_jit = float(tablet_report.get("jitter_ms") or 5.0)
        peer_loss = max(0.0, float(tablet_report.get("loss_pct") or 0.0))

        host_up = float(upload_mbps) if (upload_mbps and upload_mbps > 0) else None
        host_ping = float(ping_ms) if ping_ms is not None else 35.0
        host_jit = float(jitter_ms) if jitter_ms is not None else 5.0
        host_loss = max(0.0, float(loss_pct)) if loss_pct is not None else 0.0

        total_ping = round((host_ping + peer_ping) * 0.75, 1)
        total_jit = round(max(host_jit, peer_jit) + min(host_jit, peer_jit) * 0.35, 1)
        total_loss = round(min(100.0, host_loss + peer_loss), 1)

        breakdown: List[str] = []
        peer_safe = peer_dl * 0.76
        if host_up is not None:
            host_safe = host_up * 0.72
            breakdown.append(f"电脑实测上传 {host_up:.1f}M（安全值 {host_safe:.1f}M）vs 平板下载 {peer_dl:.1f}M（安全值 {peer_safe:.1f}M）")
            if host_safe <= peer_safe:
                base_cap = host_safe
                raw_ceiling = host_up
                bottleneck = "host_upload"
            else:
                base_cap = peer_safe
                raw_ceiling = peer_dl
                bottleneck = "peer_network"
        else:
            breakdown.append(f"平板实测下载 {peer_dl:.1f}M（安全值 {peer_safe:.1f}M）")
            base_cap = peer_safe
            raw_ceiling = peer_dl
            bottleneck = "peer_network"

        stab_f, bloat_f, st_steps = _stability_and_bloat_factors(total_ping, total_jit, total_loss, bufferbloat_ms)
        breakdown.extend(st_steps)
        if bloat_f < 0.85:
            bottleneck = "bufferbloat"
        elif stab_f < 0.82:
            bottleneck = "stability"

        bitrate = _round_bitrate(base_cap * stab_f * bloat_f)
        breakdown.append(f"双端短板融合计算 → 推荐 {bitrate} Mbps")

        if total_loss >= 4.0 or bitrate <= 5 or total_ping >= 135.0:
            fps, fps_hint = 30, "先稳住操作不卡顿"
        elif (total_loss >= 2.0 and bitrate <= 9) or (bitrate <= 7 and total_jit >= 20.0):
            fps, fps_hint = 45, "折中流畅（无45档选30）"
        else:
            fps, fps_hint = 60, "丝滑跟手"

        if fps == 30 or total_loss >= 3.0 or bitrate <= 6:
            level = "danger"
            summary = f"跨网双端测算带宽紧张，建议先压到 {bitrate} Mbps + {fps} 帧稳住操作"
        elif fps == 45 or total_loss >= 0.8 or total_jit >= 15.0 or bitrate <= 10:
            level = "warn"
            summary = f"双端跨网存在短板或波动，建议 {bitrate} Mbps 保 {fps} 帧丝滑"
        else:
            level = "ok"
            summary = f"双端跨网实测合并完成，超清建议 {bitrate} Mbps 稳跑 {fps} 帧"

        reasons: List[str] = []
        if host_up is not None:
            reasons.append(f"电脑上传 {host_up:.1f}M")
        reasons.append(f"平板下载 {peer_dl:.1f}M")
        reasons.append(f"合并抖动 {total_jit:.1f} ms")
        if total_loss > 0.1:
            reasons.append(f"丢包 {total_loss:.1f}%")

        ceiling = max(float(bitrate), min(50.0, raw_ceiling))
        util_pct = int(min(96, max(12, round((bitrate / ceiling) * 100)))) if ceiling > 0 else 60
        span = 2 if bitrate <= 14 else (3 if bitrate <= 24 else 5)
        return Recommendation(
            quality="超清",
            bitrate_mbps=bitrate,
            bitrate_min=max(4, bitrate - span),
            bitrate_max=min(50, bitrate + span),
            fps=fps,
            fps_hint=fps_hint,
            level=level,
            summary=summary,
            reason=" · ".join(reasons),
            speed_mbs=round(bitrate / 8.0, 2),
            hourly_gb=round(bitrate * 0.45, 1),
            peer_profile="paired_remote",
            peer_label=f"平板跨网实测 ({peer_dl:.0f}M)",
            bottleneck=bottleneck,
            accuracy_mode="paired_remote",
            accuracy_label="双端跨网同步",
            ceiling_mbps=round(ceiling, 1),
            utilization_pct=util_pct,
            bufferbloat_ms=bufferbloat_ms,
            breakdown=breakdown,
        )

    # ------------------------------------------------------------------
    # 模式 3（标准兜底）：电脑端实测（含机房延迟与负载膨胀）+ 接收端四档预设
    # ------------------------------------------------------------------
    if upload_mbps is None or upload_mbps <= 0:
        fallback_b = _round_bitrate(min(15.0, peer_cap * 0.75))
        return Recommendation(
            quality="超清",
            bitrate_mbps=fallback_b,
            bitrate_min=max(4, fallback_b - 3),
            bitrate_max=min(50, fallback_b + 3),
            fps=60 if fallback_b >= 8 else 30,
            fps_hint="待测速核准",
            level="warn",
            summary="正在等待首次测速，先显示通用参考值",
            reason="点右上角「一键体检」或下方「连平板精测」获取精准方案",
            speed_mbs=round(fallback_b / 8.0, 2),
            hourly_gb=round(fallback_b * 0.45, 1),
            peer_profile=profile_key,
            peer_label=peer_label,
            bottleneck="balanced",
            accuracy_mode="preset",
            accuracy_label="单端估算",
            ceiling_mbps=peer_cap,
            utilization_pct=55,
            bufferbloat_ms=None,
            breakdown=["尚未运行实测，显示保守默认建议"],
        )

    ping = float(ping_ms) if ping_ms is not None else 35.0
    jitter = float(jitter_ms) if jitter_ms is not None else 5.0
    loss = max(0.0, float(loss_pct)) if loss_pct is not None else 0.0

    host_safe_cap = upload_mbps * 0.72
    breakdown = [f"本机实测上传 {upload_mbps:.1f} Mbps → 留 28% 防抖余量得 {host_safe_cap:.1f} Mbps"]

    if host_safe_cap <= peer_cap:
        base_cap = host_safe_cap
        raw_ceiling = upload_mbps
        bottleneck = "host_upload"
    else:
        base_cap = peer_cap
        raw_ceiling = peer_cap
        bottleneck = "peer_network"
        breakdown.append(f"受「{peer_label}」经验上限约 {int(peer_cap)} Mbps 约束")

    if peer_stability < 1.0:
        base_cap *= peer_stability
        breakdown.append(f"接收端无线链路系数 ×{peer_stability:.2f} → {base_cap:.1f} Mbps")

    stab_f, bloat_f, st_steps = _stability_and_bloat_factors(ping, jitter, loss, bufferbloat_ms)
    breakdown.extend(st_steps)
    if bloat_f < 0.85:
        bottleneck = "bufferbloat"
    elif stab_f < 0.82:
        bottleneck = "stability"

    bitrate = _round_bitrate(base_cap * stab_f * bloat_f)
    breakdown.append(f"综合映射超清档位 → 最终推荐 {bitrate} Mbps")

    if loss >= 4.0 or bitrate <= 5 or ping >= 130.0:
        fps, fps_hint = 30, "先稳住操作不卡顿"
    elif (loss >= 2.0 and bitrate <= 9) or (bitrate <= 7 and jitter >= 20.0):
        fps, fps_hint = 45, "折中流畅（无45档选30）"
    elif bitrate >= 30 and ping <= 25.0 and jitter <= 6.0 and loss <= 0.1 and profile_key == "lan":
        fps, fps_hint = 60, "极速稳跑（可冲90/120）"
    else:
        fps, fps_hint = 60, "丝滑跟手"

    if fps == 30 or loss >= 3.0 or bitrate <= 6:
        level = "danger"
    elif fps == 45 or loss >= 0.8 or jitter >= 15.0 or bitrate <= 10 or profile_key == "weak" or (bufferbloat_ms is not None and bufferbloat_ms > 40.0):
        level = "warn"
    else:
        level = "ok"

    if level == "danger":
        if bottleneck == "peer_network" and loss < 1.0:
            summary = f"接收端处于弱网环境，建议先压到 {bitrate} Mbps + {fps} 帧稳住操作"
        else:
            summary = f"当前网络拥堵或丢包明显，建议先降到 {bitrate} Mbps + {fps} 帧稳住操作"
    elif level == "warn":
        if bottleneck == "bufferbloat":
            summary = f"满载时存在排队延迟，建议压到 {bitrate} Mbps 保 {fps} 帧跟手"
        elif bottleneck == "stability":
            summary = f"网络存在晚高峰抖动，建议把码率压到 {bitrate} Mbps 保 {fps} 帧不卡"
        elif bottleneck == "peer_network":
            summary = f"受限于「{peer_label}」接收带宽，建议 {bitrate} Mbps 跑 {fps} 帧"
        else:
            summary = f"当前上传余量偏紧，建议 {bitrate} Mbps 稳跑 {fps} 帧"
    else:
        summary = f"网络状态不错，超清画质建议 {bitrate} Mbps 稳跑 {fps} 帧"

    reasons = [f"上传 {upload_mbps:.1f}M"]
    if bufferbloat_ms is not None:
        reasons.append(f"满载膨胀 +{bufferbloat_ms:.0f} ms")
    if jitter >= 15.0:
        reasons.append(f"抖动 {jitter:.1f} ms")
    if loss > 0.1:
        reasons.append(f"丢包 {loss:.1f}%")
    if proxy_warning:
        reasons.append("建议保 UU 直连")

    ceiling = max(float(bitrate), min(50.0, raw_ceiling))
    util_pct = int(min(96, max(12, round((bitrate / ceiling) * 100)))) if ceiling > 0 else 60
    span = 2 if bitrate <= 14 else (3 if bitrate <= 24 else 5)
    return Recommendation(
        quality="超清",
        bitrate_mbps=bitrate,
        bitrate_min=max(4, bitrate - span),
        bitrate_max=min(50, bitrate + span),
        fps=fps,
        fps_hint=fps_hint,
        level=level,
        summary=summary,
        reason=" · ".join(reasons),
        speed_mbs=round(bitrate / 8.0, 2),
        hourly_gb=round(bitrate * 0.45, 1),
        peer_profile=profile_key,
        peer_label=peer_label,
        bottleneck=bottleneck,
        accuracy_mode="preset",
        accuracy_label="单端估算",
        ceiling_mbps=round(ceiling, 1),
        utilization_pct=util_pct,
        bufferbloat_ms=bufferbloat_ms,
        breakdown=breakdown,
    )
