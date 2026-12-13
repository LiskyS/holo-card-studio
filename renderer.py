from __future__ import annotations

import argparse
import io
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps


FRAMES = 48
WIDTH = 460
MIN_SCALE, MAX_SCALE = 50, 115
STYLES = {"auto", "solar", "silk", "cosmos"}
METALS = {"auto", "gold", "silver", "violet"}
GLOWS = {"auto", "pulse", "trail"}
TAU = 2 * np.pi
METAL_COLORS = {
    "gold": (1.0, .75, .39),
    "silver": (.69, .86, 1.0),
    "violet": (.91, .65, 1.0),
}


def smooth(low, high, values):
    t = np.clip((values - low) / (high - low), 0, 1)
    return t * t * (3 - 2 * t)


def blend_light(rgb, light):
    return rgb + (1 - rgb) * np.clip(light, 0, 1)


def unit(vector):
    return vector / np.linalg.norm(vector)


def rotation(x, y, z):
    sx, sy, sz = np.sin([x, y, z])
    cx, cy, cz = np.cos([x, y, z])
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return rz @ ry @ rx


def rainbow(phase):
    offsets = np.array([0, -TAU / 3, TAU / 3], np.float32)
    return .52 + .48 * np.cos(phase[..., None] + offsets)


def soft_spot(shape, x, y, radius, color, strength):
    if strength <= .005:
        return
    h, w = shape.shape[:2]
    reach = max(2, int(radius * 4))
    left, right = max(0, int(x) - reach), min(w, int(x) + reach + 1)
    top, bottom = max(0, int(y) - reach), min(h, int(y) + reach + 1)
    if left >= right or top >= bottom:
        return
    dy, dx = np.ogrid[top:bottom, left:right]
    gaussian = np.exp(-((dx - x) ** 2 + (dy - y) ** 2) / (2 * radius ** 2))
    region = shape[top:bottom, left:right]
    region[:] = blend_light(region, gaussian[..., None] * color * strength)


def star(canvas, x, y, size, strength, tint):
    if strength < .025:
        return
    h, w = canvas.shape[:2]
    reach = int(size * 2 + 2)
    left, right = max(0, int(x) - reach), min(w, int(x) + reach + 1)
    top, bottom = max(0, int(y) - reach), min(h, int(y) + reach + 1)
    yy, xx = np.ogrid[top:bottom, left:right]
    dx, dy = np.abs(xx - x), np.abs(yy - y)
    horiz = np.exp(-dx / (size * .32) - (dy / (.38 + .68 * np.exp(-dx / size))) ** 2)
    vert = np.exp(-dy / (size * .43) - (dx / (.38 + .68 * np.exp(-dy / size))) ** 2)
    core = np.exp(-(dx * dx + dy * dy) / (size * .50) ** 2)
    region = canvas[top:bottom, left:right]
    region[:] = blend_light(region, strength * (np.maximum(horiz, vert)[..., None] * tint
                                                + .25 * core[..., None] * tint))


class CardRenderer:
    def __init__(self, image, style="auto", metal="auto", glow="auto", *, scale=100):
        if not MIN_SCALE <= scale <= MAX_SCALE:
            raise ValueError(f"卡面大小必须在 {MIN_SCALE}% 到 {MAX_SCALE}% 之间")
        image = ImageOps.exif_transpose(image).convert("RGBA")
        original_width, original_height = image.size
        aspect = original_width / original_height
        card_width = min(324, 740 * aspect) * scale / 100
        card_height = card_width / aspect
        self.height = max(236, round(card_height + 120))
        oversample = 2
        w = max(2, round(card_width * oversample))
        h = max(2, round(card_height * oversample))
        rgba = np.asarray(image.resize((w, h), Image.Resampling.LANCZOS), np.float32) / 255
        self.rgb = rgba[..., :3].copy()
        self.original_alpha = rgba[..., 3:4].copy()
        self.card_width, self.card_height = card_width, card_height
        self.h, self.w = h, w
        ys, xs = np.indices((h, w), np.float32)
        self.u, self.v = xs / (w - 1), ys / (h - 1)
        self.x, self.y = self.u * 2 - 1, self.v * 2 - 1
        radius = max(1, min(w, h) * .060)
        dx = np.abs(xs + .5 - w / 2) - w / 2 + radius
        dy = np.abs(ys + .5 - h / 2) - h / 2 + radius
        distance = np.hypot(np.maximum(dx, 0), np.maximum(dy, 0))
        distance += np.minimum(np.maximum(dx, dy), 0) - radius
        self.alpha = smooth(-.8, .8, -distance)[..., None]
        edge_width = min(5.4, min(w, h) * .20)
        self.rim = 1 - smooth(edge_width * .27, edge_width, -distance)
        self.rim_x = cv2.Sobel(distance, cv2.CV_32F, 1, 0, scale=1 / 8)
        self.rim_y = cv2.Sobel(distance, cv2.CV_32F, 0, 1, scale=1 / 8)
        self.brush = (.5 + .3 * np.sin(ys * 2.72 + np.sin(xs * .06)) + .2 * np.cos(ys * 1.72))

        rgb_hsv = cv2.cvtColor(self.rgb, cv2.COLOR_RGB2HSV)
        sat, value = rgb_hsv[..., 1], rgb_hsv[..., 2]
        weight = (sat * .75 + .25) * (.2 + value) * rgba[..., 3]
        chroma = (self.rgb * weight[..., None]).sum(axis=(0, 1)) / max(weight.sum(), 1e-5)
        self.tint = np.clip(chroma / max(.30, float(chroma.max())), .20, 1)
        if weight.sum() < 1 or np.ptp(self.tint) < .12:
            self.tint = np.array([.53, .67, 1], np.float32)
        warm = chroma[0] > chroma[2] * 1.22
        cool = chroma[2] > chroma[0] * 1.22
        default_metal = "gold" if warm else "violet" if cool else "silver"
        self.metal = np.array(METAL_COLORS[default_metal if metal == "auto" else metal], np.float32)

        luma = cv2.cvtColor(self.rgb, cv2.COLOR_RGB2GRAY) * rgba[..., 3]
        blurred = cv2.GaussianBlur(luma, (0, 0), .75)
        self.gx = cv2.Sobel(blurred, cv2.CV_32F, 1, 0, scale=1 / 8)
        self.gy = cv2.Sobel(blurred, cv2.CV_32F, 0, 1, scale=1 / 8)
        edges = np.hypot(self.gx, self.gy)
        edge_amount = smooth(.013, .135, edges)
        structure = cv2.GaussianBlur(edge_amount, (0, 0), 3)
        border = 1 - smooth(.013, .17, np.minimum(1 - np.abs(self.x), 1 - np.abs(self.y)))
        shine = smooth(.53, .88, luma)
        self.gold_mask = np.clip(border * .56 + shine * (.48 + edge_amount * .48), 0, 1) * rgba[..., 3]
        detail = smooth(.065, .32, structure) * (.55 + .45 * sat)
        center = np.exp(-self.x ** 2 * 1.2 - self.y ** 2 * .77)
        self.subject = np.clip(smooth(.24, .76, luma) * .45 + detail * .6 + center * .15, 0, 1)
        self.dark = (1 - smooth(.14, .66, luma)) * (1 - .65 * self.subject)
        dark_share = float((luma < .36).mean())
        auto_style = "cosmos" if dark_share > .51 else "solar" if warm else "silk"
        self.style = auto_style if style == "auto" else style
        self.glow = glow
        self.stars = self.pick_stars(luma, edge_amount)

        rng = np.random.default_rng(64032)
        self.cosmos = np.zeros((h, w), np.float32)
        if self.style == "cosmos":
            for _ in range(max(45, round(w * h / 1450))):
                px, py = int(rng.integers(w)), int(rng.integers(h))
                cv2.circle(self.cosmos, (px, py), int(rng.choice([1, 1, 2, 4])),
                           float(rng.uniform(.12, .86)), -1)
            self.cosmos = cv2.GaussianBlur(self.cosmos, (0, 0), .85)
        self.particles = rng.random((64, 7))
        self.sy, self.sx = np.indices((self.height, WIDTH), np.float32)
        self.vignette = np.exp(-3.7 * ((self.sx / WIDTH - .5) ** 2
                                     + (self.sy / self.height - .46) ** 2))
        self.bg = np.array([.022, .026, .052], np.float32) + (
            .19 * self.tint + [.045, .051, .072]) * (.29 * self.vignette[..., None])
        self.source_quad = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
        self.corners = np.float64([[-card_width / 2, -card_height / 2, 0],
                                 [card_width / 2, -card_height / 2, 0],
                                 [card_width / 2, card_height / 2, 0],
                                 [-card_width / 2, card_height / 2, 0]])

    def pick_stars(self, luma, edges):
        score = (cv2.GaussianBlur(luma, (0, 0), 2) ** 1.8
                 * (.55 + .45 * cv2.GaussianBlur(edges, (0, 0), 1.7)))
        score *= .68 + .32 * np.exp(-self.x ** 2 - self.y ** 2)
        score *= (np.abs(self.x) < .94) & (np.abs(self.y) < .94)
        work = score.copy()
        anchors = []
        for _ in range(10):
            _, best, _, (px, py) = cv2.minMaxLoc(work)
            if best < .014:
                break
            anchors.append((px, py))
            x_distance = (self.u - self.u[py, px]) / .15
            y_distance = (self.v - self.v[py, px]) / .14
            work[x_distance ** 2 + y_distance ** 2 < 1] = 0
        if not anchors:
            anchors = [(int(self.w * u), int(self.h * v)) for u, v in ((.11, .17), (.82, .27), (.68, .84))]
        return anchors

    def project(self, matrix, cx, cy, depth=0):
        corners = self.corners.copy()
        corners[:, 2] = depth
        points = corners @ matrix.T
        focal = max(560, self.card_height * 1.55)
        perspective = focal / (focal - points[:, 2])
        return np.float32(points[:, :2] * perspective[:, None] + [cx, cy])

    def composite(self, scene, surface, alpha, quad):
        x, y, width, height = cv2.boundingRect(quad)
        left, top = max(0, x - 2), max(0, y - 2)
        right, bottom = min(WIDTH, x + width + 2), min(self.height, y + height + 2)
        transform = cv2.getPerspectiveTransform(self.source_quad, quad - np.float32([left, top]))
        packed = np.concatenate((surface * alpha, alpha), axis=2)
        warped = cv2.warpPerspective(packed, transform, (right - left, bottom - top))
        dst = scene[top:bottom, left:right]
        dst[:] = dst * (1 - warped[..., 3:]) + warped[..., :3]
        return cv2.getPerspectiveTransform(self.source_quad, quad)

    def particles_layer(self, scene, phase, front):
        group = self.particles[42:] if front else self.particles[:42]
        tint = .60 * self.tint + .25 * self.metal + .15
        for index, (a, b, c, d, e, f, g) in enumerate(group):
            angle = phase * (1 + index % 2) + TAU * c
            x = WIDTH * (.05 + .90 * a) + (7 + 19 * d) * np.cos(angle)
            y = self.height * (.055 + .89 * b) + (8 + 18 * e) * np.sin(angle)
            pulse = (.5 + .5 * np.cos(phase + TAU * f)) ** 3
            radius = (.48 + .94 * g) * (1.35 if front else 1)
            strength = (.08 + .52 * pulse) * (1 if front else .62)
            soft_spot(scene, x, y, radius * 2.45, tint, strength * .19)
            soft_spot(scene, x, y, radius, tint, strength)

    def shade(self, phase, pitch, yaw, light):
        x, y = self.x, self.y
        scan = .96 * np.sin(phase + .24)
        diagonal = .73 * x + .70 * y - scan
        beam = np.exp(-.5 * (diagonal / .104) ** 2)
        glass = .14 * beam + .065 * np.exp(-.5 * ((diagonal - .113) / .032) ** 2)
        glass += .042 * np.exp(-.5 * (diagonal / .31) ** 2)
        spot = np.exp(-((x - .64 * np.cos(phase + .5)) ** 2 / .69
                      + (y - .67 * np.sin(phase - .43)) ** 2 / .49))
        angle_phase = yaw * 10 - pitch * 9
        wave_a = 5.5 * x - 3.8 * y + 1.05 * np.sin(2.6 * y) + angle_phase
        wave_b = -4.7 * x - 6.2 * y + .90 * np.cos(3.4 * x) - angle_phase * .75
        color_a = rainbow(wave_a)
        color_b = rainbow(wave_b + 1)
        interference = .40 + .60 * (.5 + .5 * np.cos(wave_b - wave_a)) ** 2
        micro = (.5 + .5 * np.sin(103 * x - 119 * y + angle_phase)) ** 7
        if self.style == "solar":
            radial = np.arctan2(y + .13, x - .17)
            pattern = (.5 + .5 * np.cos(67 * radial + 3.8 * np.hypot(x - .17, y + .13))) ** 7
        elif self.style == "silk":
            pattern = (.5 + .5 * np.cos(37 * (y + .15 * np.sin(4.8 * x)) + 3.1 * x)) ** 7
        else:
            pattern = self.cosmos * (.55 + .45 * np.cos(wave_a + wave_b) ** 2)

        transparent_base = .028 + self.tint * .053
        base = self.rgb * self.original_alpha + transparent_base * (1 - self.original_alpha)
        surface = blend_light(base, self.dark[..., None] * (
            color_a * (.15 + .12 * interference[..., None]) +
            color_b * (.09 + .15 * spot[..., None])
            + (micro * .073 + pattern * .16)[..., None] * (color_a * .5 + .5)))
        surface = blend_light(surface, (glass + .105 * spot)[..., None] *
                              (1 - .32 * self.subject[..., None]) * [.88, .94, 1])
        metallic = self.gold_mask * (.075 + .45 * beam + .19 * spot + .04 * micro)
        surface = blend_light(surface, metallic[..., None] * self.metal)
        relief = (self.gx * light[0] + self.gy * light[1]) * (.43 + .54 * beam)
        surface = blend_light(surface, np.maximum(-relief, 0)[..., None] * self.metal * 1.46)
        surface *= 1 - np.minimum(.16, np.maximum(relief, 0))[..., None] * .77

        rim_reflection = np.clip(.35 + .69 * (self.rim_x * -light[0] + self.rim_y * -light[1])
                                 + .43 * beam + .20 * self.brush, .1, 1)
        rim_color = self.metal * rim_reflection[..., None] * .76 + color_b * .23
        rim_mix = self.rim[..., None] * .91
        surface = surface * (1 - rim_mix) + rim_color * rim_mix
        return np.asarray(surface, np.float32), beam, spot, rim_color

    def frame(self, index):
        phase = TAU * index / FRAMES
        yaw = np.deg2rad(17.5) * np.sin(phase)
        pitch = np.deg2rad(10.5) * np.cos(phase)
        roll = np.deg2rad(3.0) * np.sin(phase + .75)
        cx, cy = WIDTH / 2 + 6 * np.sin(phase - .28), self.height / 2 + 10 * np.cos(phase + .2)
        matrix = rotation(pitch, yaw, roll)
        light = unit(np.array([-.62 * np.cos(phase + .27) - yaw, -.51 * np.sin(phase + .2) + pitch, .68]))
        quad = self.project(matrix, cx, cy)

        glow = np.exp(-((self.sx - cx - 17 * np.sin(phase)) / 166) ** 2
                      - ((self.sy - cy + 15 * np.cos(phase)) / (self.card_height * .48 + 70)) ** 2)
        scene = self.bg.astype(np.float32, copy=True)
        scene += glow[..., None] * (.16 + .037 * np.cos(phase)) * self.tint
        shadow = np.zeros((self.height, WIDTH), np.float32)
        shadow_quad = (quad - [cx, cy]) * [.91, .92] + [cx - 53 * yaw + 12, cy - 66 * pitch + 30]
        cv2.fillConvexPoly(shadow, np.int32(shadow_quad * 16), 1.0, shift=4)
        shadow = cv2.GaussianBlur(shadow, (0, 0), 15)
        scene *= 1 - .69 * shadow[..., None]
        foot = np.exp(-((self.sx - cx + 56 * yaw) / (55 + self.card_width * .20)) ** 2
                      - ((self.sy - (cy + self.card_height * .48 + 29 - 62 * pitch)) / 12) ** 2)
        scene *= 1 - .60 * foot[..., None]
        self.particles_layer(scene, phase, front=False)

        face, beam, spot, rim = self.shade(phase, pitch, yaw, light)
        brush = self.brush[..., None] * .20 + .54
        for layer in range(8, 0, -1):
            shade = (.62 + .24 * np.cos(layer * 2.6)) * rim * brush
            shade += self.metal * (.080 + .028 * (8 - layer))
            back_quad = self.project(matrix, cx, cy, depth=-layer * 1.32)
            self.composite(scene, np.asarray(shade, np.float32), self.alpha, back_quad)
        transform = self.composite(scene, face, self.alpha, quad)
        points = cv2.perspectiveTransform(np.float32([self.stars]), transform)[0]
        tint = .66 + .34 * self.metal
        for number, ((px, py), (sx, sy)) in enumerate(zip(self.stars, points)):
            blink = (.5 + .5 * np.cos(phase * 2 + number * 2.25)) ** 8
            strength = float(.68 * beam[py, px] ** 1.7 * blink + .26 * spot[py, px] * blink)
            if number == 0:
                strength += .37 * beam[py, px] ** 1.7
                if self.glow == "pulse":
                    strength += .63 * (.5 + .5 * np.cos(phase + .6)) ** 10
            star(scene, sx, sy, (11.5 if number == 0 else 7.0) * (.57 + .6 * strength),
                 strength, tint)
        if self.glow == "trail":
            positions = np.float32([[(.5 + .39 * np.cos(phase - n * .067)) * (self.w - 1),
                                     (.5 + .37 * np.sin(phase - n * .067)) * (self.h - 1)]
                                    for n in range(23)])
            for number, (sx, sy) in enumerate(cv2.perspectiveTransform(positions[None], transform)[0]):
                soft_spot(scene, sx, sy, 1.45 - .042 * number, tint, .61 * (1 - number / 23) ** 2)
        self.particles_layer(scene, phase, front=True)
        return Image.fromarray(np.uint8(np.clip(scene * 255 + .5, 0, 255)))


def render_gif(image, output, style="auto", metal="auto", glow="auto", *, scale=100, progress=None):
    if style not in STYLES or metal not in METALS or glow not in GLOWS:
        raise ValueError("无效的渲染选项")
    report = progress if progress is not None else lambda percent, message: None
    report(4, "正在准备卡面与光效")
    renderer = CardRenderer(image, style, metal, glow, scale=scale)
    frames = []
    for index in range(FRAMES):
        frames.append(renderer.frame(index))
        count = index + 1
        report(4 + 76 * count // FRAMES, f"正在渲染第 {count} / {FRAMES} 帧")
    report(81, "正在计算 GIF 调色板")
    samples = [np.asarray(frame.resize((184, max(1, renderer.height * 184 // WIDTH)),
                                      Image.Resampling.BOX)) for frame in frames[::3]]
    palette = Image.fromarray(np.concatenate(samples)).quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    indexed = []
    for count, frame in enumerate(frames, start=1):
        indexed.append(frame.quantize(palette=palette, dither=Image.Dither.FLOYDSTEINBERG))
        if count % 4 == 0:
            report(82 + 15 * count // FRAMES, f"正在处理 GIF 色彩 {count} / {FRAMES} 帧")
    elapsed = [round(index * 100 / 22) * 10 for index in range(FRAMES + 1)]
    durations = [end - start for start, end in zip(elapsed, elapsed[1:])]
    report(98, "正在写入 GIF 文件")
    indexed[0].save(output, format="GIF", save_all=True, append_images=indexed[1:], duration=durations,
                    loop=0, optimize=False, disposal=1)


def read_image(data):
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 32_000_000:
            raise ValueError("图片像素数超过 3200 万")
        return ImageOps.exif_transpose(image).convert("RGBA")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="把原图渲染为循环全息闪卡 GIF")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--style", choices=sorted(STYLES), default="auto")
    parser.add_argument("--metal", choices=sorted(METALS), default="auto")
    parser.add_argument("--glow", choices=sorted(GLOWS), default="auto")
    parser.add_argument("--scale", type=int, default=100, metavar="百分比",
                        help=f"正面卡片在画布中的大小，{MIN_SCALE} 到 {MAX_SCALE}，默认 100")
    args = parser.parse_args()
    render_gif(read_image(args.input.read_bytes()), args.output, args.style, args.metal, args.glow, scale=args.scale)
