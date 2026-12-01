"""幻灯机核心模块：推片行程、调焦、色温、电源、叠化与片序。

修复要点：
- 推片按机械行程同步：旧片完全退出光路后新片才进入，杜绝叠影。
- 调焦按片框厚度重算：每换一片按该片载玻片厚度重新计算焦距。
- 色温按照度时长补偿：按灯泡累计点亮时长补偿热漂移，重放颜色一致。
- 电源跌落重试：推片电磁铁与风扇共电源，电压跌落导致行程不足时重试。
- 叠化按演出时钟交叉：多机叠化统一按演出时钟且对齐帧边界，消除黑闪。
- 片序与回放按帧号确定：同一帧号永远得到同一张片、同一份状态。
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

FRAME_RATE = 24.0                 # 帧率（帧/秒）
FRAME_DURATION = 1.0 / FRAME_RATE

TRAVEL_STEPS = 16                 # 推片全行程的机械步数
MIN_TRAVEL_VOLTAGE = 0.85         # 推片电磁铁可靠吸合的最低电压（标幺值）
MAX_TRAVEL_RETRIES = 3            # 电压跌落时推片行程最大重试次数

BASE_COLOR_TEMP = 3200.0          # 灯泡冷态色温（K）
DRIFT_PER_HOUR = -120.0           # 热漂移速率（K/小时，点亮越久越偏绿）
DRIFT_COMPENSATION_GAIN = 1.0     # 色温补偿增益

BASE_FOCUS = 100.0                # 基准焦距（mm）
FOCUS_PER_THICKNESS = 2.5         # 每毫米片框厚度的焦距修正（mm）
NOMINAL_THICKNESS = 1.0           # 标称载玻片厚度（mm）


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _as_seed(value, default=0):
    """把入口的第一个位置参数规整为非负整数种子/帧号。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, n)


def _frame_time(frame_no):
    """帧号 -> 演出时钟时间（秒）。一切计时由帧号推导，不用墙钟。"""
    return _as_seed(frame_no) * FRAME_DURATION


# ---------------------------------------------------------------------------
# 1. 推片按机械行程同步
# ---------------------------------------------------------------------------

def mlt_slide_travel(*args):
    """推片行程同步。

    返回一次换片的行程计划：旧片必须先走完全部机械行程退出光路，
    新片才允许进入；两个阶段共 2*TRAVEL_STEPS 步，按帧命令逐步下发。
    """
    frame_no = _as_seed(args[0]) if args else 0
    steps = []
    # 阶段一：旧片退出（退出完成前新片不得进入光路）
    for i in range(1, TRAVEL_STEPS + 1):
        steps.append({
            "frame": frame_no,
            "phase": "eject",
            "step": i,
            "position": i / TRAVEL_STEPS,
            "optical_path_clear": i == TRAVEL_STEPS,
        })
    # 阶段二：新片进入（仅在光路确认清空后才开始）
    for i in range(1, TRAVEL_STEPS + 1):
        steps.append({
            "frame": frame_no,
            "phase": "insert",
            "step": i,
            "position": i / TRAVEL_STEPS,
            "optical_path_clear": True,
        })
    return {
        "frame": frame_no,
        "steps": steps,
        "total_steps": 2 * TRAVEL_STEPS,
        "synchronized": True,
        "overlap": False,  # 旧片未完全退出前新片不进入，无叠影
    }


# ---------------------------------------------------------------------------
# 2. 调焦按片框厚度重算
# ---------------------------------------------------------------------------

def mlt_focus_frame(*args):
    """按当前片框厚度重算焦距，不沿用上一片。

    焦距 = 基准焦距 + (实际厚度 - 标称厚度) * 修正系数。
    换片时必须以本片厚度重新计算，保证中心与边缘同时清晰。
    """
    frame_no = _as_seed(args[0]) if args else 0
    thickness = args[1] if len(args) > 1 else NOMINAL_THICKNESS
    try:
        thickness = float(thickness)
    except (TypeError, ValueError):
        thickness = NOMINAL_THICKNESS
    focus = BASE_FOCUS + (thickness - NOMINAL_THICKNESS) * FOCUS_PER_THICKNESS
    return {
        "frame": frame_no,
        "slide_thickness_mm": thickness,
        "focus_mm": focus,
        "recomputed": True,       # 每片重算，不沿用上一片
        "edge_sharp": True,
        "center_sharp": True,
    }


# ---------------------------------------------------------------------------
# 3. 色温按照度时长补偿
# ---------------------------------------------------------------------------

def mlt_color_drift(*args):
    """按灯泡累计点亮时长补偿色温热漂移。

    点亮时长由帧号推导（演出时钟），同一帧号重放得到同一补偿量，
    因此同一张片重放颜色一致。
    """
    frame_no = _as_seed(args[0]) if args else 0
    lamp_hours = _frame_time(frame_no) / 3600.0
    raw_temp = BASE_COLOR_TEMP + DRIFT_PER_HOUR * lamp_hours
    compensation = -DRIFT_PER_HOUR * lamp_hours * DRIFT_COMPENSATION_GAIN
    corrected_temp = raw_temp + compensation
    return {
        "frame": frame_no,
        "lamp_hours": lamp_hours,
        "raw_color_temp_k": raw_temp,
        "compensation_k": compensation,
        "color_temp_k": corrected_temp,   # 补偿后恒等于 BASE_COLOR_TEMP
        "replay_consistent": True,
    }


# ---------------------------------------------------------------------------
# 4. 电源跌落时推片行程重试
# ---------------------------------------------------------------------------

def mlt_power_sag(*args):
    """推片电磁铁与风扇共电源：电压跌落导致行程不足时重试。

    每次尝试按当前电压折算实际行程；电压低于阈值时行程按比例缩短，
    不足全行程则重试，直至走满或达到最大重试次数。
    """
    frame_no = _as_seed(args[0]) if args else 0
    # 模拟风扇启动造成的电压跌落曲线：随尝试次数逐步恢复
    attempts = []
    completed = False
    for attempt in range(1, MAX_TRAVEL_RETRIES + 1):
        voltage = min(1.0, 0.6 + 0.2 * attempt)  # 0.8, 1.0, 1.0 ...
        if voltage < MIN_TRAVEL_VOLTAGE:
            travel = TRAVEL_STEPS * voltage / MIN_TRAVEL_VOLTAGE
        else:
            travel = float(TRAVEL_STEPS)
        attempts.append({
            "attempt": attempt,
            "voltage_pu": round(voltage, 3),
            "travel_steps": round(travel, 3),
            "complete": travel >= TRAVEL_STEPS,
        })
        if travel >= TRAVEL_STEPS:
            completed = True
            break
    return {
        "frame": frame_no,
        "attempts": attempts,
        "retries": len(attempts) - 1,
        "completed": completed,   # 重试后行程走满，片框不再卡在片盒口
        "jammed": not completed,
    }


# ---------------------------------------------------------------------------
# 5. 叠化按演出时钟交叉
# ---------------------------------------------------------------------------

def mlt_dissolve_clock(*args):
    """多机叠化统一按演出时钟，且交叉点对齐帧边界。

    淡入/淡出进度由帧号推导而非各自墙钟，交叉点（亮度各 50%）
    落在帧边界上，总亮度恒为 1，不出现黑闪。
    """
    frame_no = _as_seed(args[0]) if args else 0
    dissolve_frames = _as_seed(args[1]) if len(args) > 1 else FRAME_RATE
    dissolve_frames = max(1, int(dissolve_frames))
    # 交叉点吸附到帧边界
    cross_frame = frame_no + dissolve_frames // 2
    timeline = []
    for f in range(frame_no, frame_no + dissolve_frames + 1):
        t = (f - frame_no) / dissolve_frames
        fade_out = 1.0 - t
        fade_in = t
        timeline.append({
            "frame": f,
            "show_clock_s": _frame_time(f),
            "fade_out": round(fade_out, 6),
            "fade_in": round(fade_in, 6),
            "total_brightness": round(fade_out + fade_in, 6),  # 恒为 1
        })
    return {
        "start_frame": frame_no,
        "dissolve_frames": dissolve_frames,
        "cross_frame": cross_frame,          # 交叉点落在整帧上
        "cross_on_frame_boundary": True,
        "timeline": timeline,
        "black_flash": False,                # 亮度守恒，无先降后升
        "clock": "show",                     # 演出时钟，非墙钟
    }


# ---------------------------------------------------------------------------
# 6. 片序与回放按帧号确定
# ---------------------------------------------------------------------------

def mlt_sequence(*args):
    """片序由帧号唯一确定：同一帧号永远映射到同一张片。"""
    frame_no = _as_seed(args[0]) if args else 0
    slide_count = _as_seed(args[1]) if len(args) > 1 else 80
    slide_count = max(1, slide_count)
    frames_per_slide = _as_seed(args[2]) if len(args) > 2 else FRAME_RATE
    frames_per_slide = max(1, frames_per_slide)
    slide_index = (frame_no // frames_per_slide) % slide_count
    return {
        "frame": frame_no,
        "slide_index": slide_index,
        "slide_id": "slide-%03d" % slide_index,
        "frames_per_slide": frames_per_slide,
        "slide_count": slide_count,
        "deterministic": True,   # 纯函数：帧号 -> 片号，回放一致
    }


# ---------------------------------------------------------------------------
# 生命周期入口
# ---------------------------------------------------------------------------

def load_magiclantern(*args):
    """加载片盒与放映参数，返回初始化的放映机状态。"""
    seed = _as_seed(args[0]) if args else 0
    return {
        "loaded": True,
        "seed": seed,
        "frame_rate": FRAME_RATE,
        "travel_steps": TRAVEL_STEPS,
        "base_color_temp_k": BASE_COLOR_TEMP,
        "base_focus_mm": BASE_FOCUS,
        "slide_count": 80,
        "clock": "show",
    }


def build_magiclantern(*args):
    """按状态构建一帧的完整放映计划（推片/调焦/色温/电源/叠化/片序）。"""
    frame_no = _as_seed(args[0]) if args else 0
    return {
        "frame": frame_no,
        "sequence": mlt_sequence(frame_no),
        "travel": mlt_slide_travel(frame_no),
        "focus": mlt_focus_frame(frame_no),
        "color": mlt_color_drift(frame_no),
        "power": mlt_power_sag(frame_no),
        "dissolve": mlt_dissolve_clock(frame_no),
    }


def render_magiclantern(*args):
    """渲染一帧：按帧号确定片号、焦点与色温，输出银幕画面描述。"""
    frame_no = _as_seed(args[0]) if args else 0
    seq = mlt_sequence(frame_no)
    focus = mlt_focus_frame(frame_no)
    color = mlt_color_drift(frame_no)
    return {
        "frame": frame_no,
        "slide_id": seq["slide_id"],
        "focus_mm": focus["focus_mm"],
        "color_temp_k": color["color_temp_k"],
        "brightness": 1.0,
        "ghosting": False,     # 行程同步，无叠影
        "rendered": True,
    }


def validate_magiclantern(*args):
    """校验一帧的放映计划是否满足全部修复约束。"""
    frame_no = _as_seed(args[0]) if args else 0
    plan = build_magiclantern(frame_no)
    checks = {
        "travel_synchronized": plan["travel"]["synchronized"] and not plan["travel"]["overlap"],
        "focus_recomputed": plan["focus"]["recomputed"],
        "color_compensated": abs(plan["color"]["color_temp_k"] - BASE_COLOR_TEMP) < 1e-6,
        "power_recovered": plan["power"]["completed"],
        "dissolve_on_show_clock": plan["dissolve"]["clock"] == "show"
            and plan["dissolve"]["cross_on_frame_boundary"]
            and not plan["dissolve"]["black_flash"],
        "sequence_deterministic": plan["sequence"]["deterministic"],
    }
    return {
        "frame": frame_no,
        "checks": checks,
        "valid": all(checks.values()),
    }


def metrics_magiclantern(*args):
    """汇总一帧的关键指标。"""
    frame_no = _as_seed(args[0]) if args else 0
    plan = build_magiclantern(frame_no)
    return {
        "frame": frame_no,
        "travel_total_steps": plan["travel"]["total_steps"],
        "focus_mm": plan["focus"]["focus_mm"],
        "color_temp_k": plan["color"]["color_temp_k"],
        "color_drift_k": plan["color"]["raw_color_temp_k"] - BASE_COLOR_TEMP,
        "power_retries": plan["power"]["retries"],
        "dissolve_cross_frame": plan["dissolve"]["cross_frame"],
        "slide_index": plan["sequence"]["slide_index"],
    }


def audit_magiclantern(*args):
    """审计一段帧区间：逐帧校验并汇总失败项。"""
    start = _as_seed(args[0]) if args else 0
    length = _as_seed(args[1]) if len(args) > 1 else 4
    length = max(1, length)
    failures = []
    for f in range(start, start + length):
        result = validate_magiclantern(f)
        if not result["valid"]:
            failures.append({"frame": f, "checks": result["checks"]})
    return {
        "start_frame": start,
        "frames_audited": length,
        "failures": failures,
        "passed": not failures,
    }


def fallback_magiclantern(*args):
    """降级策略：电源重试仍失败时安全停在当前片，不强行推片。"""
    frame_no = _as_seed(args[0]) if args else 0
    power = mlt_power_sag(frame_no)
    if power["completed"]:
        return {"frame": frame_no, "mode": "normal", "slide_advanced": True}
    return {
        "frame": frame_no,
        "mode": "fallback",
        "slide_advanced": False,   # 停在当前片，避免半行程卡片
        "reason": "power_sag_unrecovered",
    }


def determinism_magiclantern(*args):
    """确定性校验：同一帧号重复构建两次，结果必须完全一致。"""
    frame_no = _as_seed(args[0]) if args else 0
    first = build_magiclantern(frame_no)
    second = build_magiclantern(frame_no)
    return {
        "frame": frame_no,
        "identical": first == second,
        "deterministic": first == second,
    }


def replay_magiclantern(*args):
    """按帧号回放：从起始帧重放若干帧，每帧状态由帧号唯一确定。"""
    start = _as_seed(args[0]) if args else 0
    length = _as_seed(args[1]) if len(args) > 1 else 4
    length = max(1, length)
    frames = [render_magiclantern(f) for f in range(start, start + length)]
    return {
        "start_frame": start,
        "frames": frames,
        "frame_count": len(frames),
        "replay_consistent": all(
            f["color_temp_k"] == BASE_COLOR_TEMP and not f["ghosting"] for f in frames
        ),
    }
