#!/usr/bin/env python3
"""
Pure Environment Ambience Generator (ZERO music, ZERO chords — pure environmental soundscapes).

Generates 15 stereo 44.1 kHz seamlessly loopable 20-second environmental beds into
`raw_sounds/Ambient/env_*.wav` using physical DSP synthesis (pink/brown filtered noise,
resonant formants, Poisson rain/crackle/bubble events, organic stereo wind gusts,
crickets, distant frogs, distant owls, ocean surf, traffic pass-bys, room tone).

Zero external Python dependencies (pure stdlib math/random/array/wave).
"""

from __future__ import annotations

import array
import math
import random
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "raw_sounds" / "Ambient"

SR = 44100
DUR = 20.0
N = int(SR * DUR)

ENV_TITLES_RU: dict[str, str] = {
    "env_01_city_traffic": "Шум города (далёкий трафик и воздух)",
    "env_02_creepy_forest": "Шум леса (ветер в кронах, скрип, далёкая сова)",
    "env_03_swamp_night": "Шум болота (ночной воздух, лягушки, вода)",
    "env_04_underwater": "Под водой (глубокий гул и пузырьки)",
    "env_05_ocean_waves": "Прибой океана (мягкие волны)",
    "env_06_winter_blizzard": "Зимняя метель (порывы холодного ветра)",
    "env_07_campfire_crackle": "Костёр (ровное горение и треск углей)",
    "env_08_rain_window": "Дождь за окном (капли и ровный шум дождя)",
    "env_09_spooky_hollow_wind": "Сквозняк / жуткий ветер в старом доме",
    "env_10_scifi_lab_hum": "Гул лаборатории / вентиляция / ретро-техника",
    "env_11_summer_crickets": "Летняя ночь (сверчки и тёплый ветерок)",
    "env_12_volcano_rumble": "Вулкан / подземный рокот и шипение",
    "env_13_desert_wind": "Пустыня (сухой широкий ветер)",
    "env_14_studio_room_tone": "Студия аниматора (тихий уютный room-tone)",
    "env_15_distant_storm": "Далёкая гроза (дождь и глухие раскаты грома)",
}


# --- Fast DSP building blocks ---

class PinkNoise:
    """Paul Kellet's refined 7-stage pink noise generator."""

    def __init__(self, rng: random.Random):
        self.rng = rng
        self.b0 = self.b1 = self.b2 = self.b3 = self.b4 = self.b5 = self.b6 = 0.0

    def next(self) -> float:
        w = self.rng.uniform(-1.0, 1.0)
        self.b0 = 0.99886 * self.b0 + w * 0.0555179
        self.b1 = 0.99332 * self.b1 + w * 0.0750759
        self.b2 = 0.96900 * self.b2 + w * 0.1538520
        self.b3 = 0.86650 * self.b3 + w * 0.3104856
        self.b4 = 0.55000 * self.b4 + w * 0.5329522
        self.b5 = -0.7616 * self.b5 - w * 0.0168980
        out = self.b0 + self.b1 + self.b2 + self.b3 + self.b4 + self.b5 + self.b6 + w * 0.5362
        self.b6 = w * 0.115926
        return out * 0.11


class OnePoleLP:
    def __init__(self, cutoff_hz: float):
        self.set_cutoff(cutoff_hz)
        self.y = 0.0

    def set_cutoff(self, cutoff_hz: float) -> None:
        fc = max(10.0, min(SR * 0.45, cutoff_hz))
        self.a = 1.0 - math.exp(-2.0 * math.pi * fc / SR)

    def process(self, x: float) -> float:
        self.y += self.a * (x - self.y)
        return self.y


class OnePoleHP:
    def __init__(self, cutoff_hz: float):
        self.lp = OnePoleLP(cutoff_hz)

    def process(self, x: float) -> float:
        return x - self.lp.process(x)


class BiquadBP:
    """Constant-skirt bandpass filter for wind gusts, whistling drafts, and formants."""

    def __init__(self, freq_hz: float, q: float = 2.0):
        self.x1 = self.x2 = self.y1 = self.y2 = 0.0
        self.b0 = self.b1 = self.b2 = self.a1 = self.a2 = 0.0
        self.set_params(freq_hz, q)

    def set_params(self, freq_hz: float, q: float) -> None:
        fc = max(30.0, min(SR * 0.44, freq_hz))
        w0 = 2.0 * math.pi * fc / SR
        alpha = math.sin(w0) / (2.0 * max(0.3, q))
        cosw = math.cos(w0)
        a0 = 1.0 + alpha
        self.b0 = alpha / a0
        self.b1 = 0.0
        self.b2 = -alpha / a0
        self.a1 = (-2.0 * cosw) / a0
        self.a2 = (1.0 - alpha) / a0

    def process(self, x: float) -> float:
        y = self.b0 * x + self.b1 * self.x1 + self.b2 * self.x2 - self.a1 * self.y1 - self.a2 * self.y2
        self.x2, self.x1 = self.x1, x
        self.y2, self.y1 = self.y1, y
        return y


def make_loopable_and_normalize(left: list[float], right: list[float], target_rms_db: float = -18.0) -> bytes:
    """Crossfade ends (1.2s wrap) for seamless looping and normalize cleanly to target RMS."""
    xf = int(SR * 1.2)
    out_n = len(left) - xf
    ol = [0.0] * out_n
    or_ = [0.0] * out_n
    for i in range(out_n):
        if i < xf:
            t = i / float(xf)
            # Equal-power crossfade
            g_in = math.sin(t * math.pi * 0.5)
            g_out = math.cos(t * math.pi * 0.5)
            ol[i] = left[i] * g_in + left[out_n + i] * g_out
            or_[i] = right[i] * g_in + right[out_n + i] * g_out
        else:
            ol[i] = left[i]
            or_[i] = right[i]

    # DC block & RMS normalize
    mean_l = sum(ol) / out_n
    mean_r = sum(or_) / out_n
    sq = 0.0
    for i in range(out_n):
        ol[i] -= mean_l
        or_[i] -= mean_r
        sq += ol[i] * ol[i] + or_[i] * or_[i]
    rms = math.sqrt(sq / (2.0 * out_n)) or 1e-6
    target_rms = 10.0 ** (target_rms_db / 20.0)
    gain = target_rms / rms

    # Soft peak safety ceiling (-1.5 dBFS)
    peak = max(max(abs(x) for x in ol), max(abs(x) for x in or_)) * gain
    max_amp = 10.0 ** (-1.5 / 20.0)
    if peak > max_amp:
        gain *= max_amp / peak

    pcm = array.array("h", [0] * (out_n * 2))
    for i in range(out_n):
        lv = max(-32768, min(32767, int(round(ol[i] * gain * 32767.0))))
        rv = max(-32768, min(32767, int(round(or_[i] * gain * 32767.0))))
        pcm[2 * i] = lv
        pcm[2 * i + 1] = rv
    return pcm.tobytes()


def add_event(buf_l: list[float], buf_r: list[float], start_idx: int, sig: list[float], pan: float, gain: float) -> None:
    """Mix a mono event into stereo buffers at pan in [-1..1]."""
    gl = gain * math.cos((pan + 1.0) * math.pi * 0.25)
    gr = gain * math.sin((pan + 1.0) * math.pi * 0.25)
    n = len(buf_l)
    for k, v in enumerate(sig):
        idx = start_idx + k
        if idx >= n:
            break
        buf_l[idx] += v * gl
        buf_r[idx] += v * gr


# --- Organic event synthesizers ---

def synth_bubble(rng: random.Random) -> list[float]:
    dur = rng.uniform(0.045, 0.14)
    m = int(SR * dur)
    f0 = rng.uniform(220.0, 580.0)
    f1 = f0 * rng.uniform(1.65, 2.8)
    phase = 0.0
    out = [0.0] * m
    for i in range(m):
        u = i / float(m)
        freq = f0 + (f1 - f0) * (u * u)
        phase += 2.0 * math.pi * freq / SR
        env = math.sin(math.pi * u) ** 1.4
        out[i] = math.sin(phase) * env
    return out


def synth_crackle(rng: random.Random) -> list[float]:
    dur = rng.uniform(0.008, 0.028)
    m = int(SR * dur)
    bp = BiquadBP(rng.uniform(2200.0, 6200.0), q=1.5)
    out = [0.0] * m
    for i in range(m):
        u = i / float(m)
        env = math.exp(-u * rng.uniform(5.0, 9.0))
        out[i] = bp.process(rng.uniform(-1.0, 1.0)) * env
    return out


def synth_frog_croak(rng: random.Random) -> list[float]:
    dur = rng.uniform(0.18, 0.36)
    m = int(SR * dur)
    base_f = rng.uniform(140.0, 260.0)
    pulse_rate = rng.uniform(26.0, 44.0)
    bp = BiquadBP(rng.uniform(420.0, 950.0), q=3.5)
    out = [0.0] * m
    for i in range(m):
        t = i / float(SR)
        u = i / float(m)
        env = math.sin(math.pi * u) ** 1.2
        mod = 0.5 + 0.5 * math.sin(2.0 * math.pi * pulse_rate * t)
        # Rich saw-like nasal vocal waveform
        f = base_f * (1.0 - 0.18 * u)
        saw = (t * f) % 1.0 * 2.0 - 1.0
        out[i] = bp.process(saw) * env * (0.35 + 0.65 * mod)
    return out


def synth_distant_owl(rng: random.Random) -> list[float]:
    # Soft 2-syllable distant owl hoot ("hoo... hoooo")
    dur = 1.15
    m = int(SR * dur)
    f0 = rng.uniform(350.0, 440.0)
    lp = OnePoleLP(750.0)
    phase = 0.0
    out = [0.0] * m
    for i in range(m):
        t = i / float(SR)
        env = 0.0
        freq = f0
        if 0.0 <= t <= 0.24:
            u = t / 0.24
            env = math.sin(math.pi * u) * 0.7
            freq = f0 * (1.02 - 0.05 * u)
        elif 0.38 <= t <= 1.05:
            u = (t - 0.38) / 0.67
            env = math.sin(math.pi * u) ** 1.3
            freq = f0 * (0.98 - 0.08 * u)
        phase += 2.0 * math.pi * freq / SR
        sig = (math.sin(phase) + 0.18 * math.sin(phase * 2.0) + rng.uniform(-0.08, 0.08)) * env
        out[i] = lp.process(sig)
    return out


def synth_thunder_rumble(rng: random.Random) -> list[float]:
    dur = rng.uniform(3.2, 5.2)
    m = int(SR * dur)
    pn = PinkNoise(rng)
    lp = OnePoleLP(130.0)
    out = [0.0] * m
    for i in range(m):
        u = i / float(m)
        env = (u ** 0.4) * math.exp(-u * 3.1) * (0.75 + 0.25 * math.sin(u * 18.0))
        out[i] = lp.process(pn.next()) * env * 2.5
    return out


# --- 15 Environment Ambience Generators ---

def gen_city_traffic(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(420.0), OnePoleLP(440.0)
    hpl, hpr = OnePoleHP(45.0), OnePoleHP(45.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        swell = 0.85 + 0.15 * math.sin(2 * math.pi * 0.11 * t)
        bl[i] = hpl.process(lpl.process(pnl.next())) * swell
        br[i] = hpr.process(lpr.process(pnr.next())) * swell
    # Distant passing cars (soft stereo pan whoosh)
    for _ in range(7):
        start = rng.randint(0, n - int(SR * 4))
        dur = rng.uniform(2.2, 3.8)
        m = int(SR * dur)
        pn = PinkNoise(rng)
        bp = BiquadBP(rng.uniform(220.0, 480.0), q=1.1)
        direction = rng.choice([-1.0, 1.0])
        for k in range(m):
            u = k / float(m)
            env = (math.sin(math.pi * u) ** 2.0) * 0.45
            pan = direction * (2.0 * u - 1.0) * 0.75
            s = bp.process(pn.next()) * env
            gl = math.cos((pan + 1.0) * math.pi * 0.25)
            gr = math.sin((pan + 1.0) * math.pi * 0.25)
            bl[start + k] += s * gl
            br[start + k] += s * gr
    return bl, br


def gen_creepy_forest(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    bpl, bpr = BiquadBP(480.0, 1.4), BiquadBP(520.0, 1.4)
    lpl, lpr = OnePoleLP(180.0), OnePoleLP(180.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        if i % 256 == 0:
            gust = 0.5 + 0.5 * math.sin(2 * math.pi * 0.14 * t + 0.4 * math.sin(2 * math.pi * 0.05 * t))
            bpl.set_params(320.0 + 520.0 * gust, 1.5)
            bpr.set_params(350.0 + 490.0 * gust, 1.5)
        gust_amp = 0.5 + 0.5 * math.sin(2 * math.pi * 0.14 * t)
        nl, nr = pnl.next(), pnr.next()
        bl[i] = bpl.process(nl) * (0.45 + 0.55 * gust_amp) + lpl.process(nl) * 0.55
        br[i] = bpr.process(nr) * (0.45 + 0.55 * gust_amp) + lpr.process(nr) * 0.55
    # 2 distant soft owl hoots
    for pos_sec in (4.5, 13.8):
        add_event(bl, br, int(pos_sec * SR), synth_distant_owl(rng), pan=rng.uniform(-0.6, 0.6), gain=0.14)
    # Faint dry twig / wood creaks
    for _ in range(14):
        add_event(bl, br, rng.randint(0, n - SR), synth_crackle(rng), pan=rng.uniform(-0.8, 0.8), gain=rng.uniform(0.04, 0.11))
    return bl, br


def gen_swamp_night(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(290.0), OnePoleLP(310.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        # Distant insect haze (soft amplitude-modulated 3.9kHz shimmer)
        crk = math.sin(2 * math.pi * 3950.0 * t) * (0.5 + 0.5 * math.sin(2 * math.pi * 16.0 * t)) * (0.5 + 0.5 * math.sin(2 * math.pi * 0.8 * t))
        bl[i] = lpl.process(pnl.next()) * 0.75 + crk * 0.014
        br[i] = lpr.process(pnr.next()) * 0.75 + crk * 0.012
    # Distant frog croaks
    for _ in range(11):
        add_event(bl, br, rng.randint(SR // 2, n - SR), synth_frog_croak(rng), pan=rng.uniform(-0.85, 0.85), gain=rng.uniform(0.10, 0.24))
    # Subtle water plops / swamp bubbles
    for _ in range(18):
        add_event(bl, br, rng.randint(0, n - SR), synth_bubble(rng), pan=rng.uniform(-0.8, 0.8), gain=rng.uniform(0.05, 0.14))
    return bl, br


def gen_underwater(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(210.0), OnePoleLP(220.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        if i % 256 == 0:
            fc = 140.0 + 130.0 * (0.5 + 0.5 * math.sin(2 * math.pi * 0.16 * t))
            lpl.set_cutoff(fc)
            lpr.set_cutoff(fc + 12.0)
        bl[i] = lpl.process(pnl.next())
        br[i] = lpr.process(pnr.next())
    # Underwater bubble clusters
    for _ in range(42):
        add_event(bl, br, rng.randint(0, n - SR // 2), synth_bubble(rng), pan=rng.uniform(-0.85, 0.85), gain=rng.uniform(0.04, 0.18))
    return bl, br


def gen_ocean_waves(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(800.0), OnePoleLP(820.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        # 2 overlapping surf cycles (~6.5s and ~9.5s)
        w1 = 0.5 + 0.5 * math.sin(2 * math.pi * 0.15 * t)
        w2 = 0.5 + 0.5 * math.sin(2 * math.pi * 0.105 * t + 1.7)
        swell = 0.28 + 0.72 * ((0.65 * w1 + 0.35 * w2) ** 1.6)
        if i % 256 == 0:
            fc = 260.0 + 1700.0 * swell
            lpl.set_cutoff(fc)
            lpr.set_cutoff(fc * 1.05)
        bl[i] = lpl.process(pnl.next()) * swell
        br[i] = lpr.process(pnr.next()) * swell
    return bl, br


def gen_winter_blizzard(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    bp1l, bp1r = BiquadBP(500.0, 4.5), BiquadBP(540.0, 4.5)
    bp2l, bp2r = BiquadBP(1200.0, 2.2), BiquadBP(1150.0, 2.2)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        g1 = 0.5 + 0.5 * math.sin(2 * math.pi * 0.18 * t + 0.7 * math.sin(2 * math.pi * 0.07 * t))
        g2 = 0.5 + 0.5 * math.sin(2 * math.pi * 0.12 * t + 2.1)
        if i % 128 == 0:
            bp1l.set_params(340.0 + 580.0 * g1, 5.0)
            bp1r.set_params(360.0 + 540.0 * g2, 5.0)
            bp2l.set_params(900.0 + 1300.0 * g1, 1.8)
            bp2r.set_params(850.0 + 1250.0 * g2, 1.8)
        nl, nr = pnl.next(), pnr.next()
        bl[i] = bp1l.process(nl) * (0.5 + 0.7 * g1) + bp2l.process(nl) * 0.45
        br[i] = bp1r.process(nr) * (0.5 + 0.7 * g2) + bp2r.process(nr) * 0.45
    return bl, br


def gen_campfire_crackle(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(260.0), OnePoleLP(270.0)
    hpl, hpr = OnePoleHP(55.0), OnePoleHP(55.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        flicker = 0.78 + 0.22 * math.sin(2 * math.pi * 1.9 * t + math.sin(2 * math.pi * 0.6 * t))
        bl[i] = hpl.process(lpl.process(pnl.next())) * flicker
        br[i] = hpr.process(lpr.process(pnr.next())) * flicker
    # Warm natural ember crackles & pops
    for _ in range(110):
        add_event(bl, br, rng.randint(0, n - SR // 4), synth_crackle(rng), pan=rng.uniform(-0.55, 0.55), gain=rng.uniform(0.12, 0.55))
    return bl, br


def gen_rain_window(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(2600.0), OnePoleLP(2750.0)
    hpl, hpr = OnePoleHP(180.0), OnePoleHP(180.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        mod = 0.92 + 0.08 * math.sin(2 * math.pi * 0.13 * t)
        bl[i] = hpl.process(lpl.process(pnl.next())) * mod
        br[i] = hpr.process(lpr.process(pnr.next())) * mod
    # Delicate individual raindrop patters on glass
    for _ in range(160):
        add_event(bl, br, rng.randint(0, n - SR // 4), synth_crackle(rng), pan=rng.uniform(-0.85, 0.85), gain=rng.uniform(0.04, 0.16))
    return bl, br


def gen_spooky_hollow_wind(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    bp1l, bp1r = BiquadBP(260.0, 8.5), BiquadBP(280.0, 8.5)
    bp2l, bp2r = BiquadBP(410.0, 9.5), BiquadBP(390.0, 9.5)
    lpl, lpr = OnePoleLP(120.0), OnePoleLP(120.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        w1 = 0.5 + 0.5 * math.sin(2 * math.pi * 0.11 * t)
        w2 = 0.5 + 0.5 * math.sin(2 * math.pi * 0.085 * t + 1.4)
        if i % 128 == 0:
            bp1l.set_params(210.0 + 180.0 * w1, 9.0)
            bp1r.set_params(225.0 + 165.0 * w2, 9.0)
            bp2l.set_params(380.0 + 240.0 * w2, 10.0)
            bp2r.set_params(360.0 + 220.0 * w1, 10.0)
        nl, nr = pnl.next(), pnr.next()
        bl[i] = bp1l.process(nl) * 0.7 + bp2l.process(nl) * 0.35 + lpl.process(nl) * 0.5
        br[i] = bp1r.process(nr) * 0.7 + bp2r.process(nr) * 0.35 + lpr.process(nr) * 0.5
    return bl, br


def gen_scifi_lab_hum(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(340.0), OnePoleLP(360.0)
    hpl, hpr = OnePoleHP(40.0), OnePoleHP(40.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        # Subtle ventilation air + gentle transformer 60Hz/120Hz/180Hz room hum
        hum = 0.045 * math.sin(2 * math.pi * 60.0 * t) + 0.028 * math.sin(2 * math.pi * 120.0 * t + 0.3) + 0.012 * math.sin(2 * math.pi * 180.0 * t)
        vent_mod = 0.9 + 0.1 * math.sin(2 * math.pi * 0.25 * t)
        bl[i] = hpl.process(lpl.process(pnl.next())) * vent_mod + hum
        br[i] = hpr.process(lpr.process(pnr.next())) * vent_mod + hum * 0.95
    return bl, br


def gen_summer_crickets(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(350.0), OnePoleLP(360.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        # 3 natural unsynced cricket voices around 4.1–4.7 kHz
        c1_env = max(0.0, math.sin(2 * math.pi * 1.15 * t)) ** 3.0 * (0.5 + 0.5 * math.sin(2 * math.pi * 34.0 * t))
        c2_env = max(0.0, math.sin(2 * math.pi * 0.85 * t + 1.9)) ** 3.0 * (0.5 + 0.5 * math.sin(2 * math.pi * 29.0 * t))
        c3_env = max(0.0, math.sin(2 * math.pi * 1.45 * t + 3.4)) ** 4.0 * (0.5 + 0.5 * math.sin(2 * math.pi * 38.0 * t))
        c1 = math.sin(2 * math.pi * 4250.0 * t) * c1_env * 0.055
        c2 = math.sin(2 * math.pi * 4580.0 * t) * c2_env * 0.045
        c3 = math.sin(2 * math.pi * 3980.0 * t) * c3_env * 0.032
        air_l = lpl.process(pnl.next()) * 0.35
        air_r = lpr.process(pnr.next()) * 0.35
        bl[i] = air_l + c1 * 0.8 + c2 * 0.3 + c3 * 0.5
        br[i] = air_r + c1 * 0.3 + c2 * 0.8 + c3 * 0.5
    return bl, br


def gen_volcano_rumble(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(115.0), OnePoleLP(125.0)
    hpl, hpr = OnePoleHP(1600.0), OnePoleHP(1600.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        quake = 0.65 + 0.35 * math.sin(2 * math.pi * 0.22 * t + 0.8 * math.sin(2 * math.pi * 0.09 * t))
        nl, nr = pnl.next(), pnr.next()
        # Deep tectonic rumble + subtle hot steam hiss
        bl[i] = lpl.process(nl) * quake * 1.3 + hpl.process(nl) * 0.05
        br[i] = lpr.process(nr) * quake * 1.3 + hpr.process(nr) * 0.05
    return bl, br


def gen_desert_wind(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    bpl, bpr = BiquadBP(620.0, 1.3), BiquadBP(660.0, 1.3)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / float(SR)
        g = 0.5 + 0.5 * math.sin(2 * math.pi * 0.13 * t + 0.6 * math.sin(2 * math.pi * 0.05 * t))
        if i % 256 == 0:
            bpl.set_params(380.0 + 680.0 * g, 1.2)
            bpr.set_params(410.0 + 640.0 * g, 1.2)
        bl[i] = bpl.process(pnl.next()) * (0.45 + 0.55 * g)
        br[i] = bpr.process(pnr.next()) * (0.45 + 0.55 * g)
    return bl, br


def gen_studio_room_tone(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    pnl, pnr = PinkNoise(rng), PinkNoise(rng)
    lpl, lpr = OnePoleLP(900.0), OnePoleLP(950.0)
    hpl, hpr = OnePoleHP(80.0), OnePoleHP(80.0)
    bl, br = [0.0] * n, [0.0] * n
    for i in range(n):
        bl[i] = hpl.process(lpl.process(pnl.next()))
        br[i] = hpr.process(lpr.process(pnr.next()))
    # Ultra-subtle warm vinyl/film dust specs
    for _ in range(32):
        add_event(bl, br, rng.randint(0, n - SR // 4), synth_crackle(rng), pan=rng.uniform(-0.7, 0.7), gain=rng.uniform(0.03, 0.09))
    return bl, br


def gen_distant_storm(rng: random.Random, n: int) -> tuple[list[float], list[float]]:
    bl, br = gen_rain_window(rng, n)
    for pos_sec in (2.5, 9.8, 15.2):
        add_event(bl, br, int(pos_sec * SR), synth_thunder_rumble(rng), pan=rng.uniform(-0.5, 0.5), gain=0.95)
    return bl, br


GENERATORS: list[tuple[str, Callable[[random.Random, int], tuple[list[float], list[float]]]]] = [
    ("env_01_city_traffic", gen_city_traffic),
    ("env_02_creepy_forest", gen_creepy_forest),
    ("env_03_swamp_night", gen_swamp_night),
    ("env_04_underwater", gen_underwater),
    ("env_05_ocean_waves", gen_ocean_waves),
    ("env_06_winter_blizzard", gen_winter_blizzard),
    ("env_07_campfire_crackle", gen_campfire_crackle),
    ("env_08_rain_window", gen_rain_window),
    ("env_09_spooky_hollow_wind", gen_spooky_hollow_wind),
    ("env_10_scifi_lab_hum", gen_scifi_lab_hum),
    ("env_11_summer_crickets", gen_summer_crickets),
    ("env_12_volcano_rumble", gen_volcano_rumble),
    ("env_13_desert_wind", gen_desert_wind),
    ("env_14_studio_room_tone", gen_studio_room_tone),
    ("env_15_distant_storm", gen_distant_storm),
]


def _build_one(idx: int, name: str, fn: Callable[[random.Random, int], tuple[list[float], list[float]]]) -> str:
    rng = random.Random(202700 + idx * 137)
    raw_n = N + int(SR * 1.2)
    bl, br = fn(rng, raw_n)
    pcm_bytes = make_loopable_and_normalize(bl, br, target_rms_db=-18.0)
    out_wav = OUT_DIR / f"{name}.wav"
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm_bytes)
    return f"{name}.wav ({out_wav.stat().st_size / 1024:.0f} KB, {DUR:.0f}s stereo loop)"


def main() -> int:
    print(f"Synthesizing {len(GENERATORS)} pure environment ambience loops into {OUT_DIR} ...")
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(_build_one, idx, name, fn) for idx, (name, fn) in enumerate(GENERATORS, start=1)]
        for f in futs:
            print("  [OK]", f.result())
    print("Done! All 15 pure environment beds ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
