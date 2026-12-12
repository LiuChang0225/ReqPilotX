"""Build the original three-page synthetic engineering sample. Run on macOS with ReportLab."""

from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics as fonts
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.colors import HexColor as color
from reportlab.lib.pagesizes import A4
from math import atan2, cos, sin

out = Path(__file__).resolve().parent
out.mkdir(exist_ok=True)
for name, weight in [("cn", "Light"), ("bold", "Medium")]:
    fonts.registerFont(
        TTFont(name, f"/System/Library/Fonts/STHeiti {weight}.ttc", subfontIndex=1)
    )
for name, weight in [("en", ""), ("eb", " Bold")]:
    fonts.registerFont(
        TTFont(name, f"/System/Library/Fonts/Supplemental/Arial{weight}.ttf")
    )
c = canvas.Canvas(
    str(out / "Demo-Sensor.pdf"), pagesize=A4, invariant=True, pageCompression=1
)
c.setTitle("岚屿 L12 | 座舱温湿度传感器技术规范 | R1.2 | 合成演示")
c.setAuthor("ReqPilotX · 合成示例")
c.setSubject("虚构项目及参数，仅供文档审阅演示")
W, H = A4
L = 44
R = W - L
X = W / 2
navy = "#102F47"
ink = "#1A3446"
sub = "#4A6576"
teal = "#006F74"
green = "#008E8E"
edge = "#ACC3CB"
light = "#EEF6F7"
white = "#FFFFFF"
orange = "#A44915"


def txt(x, y, s, sz=11, f="cn", col=ink, a="l", limit=None):
    w = fonts.stringWidth(s, f, sz)
    if limit is not None and w > limit:
        raise ValueError((s, w, limit))
    x -= w * (0.5 if a == "c" else 1 if a == "r" else 0)
    assert x >= 0 and x + w <= W + 0.1, (s, x, w)
    c.setFont(f, sz)
    c.setFillColor(color(col))
    c.drawString(x, H - y, s)


def rect(x, y, w, h, fill):
    c.setFillColor(color(fill))
    c.rect(x, H - y - h, w, h, stroke=0, fill=1)


def line(x, y, x2, y2, col=edge, width=0.55):
    c.setLineWidth(width)
    c.setStrokeColor(color(col))
    c.line(x, H - y, x2, H - y2)


def poly(pts, col):
    p = c.beginPath()
    p.moveTo(pts[0][0], H - pts[0][1])
    for x, y in pts[1:]:
        p.lineTo(x, H - y)
    p.close()
    c.setFillColor(color(col))
    c.drawPath(p, fill=1, stroke=0)


def arrow(x, y, u, v, col=teal, sz=5, width=1):
    angle = atan2(v - y, u - x)
    line(x, y, u, v, col, width)
    poly(
        [(u, v)]
        + [(u - sz * cos(angle + b), v - sz * sin(angle + b)) for b in [-0.42, 0.42]],
        col,
    )


def circle(x, y, r, col):
    c.setFillColor(color(col))
    c.circle(x, H - y, r, stroke=0, fill=1)


def head(i):
    # Three asymmetric vanes form the fictitious lab's monogram.
    for j in range(3):
        x = L + 6 * j
        y = 42 - 3 * j
        poly(
            [(x, 45), (x + 4, 45), (x + 8, y - 5), (x + 4, y - 5)],
            [navy, teal, green][j],
        )
    txt(L + 32, 45, "岚屿汽车电子  /  合成演示", 10, "bold", navy)
    txt(R, 45, "L12  /  THS-012     •     R1.2", 10, "eb", teal, "r")
    line(L, 60, R, 60, navy, 1.2)
    line(L, H - 59, R, H - 59)
    txt(L, H - 37, "虚构项目与参数，仅供演示，不用于产品放行。", 9, "cn", sub)
    txt(R, H - 37, f"{i} / 3", 10, "eb", navy, "r")


def title(y, t):
    txt(L, y, t, 23, "bold", navy)


def h(y, t):
    txt(L, y, t, 16, "bold", teal)


def body(y, s):
    txt(L, y, s, 11.4, "cn", ink, limit=R - L)


def fig():
    # Cross-section of the sampling fixture, dimension measured between centre lines.
    rect(L, 282, R - L, 208, "#F1F6F8")
    for y in [343, 447]:
        rect(79, y - 3, 434, 6, "#A3BBC6")
        for x in range(81, 508, 9):
            line(x, y + 2, x + 4, y - 2, "#DCE9EB", 0.8)
    for y in [368, 395, 422]:
        for a, b in [(87, 163), (261, 327), (434, 495)]:
            arrow(a, y, b, y, "#60B7B9", 7, 1.3)
    txt(124, 385, "气流方向", 9.6, "bold", teal, "c")
    for x, lab in [(209, "参比探头"), (383, "被测传感器")]:
        txt(x, 307, lab, 10, "bold", navy, "c")
        rect(x - 4, 316, 8, 10, sub)
        rect(x - 20, 325, 40, 14, navy)
        rect(x - 27, 338, 54, 6, teal)
    rect(202, 344, 14, 41, sub)
    rect(205, 344, 3, 41, "#98BAC7")
    rect(200, 384, 18, 23, navy)
    for y in [387, 391, 395, 399, 403]:
        line(203, y, 215, y, "#B2DEDF", 1)
    poly([(353, 344), (413, 344), (413, 379), (404, 413), (362, 413), (353, 379)], navy)
    rect(359, 350, 48, 22, "#36596B")
    for x in range(364, 405, 6):
        line(x, 355, x, 367, "#87AFBC", 1.5)
    rect(368, 381, 30, 24, teal)
    for x in range(372, 397, 6):
        line(x, 385, x, 401, "#B6EBE5", 2)
    for x in [209, 383]:
        c.setDash(3, 2)
        line(x, 396, x, 475, sub, 0.65)
        c.setDash()
        circle(x, 395, 4.1, white)
        circle(x, 395, 2.9, teal)
    arrow(255, 466, 209, 466, navy, 6, 0.75)
    arrow(337, 466, 383, 466, navy, 6, 0.75)
    txt(296, 470, "L = 20 ± 2 mm", 11, "eb", navy, "c")
    txt(
        X,
        513,
        "图 1   采样风道剖面与探头中心距（示意图，未按比例绘制）",
        10,
        "bold",
        sub,
        "c",
    )


def grid(y, data, rh):
    xx = [L, L + 59, L + 150, L + 344, R]
    hd = ["试验编号", "试验项目", "试验条件与方法", "验收判据"]
    last = y + 35 + len(data) * rh
    rect(L, y, R - L, 35, navy)
    for i, s in enumerate(hd):
        txt(xx[i] + (9 if i else 8), y + 21.8, s, 10.2, "bold", white)
    for i, row in enumerate(data):
        top = y + 35 + rh * i
        if i % 2 == 1:
            rect(L, top, R - L, rh, "#F2F7F8")
        for k, cell in enumerate(row):
            vals = cell.split("|")
            for n, ss in enumerate(vals):
                yy = top + rh / 2 + 3.6 + 17 * (n - (len(vals) - 1) / 2)
                txt(
                    xx[k] + 9,
                    yy,
                    ss,
                    10.5 if k else 11,
                    ["eb", "bold", "cn", "cn"][k],
                    [teal, navy, ink, ink][k],
                    limit=xx[k + 1] - xx[k] - 15,
                )
    for x in xx:
        line(x, y, x, last, edge, 0.5)
    for yy in [y] + [y + 35 + rh * i for i in range(len(data) + 1)]:
        line(L, yy, R, yy, edge, 0.5)


head(1)
title(111, "座舱温湿度传感器技术规范")
txt(
    L,
    142,
    "L12 平台    /    车身电子    /    样件验证版    /    2026-12-08",
    11,
    "cn",
    sub,
)
h(191, "1.  适用范围与布置")
body(222, "1.1  本规范适用于 L12 平台座舱空调系统的温湿度传感器，硬件 B3，软件 2.4.0。")
body(
    253, "1.2  台架测量时，参比探头与被测传感器的感测中心距应为 20 ± 2 mm，布置见图 1。"
)
fig()
h(572, "2.  测量与输出")
body(610, "2.1  传感器的温度测量范围应覆盖 -20 °C 至 60 °C。")
body(649, "2.2  在 25 °C 下，传感器的相对湿度测量范围应覆盖 10 %RH 至 90 %RH。")
body(688, "2.3  传感器应通过 LIN 总线在同一帧内输出温度、相对湿度和数据有效标志。")
body(727, "2.4  温度或湿度任一通道失效时，传感器应将数据有效标志置为 0。")
c.showPage()

head(2)
title(111, "3.  台架验证")
body(153, "3.1  每项试验应使用 3 件样件，逐件判定，任一样件超限即判该项不通过。")
body(
    185, "3.2  除表内另有规定外，试验电压应为 12.0 V，环境温度为 25 °C，湿度为 50 %RH。"
)
body(217, "3.3  T05 的响应时间从湿度切换开始，计至输出首次达到 55 %RH。")
txt(L, 265, "表 1   传感器台架试验与验收判据", 12, "bold", teal)
grid(
    282,
    [
        (
            "T01",
            "温度准确度",
            "分别在 -10 °C、25 °C、50 °C|稳定 10 min 后与参比值比较。",
            "各点的绝对误差|均应不大于 0.5 °C。",
        ),
        (
            "T02",
            "湿度准确度",
            "分别在 30、50、80 %RH|稳定 10 min 后与参比值比较。",
            "各点的绝对误差|均应不大于 3 %RH。",
        ),
        (
            "T03",
            "上电启动",
            "从电源接通开始计时，记录|首帧有效数据到达的时刻。",
            "首帧有效数据应在|500 ms 内到达。",
        ),
        (
            "T04",
            "报文周期",
            "在正常工作模式下，连续记录|100 个相邻数据帧间隔。",
            "各间隔应为 100 ± 5 ms。|维护模式见 4.1。",
        ),
        (
            "T05",
            "湿度阶跃响应",
            "将湿度从 30 %RH 切换至|70 %RH，按 3.3 计时。",
            "响应时间应不大于 8.0 s。",
        ),
    ],
    88,
)
c.showPage()

head(3)
txt(L, 97, "表 1   传感器台架试验与验收判据（续）", 12, "bold", teal)
grid(
    113,
    [
        (
            "T06",
            "休眠电流",
            "进入休眠模式 60 s 后，|连续记录电流 30 s。",
            "峰值电流应不大于 80 μA。",
        ),
        (
            "T07",
            "故障恢复",
            "断开湿度通道 2 s 后重新接通，|从接通时刻开始计时。",
            "数据有效标志应在|1.0 s 内恢复为 1。",
        ),
        (
            "T08",
            "电压适应性",
            "保持传感器正常工作，分别|施加 9 V 和 16 V，各 5 min。",
            "两档电压下均不应|出现复位或丢帧。",
        ),
    ],
    79,
)
h(437, "4.  维护模式例外")
rect(L, 463, R - L, 58, "#FFF3E8")
rect(L, 463, 3.2, 58, orange)
txt(
    L + 15,
    496,
    "4.1  仅在维护模式下，T04 的周期判据改为 500 ± 25 ms，仍应连续核对 100 个间隔。",
    11.1,
    "bold",
    orange,
    limit=R - L - 24,
)
body(561, "4.2  退出维护模式后，传感器应在 2 s 内恢复表 1 中 T04 规定的正常报文周期。")
h(628, "5.  验证交付物")
body(678, "5.1  供应方应提交逐件试验记录，列明样件编号、软硬件版本、实测值与判定。")
body(
    720,
    "5.2  供应方应随报告提交 T05 的原始时间序列，文件格式为 CSV，采样间隔不大于 50 ms。",
)
c.showPage()
c.save()
