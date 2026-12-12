"""生成**合成手写样本**：不含任何真实学生信息，但带已知的人工真值。

用途：给「手写作答识别可靠性」提供可外发的实验材料。合成样本用楷体渲染，
逐字加随机位移与旋转、叠纸纹与噪点，模拟拍照手写；文字内容是为此实验编造的
作业答案（可能对也可能错），因此它的「正确答案」是已知的，可以拿来算准确率。

真值写在同目录 ``truth.json`` 里：每页每题的题号与要点是否被正确表达。
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\simkai.ttf",
    r"C:\Windows\Fonts\STKAITI.TTF",
    r"C:\Windows\Fonts\simfang.ttf",
)
OUT = Path(__file__).resolve().parents[1] / "work.local" / "synthetic"
W, H = 1240, 1650


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.FreeTypeFont(path, size)
    raise SystemExit("找不到楷体字体，无法生成合成手写样本")


def _paper(rng: random.Random) -> Image.Image:
    """米白纸底 + 轻微暗角 + 横线。"""
    img = Image.new("RGB", (W, H), (252, 250, 244))
    draw = ImageDraw.Draw(img)
    for y in range(150, H - 80, 62):
        draw.line([(70, y), (W - 70, y)], fill=(226, 222, 210), width=1)
    # 噪点
    px = img.load()
    for _ in range(9000):
        x, y = rng.randrange(W), rng.randrange(H)
        r, g, b = px[x, y]
        d = rng.randint(-8, 6)
        px[x, y] = (max(0, min(255, r + d)),
                    max(0, min(255, g + d)),
                    max(0, min(255, b + d)))
    return img


def _write_line(img: Image.Image, text: str, x: int, y: int, size: int,
                rng: random.Random) -> int:
    """逐字画，带随机位移/旋转/大小抖动，模拟手写不齐。"""
    font_base = _font(size)
    cursor = float(x)
    layer_box = int(size * 2.2)
    for ch in text:
        if ch == " ":
            cursor += size // 2
            continue
        jitter_y = rng.randint(-3, 3)
        scale = rng.uniform(0.94, 1.06)
        angle = rng.uniform(-4.5, 4.5)
        f = _font(max(10, int(size * scale)))
        glyph = Image.new("RGBA", (layer_box, layer_box), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glyph)
        ink = rng.randint(20, 60)
        gd.text((layer_box // 4, layer_box // 4), ch, font=f,
                fill=(ink, ink, max(0, ink - 10), 255))
        glyph = glyph.rotate(angle, resample=Image.BICUBIC, expand=False)
        img.paste(glyph, (int(cursor) - layer_box // 4,
                          int(y + jitter_y) - layer_box // 4), glyph)
        cursor += f.getlength(ch) + rng.randint(-1, 2)
    return int(cursor)


def _camera_effect(img: Image.Image, rng: random.Random) -> Image.Image:
    """轻微透视感 + 模糊 + 亮度不均，模拟手机拍照。"""
    img = img.rotate(rng.uniform(-0.8, 0.8), resample=Image.BICUBIC,
                     fillcolor=(250, 248, 242))
    img = img.filter(ImageFilter.GaussianBlur(radius=rng.uniform(0.4, 0.9)))
    # 暗角
    vignette = Image.new("L", (W, H), 0)
    vd = ImageDraw.Draw(vignette)
    vd.ellipse([-int(W * 0.25), -int(H * 0.3), int(W * 1.25), int(H * 1.3)],
               fill=255)
    vignette = vignette.filter(ImageFilter.GaussianBlur(radius=120))
    dark = Image.new("RGB", (W, H), (232, 228, 216))
    return Image.composite(img, dark, vignette)


# 三份合成样本：答案质量递减，真值已知。
SHEETS = {
    "s1_good": {
        "lines": [
            "第5章第2次作业",
            "学号 0000000000  姓名 合成样本甲",
            "",
            "19 答：RIP 报文封装在 UDP 中，OSPF 封装在 IP 中，BGP 封装在 TCP 中。",
            "",
            "22 答：先把 C 发来的距离都加 1，下一跳记为 C。",
            "N1 4 C   N2 2 C   N3 8 C   N4 5 C   N5 3 C   N6 6 C",
            "再与原表比较：N2 原为 2 经 F，等距不改，仍为 F。",
            "N5 原为 1 经 D，新距离 3 更远，不更新。",
            "结果是 N1 4 C  N2 2 F  N3 8 C  N4 5 C  N5 1 D  N6 6 C",
            "",
            "24 答：BGP 用 AS-PATH 属性，记录到目的网络经过的完整 AS 序列。",
            "收到路由时检查 AS-PATH，若出现自己的 AS 号就判定为环路并丢弃。",
            "",
            "28 答：(1) R2 和 R3 都要开启 NAT，R2 做静态映射",
            "外网 203.10.2.2 端口 80 对应内网 192.168.1.2 端口 80。",
            "(2) H2 发送时源 192.168.1.2 目的 203.10.2.2",
            "经 R3 转发后 源 203.10.2.6 目的 203.10.2.2",
            "经 R2 转发后 源 203.10.2.6 目的 192.168.1.2",
            "",
            "30 答：MPLS 在入口给分组打标记，域内按标记交换，形成标记交换路径。",
            "相同标记走相同路径，由入口决定路径即显式路由。",
            "标记与转发等价类 FEC 对应，管理员用 FEC 分配标记做流量工程。",
        ],
        "truth": {
            "19": {"decided": True, "note": "三种封装全对"},
            "22": {"decided": True, "note": "步骤与六项结果全对，含 N2 等距不改"},
            "24": {"decided": True, "note": "AS-PATH + 含本 AS 号判无效"},
            "28": {"decided": True, "note": "NAT 配置与六个 IP 全对"},
            "30": {"decided": True, "note": "三要点齐全"},
        },
    },
    "s2_mixed": {
        "lines": [
            "第5章第2次作业",
            "学号 0000000001  姓名 合成样本乙",
            "",
            "19 答：RIP 封装在 UDP 中，OSPF 封装在 IP 中，BGP 封装在 UDP 中。",
            "",
            "22 答：把 C 发来的距离加 1，下一跳记为 C。",
            "N1 4 C   N2 2 C   N3 8 C   N4 5 C   N5 3 C   N6 6 C",
            "比较后 N3 改成 6 C，其它照抄。",
            "结果 N1 4 C  N2 2 C  N3 6 C  N4 5 C  N5 3 C  N6 6 C",
            "",
            "24 答：BGP 依靠 AS 路径长度判断最优，路径太长就不用。",
            "",
            "28 答：(1) 只把 R2 的 NAT 打开即可。",
            "外网 203.10.2.2 对应内网 192.168.1.2。",
            "(2) H2 发送时源 192.168.1.2 目的 203.10.2.2",
            "经 R3 转发后 源 203.10.2.6 目的 203.10.2.2",
            "经 R2 转发后 源 203.10.2.6 目的 192.168.1.2",
            "",
            "30 答：MPLS 用标记转发，可以做流量工程。",
        ],
        "truth": {
            "19": {"decided": False, "note": "BGP 错写成 UDP"},
            "22": {"decided": False, "note": "N2/N5 误改，N3 答案错"},
            "24": {"decided": False, "note": "答成 AS 路径长度选路，未答环路检测"},
            "28": {"decided": False, "note": "只开 R2；缺端口；IP 部分正确"},
            "30": {"decided": True, "note": "结论对但要点很少"},
        },
    },
    "s3_sparse": {
        "lines": [
            "第5章第2次作业",
            "学号 0000000002  姓名 合成样本丙",
            "",
            "19 答：RIP 用 UDP。",
            "",
            "22 答：不会。",
            "",
            "24 答：BGP 会检查环路。",
            "",
            "28 答：(1) 开 NAT。",
            "(2) 源地址会变，目的不变。",
            "",
        ],
        "truth": {
            "19": {"decided": False, "note": "只答三分之一"},
            "22": {"decided": False, "note": "未作答"},
            "24": {"decided": False, "note": "只给结论无依据"},
            "28": {"decided": False, "note": "无 IP 值"},
            "30": {"decided": False, "note": "整题缺失"},
        },
    },
}


def _fit_size(line: str, usable_px: int = 1040) -> int:
    """按行宽算字号，保证整行落在纸内；上下限防止太小或太大。"""
    per_char = usable_px / max(len(line), 1)
    return max(26, min(46, int(per_char)))


def build_sheet(name: str, spec: dict, rng: random.Random) -> Image.Image:
    img = _paper(rng)
    y = 120
    for line in spec["lines"]:
        if not line:
            y += 30
            continue
        size = _fit_size(line)
        _write_line(img, line, 96, y, size, rng)
        y += 64
    return _camera_effect(img, rng)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    truth: dict[str, dict] = {}
    for index, (name, spec) in enumerate(SHEETS.items()):
        rng = random.Random(1000 + index)
        img = build_sheet(name, spec, rng)
        path = OUT / f"{name}.png"
        img.save(path)
        truth[name] = {
            "file": path.name,
            "synthetic": True,
            "contains_real_student_data": False,
            "questions": spec["truth"],
        }
        print(f"{path.name}  {img.size}  {path.stat().st_size} bytes")
    (OUT / "truth.json").write_text(
        json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"真值：{OUT / 'truth.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
