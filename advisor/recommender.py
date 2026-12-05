"""固定超清画质下的远程串流码率与帧率推荐算法（3D 游戏丝滑优先）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Dict, List, Optional


# 接收端（手机/平板/远程设备）网络环境预设：
# cap_mbps: 该场景下典型稳定下载余量上限；stability: 无线链路波动折减系数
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
    bottleneck: str  # host_upload | peer_network | stability | balanced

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


def recommend_stream_settings(
    upload_mbps: Optional[float],
    ping_ms: Optional[float],
    jitter_ms: Optional[float],
    loss_pct: Optional[float],
    peer_profile: str = "wifi",
    proxy_warning: bool = False,
) -> Recommendation:
    """结合本机实测网络指标与接收端网络预设，输出「固定超清」下的最优码率与帧率。"""
    profile_key = peer_profile if peer_profile in PEER_PROFILES else "wifi"
    profile = PEER_PROFILES[profile_key]
    peer_cap = float(profile["cap_mbps"])
    peer_stability = float(profile["stability"])
    peer_label = str(profile["label"])

    # 未测速时给出保守初始建议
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
            summary="尚未完成本机测速，先给出通用参考值，请点「一键体检」实测",
            reason="点击右上角「一键体检」，将实测你的真实上传带宽、延迟抖动与丢包率。",
            speed_mbs=round(fallback_b / 8.0, 2),
            hourly_gb=round(fallback_b * 0.45, 1),
            peer_profile=profile_key,
            peer_label=peer_label,
            bottleneck="balanced",
        )

    ping = float(ping_ms) if ping_ms is not None else 35.0
    jitter = float(jitter_ms) if jitter_ms is not None else 5.0
    loss = max(0.0, float(loss_pct)) if loss_pct is not None else 0.0

    # 1) 电脑端上传预留 28% 安全余量，吸收 3D 游戏转视角时的突发关键帧峰值
    host_safe_cap = upload_mbps * 0.72

    # 2) 双端木桶效应：本机上传安全上限 vs 接收端场景上限
    if host_safe_cap <= peer_cap:
        base_cap = host_safe_cap
        bottleneck = "host_upload"
    else:
        base_cap = peer_cap
        bottleneck = "peer_network"

    base_cap *= peer_stability

    # 3) 抖动折减（校园网 / Wi-Fi 晚高峰杀手）
    if jitter <= 6.0:
        jitter_factor = 1.00
    elif jitter <= 15.0:
        jitter_factor = 1.00 - (jitter - 6.0) * (0.12 / 9.0)
    elif jitter <= 30.0:
        jitter_factor = 0.88 - (jitter - 15.0) * (0.18 / 15.0)
    else:
        jitter_factor = 0.62

    # 4) 丢包折减（只要开始丢包，码率越高重传雪崩越严重）
    if loss <= 0.1:
        loss_factor = 1.00
    elif loss <= 1.0:
        loss_factor = 0.85
    elif loss <= 3.0:
        loss_factor = 0.68
    else:
        loss_factor = 0.50

    # 5) 高延迟微调
    if ping <= 50.0:
        ping_factor = 1.00
    elif ping <= 90.0:
        ping_factor = 0.92
    else:
        ping_factor = 0.82

    stability_multiplier = jitter_factor * loss_factor * ping_factor
    if stability_multiplier < 0.82:
        bottleneck = "stability"

    ideal = base_cap * stability_multiplier
    bitrate = _round_bitrate(ideal)

    # 6) 帧率判定：3D 游戏丝滑优先，尽量保住 60 帧，仅在严重拥堵/丢包时降帧
    if loss >= 4.0 or bitrate <= 5 or ping >= 130.0:
        fps = 30
        fps_hint = "先稳住操作不卡顿"
    elif (loss >= 2.0 and bitrate <= 9) or (bitrate <= 7 and jitter >= 20.0):
        fps = 45
        fps_hint = "折中流畅（无45档选30）"
    elif bitrate >= 30 and ping <= 25.0 and jitter <= 6.0 and loss <= 0.1 and profile_key == "lan":
        fps = 60
        fps_hint = "极速稳跑（可冲90/120）"
    else:
        fps = 60
        fps_hint = "丝滑跟手"

    # 7) 健康等级与人话解释
    if fps == 30 or loss >= 3.0 or bitrate <= 6:
        level = "danger"
    elif fps == 45 or loss >= 0.8 or jitter >= 15.0 or bitrate <= 10 or profile_key == "weak":
        level = "warn"
    else:
        level = "ok"

    # 构造精简大白话结论
    if level == "danger":
        if bottleneck == "peer_network" and loss < 1.0:
            summary = f"接收端处于弱网环境，建议先压到 {bitrate} Mbps + {fps} 帧稳住操作"
        else:
            summary = f"当前网络拥堵或丢包明显，建议先降到 {bitrate} Mbps + {fps} 帧稳住操作"
    elif level == "warn":
        if bottleneck == "stability":
            summary = f"网络存在抖动，建议把码率压到 {bitrate} Mbps 保 {fps} 帧不卡"
        elif bottleneck == "peer_network":
            summary = f"受限于「{peer_label}」接收带宽，建议 {bitrate} Mbps 跑 {fps} 帧"
        else:
            summary = f"当前上传余量偏紧，建议 {bitrate} Mbps 稳跑 {fps} 帧"
    else:
        summary = f"网络状态不错，超清画质建议 {bitrate} Mbps 稳跑 {fps} 帧"

    reasons: List[str] = [f"本机上传 {upload_mbps:.1f} Mbps（已留 28% 防抖余量）"]
    if bottleneck == "peer_network":
        reasons.append(f"受「{peer_label}」上限约 {int(peer_cap)} Mbps 约束")
    if jitter >= 15.0:
        reasons.append(f"抖动偏高（{jitter:.1f} ms）已自动降档")
    if loss > 0.1:
        reasons.append(f"存在 {loss:.1f}% 丢包，收紧码率防雪崩")
    if proxy_warning:
        reasons.append("检测到代理通道，建议确保 UU 远程直连")

    span = 2 if bitrate <= 14 else (3 if bitrate <= 24 else 5)
    b_min = max(4, bitrate - span)
    b_max = min(50, bitrate + span)

    return Recommendation(
        quality="超清",
        bitrate_mbps=bitrate,
        bitrate_min=b_min,
        bitrate_max=b_max,
        fps=fps,
        fps_hint=fps_hint,
        level=level,
        summary=summary,
        reason="；".join(reasons),
        speed_mbs=round(bitrate / 8.0, 2),
        hourly_gb=round(bitrate * 0.45, 1),
        peer_profile=profile_key,
        peer_label=peer_label,
        bottleneck=bottleneck,
    )
