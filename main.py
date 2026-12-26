# -*- coding: utf-8 -*-
"""
口播录音转文字工具
====================================
功能：
  1. 录制声音：麦克风口播 或 电脑内部声音（系统正在播放的声音）
  2. 自动转文字：本地离线语音识别（faster-whisper），音频数据不出电脑
  3. 自动保存：WAV 音频 + TXT 文稿（带时间戳段落与全文）+ SRT 字幕
输出目录默认按「录音文稿/YYYY-MM-DD/」组织，一天一个文件夹。

用法：
  直接运行本文件，或双击「启动工具.bat」
"""

import os
import json
import queue
import wave
import threading
import time
import datetime

import numpy as np

try:
    import sounddevice as sd
    import scipy.signal
except ImportError:
    sd = None
    scipy = None

try:
    import pyaudiowpatch as _pyaudio
except ImportError:
    _pyaudio = None

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
MODEL_DIR = os.path.join(APP_DIR, "models")
DEFAULT_OUTPUT_DIR = os.path.join(APP_DIR, "录音文稿")

# 语音模型下载走国内镜像（仅首次使用时下载一次模型）
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

DEFAULT_CONFIG = {
    "output_dir": DEFAULT_OUTPUT_DIR,
    "engine": "sherpa",       # sherpa=sherpa-onnx（快，推荐）  whisper=faster-whisper（备选）
    "language": "zh",
    "source": "mic",          # mic=麦克风口播  loopback=电脑内部声音
    "input_device": None,     # 麦克风设备索引
    "output_device": None,    # 电脑内部声音对应的播放设备索引
    "auto_transcribe": True,
}

# 识别引擎
ENGINES = [("sherpa-onnx（推荐·快）", "sherpa"),
           ("faster-whisper（备选）", "whisper")]
LANGUAGES = [("中文", "zh"), ("自动检测", "auto"), ("英文", "en")]

# 模型目录
SHERPA_MODEL_DIR = os.path.join(MODEL_DIR, "sherpa-paraformer-zh-small")
SHERPA_PUNCT_DIR = os.path.join(MODEL_DIR, "sherpa-punct-ct")
WHISPER_MODEL_DIR = os.path.join(MODEL_DIR, "faster-whisper-small")

TARGET_SR = 16000


# ----------------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------------

def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            cfg.update(saved)
    except Exception:
        pass
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def list_input_devices():
    """列出可用的麦克风（输入）设备"""
    out = []
    try:
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                out.append((i, d["name"]))
    except Exception:
        pass
    return out


def list_output_devices():
    """列出可用的播放（输出）设备"""
    out = []
    try:
        for i, d in enumerate(sd.query_devices()):
            if d["max_output_channels"] > 0:
                out.append((i, d["name"]))
    except Exception:
        pass
    return out


# pyaudiowpatch 的 PyAudio 实例必须全局复用（反复创建/销毁会触发 PortAudio 崩溃）
_PA_SINGLETON = None


def _get_pyaudio():
    global _PA_SINGLETON
    if _PA_SINGLETON is None:
        _PA_SINGLETON = _pyaudio.PyAudio()
    return _PA_SINGLETON


def list_loopback_devices():
    """列出可录制电脑内部声音的 WASAPI loopback 虚拟输入设备（pyaudiowpatch），
    默认输出设备对应的 loopback 排在首位"""
    if _pyaudio is None:
        return []
    try:
        p = _get_pyaudio()
        devs = list(p.get_loopback_device_info_generator())
        out = [(d["index"], d["name"]) for d in devs]
        try:
            default_lp = p.get_default_wasapi_loopback()
            didx = default_lp["index"]
            out = [(didx, default_lp["name"])] + [x for x in out if x[0] != didx]
        except Exception:
            pass
        return out
    except Exception:
        return []


def save_wav(path, data, samplerate):
    pcm = (np.clip(data, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(samplerate)
        w.writeframes(pcm.tobytes())


def fmt_ts(sec):
    ms = int(round(sec * 1000))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def build_srt(segments):
    lines = []
    for i, seg in enumerate(segments, 1):
        lines.append(str(i))
        lines.append("%s --> %s" % (fmt_ts(seg.start), fmt_ts(seg.end)))
        lines.append(seg.text.strip())
        lines.append("")
    return "\n".join(lines)


def build_txt(segments):
    lines = []
    for seg in segments:
        t = time.strftime("%H:%M:%S", time.gmtime(int(seg.start)))
        lines.append("[%s] %s" % (t, seg.text.strip()))
    full = "".join(seg.text.strip() for seg in segments)
    return "\n".join(lines) + "\n\n========== 全文 ==========\n" + full


def list_history(output_dir):
    """扫描输出目录下所有历史 wav，返回 [(mtime, path, dur, has_txt), ...] 按时间倒序"""
    items = []
    if not output_dir or not os.path.isdir(output_dir):
        return items
    for root, _dirs, files in os.walk(output_dir):
        for f in files:
            if not f.lower().endswith(".wav"):
                continue
            p = os.path.join(root, f)
            try:
                st = os.stat(p)
                dur = 0.0
                with wave.open(p, "rb") as w:
                    dur = w.getnframes() / float(w.getframerate() or 16000)
                has_txt = os.path.exists(p[:-4] + ".txt")
                items.append((st.st_mtime, p, dur, has_txt))
            except Exception:
                pass
    items.sort(key=lambda x: x[0], reverse=True)
    return items


# ----------------------------------------------------------------------------
# 录音器
# ----------------------------------------------------------------------------

class Recorder:
    """录音器。loopback=True 时用 pyaudiowpatch 录电脑内部声音，否则用 sounddevice 录麦克风。"""

    def __init__(self, device_id, samplerate=TARGET_SR, channels=1, loopback=False):
        self.device_id = device_id
        self.samplerate = samplerate
        self.channels = channels
        self.loopback = loopback
        self.blocks = []
        self.lock = threading.Lock()
        self.stream = None
        self._pa = None
        self._pa_stream = None
        self._pa_stop = threading.Event()
        self._pa_thread = None

    def _callback(self, indata, frames, time_info, status):
        with self.lock:
            self.blocks.append(indata.copy())

    def _pa_read_loop(self):
        while not self._pa_stop.is_set():
            try:
                data = self._pa_stream.read(1024, exception_on_overflow=False)
                arr = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                # 交错多声道数据 reshape 成 (frames, channels)，否则被当成单声道导致播放慢一倍
                if self.channels > 1:
                    arr = arr.reshape(-1, self.channels)
                with self.lock:
                    self.blocks.append(arr)
            except Exception:
                break

    def start(self):
        if self.loopback:
            if _pyaudio is None:
                raise RuntimeError("电脑内部声音需要 pyaudiowpatch 库，请先运行：python -m pip install pyaudiowpatch")
            self._pa = _get_pyaudio()
            try:
                dev = self._pa.get_device_info_by_index(self.device_id)
                self.samplerate = int(dev["defaultSampleRate"])
                self.channels = min(2, dev["maxInputChannels"] or 2)
                self._pa_stream = self._pa.open(
                    format=_pyaudio.paInt16, channels=self.channels,
                    rate=self.samplerate, frames_per_buffer=1024,
                    input_device_index=self.device_id, input=True)
            except Exception as e:
                self._pa = None
                raise RuntimeError(str(e))
            self._pa_stop.clear()
            self._pa_thread = threading.Thread(target=self._pa_read_loop, daemon=True)
            self._pa_thread.start()
            return

        # sounddevice 分支（麦克风）
        if sd is None:
            raise RuntimeError("录音库 sounddevice 未安装，请先运行：python -m pip install sounddevice")
        # 优先高音质采样率，逐级回退（PortAudio 会自动重采样，保证回放不闷）
        for try_sr in (48000, 44100, 32000, 24000, 16000):
            try:
                self.stream = sd.InputStream(device=self.device_id, samplerate=try_sr,
                                             channels=self.channels, dtype="float32",
                                             callback=self._callback)
                self.samplerate = try_sr
                break
            except Exception:
                continue
        if self.stream is None:
            raise RuntimeError("无法用任何采样率打开该麦克风，请换一个录音设备。")
        self.stream.start()

    def stop(self):
        if self._pa_stream is not None:
            self._pa_stop.set()
            try:
                self._pa_stream.stop_stream()
            except Exception:
                pass
            # 必须等读线程退出后再关闭流，否则读取已关闭的流会原生崩溃
            if self._pa_thread is not None:
                self._pa_thread.join(timeout=2)
                self._pa_thread = None
            try:
                self._pa_stream.close()
            except Exception:
                pass
            self._pa_stream = None
        # 注意：PyAudio 实例全局复用，不在此 terminate
        if self.stream is not None:
            try:
                self.stream.stop()
            except Exception:
                pass
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def get_audio(self, target_sr=TARGET_SR):
        """取出录音，统一重采样为 16kHz 单声道 float32"""
        with self.lock:
            if not self.blocks:
                return None
            data = np.concatenate(self.blocks, axis=0)
        if data.ndim > 1:
            data = data.mean(axis=1)
        if self.samplerate != target_sr:
            data = scipy.signal.resample_poly(data, target_sr, self.samplerate)
        return data

    def current_level(self):
        """当前音量电平（0-100），用于界面显示"""
        with self.lock:
            if not self.blocks:
                return 0
            chunk = self.blocks[-1]
        rms = float(np.sqrt(np.mean(np.square(chunk))))
        return min(100, int(rms / 0.25 * 100))


# ----------------------------------------------------------------------------
# 语音识别：sherpa-onnx（主，快）+ faster-whisper（备选）
# ----------------------------------------------------------------------------

class Seg:
    """轻量时间戳段落对象，兼容 build_txt / build_srt"""
    def __init__(self, start, end, text):
        self.start = start
        self.end = end
        self.text = text


# ---- sherpa-onnx 引擎 ----

_sherpa_rec = None
_sherpa_punct = None


def get_sherpa():
    """加载 sherpa-onnx 识别器 + 标点模型（懒加载、全局复用）"""
    global _sherpa_rec, _sherpa_punct
    import sherpa_onnx
    if _sherpa_rec is None:
        _sherpa_rec = sherpa_onnx.OfflineRecognizer.from_paraformer(
            paraformer=os.path.join(SHERPA_MODEL_DIR, "model.int8.onnx"),
            tokens=os.path.join(SHERPA_MODEL_DIR, "tokens.txt"),
            num_threads=4, sample_rate=16000, feature_dim=80,
            decoding_method="greedy_search")
    if _sherpa_punct is None:
        try:
            mc = sherpa_onnx.OfflinePunctuationModelConfig(
                ct_transformer=os.path.join(SHERPA_PUNCT_DIR, "model.onnx"),
                num_threads=2)
            _sherpa_punct = sherpa_onnx.OfflinePunctuation(
                sherpa_onnx.OfflinePunctuationConfig(model=mc))
        except Exception:
            _sherpa_punct = False  # 标点不可用时不阻塞识别
    return _sherpa_rec, _sherpa_punct


def _split_sentences(text):
    """按句末标点切分句子"""
    import re
    parts = re.findall(r"[^。！？；]*[。！？；]?", text)
    return [p.strip() for p in parts if p.strip()]


def _assign_timestamps(sentences, total_dur):
    """按字符数比例把总时长近似分配到各句（口播语速均匀时足够准）"""
    total_chars = sum(len(s) for s in sentences) or 1
    out, cur = [], 0.0
    for s in sentences:
        dur = total_dur * len(s) / total_chars
        out.append(Seg(cur, min(cur + dur, total_dur), s))
        cur += dur
    return out


def _energy_vad(x, sr, frame_ms=30, min_silence_ms=400,
                speech_pad_ms=200, max_seg_s=15.0):
    """轻量能量 VAD：按停顿把长音频切成语音段。
    返回 [(start_sample, end_sample), ...]。"""
    frame = int(sr * frame_ms / 1000.0)
    n = len(x)
    n_frames = n // frame
    if n_frames == 0:
        return []
    blocks = x[:n_frames * frame].reshape(n_frames, frame)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1))
    noise = float(np.median(rms))
    thresh = max(noise * 4.0, 0.012)
    voiced = rms > thresh
    gap_frames = int(min_silence_ms / frame_ms)
    pad_frames = int(speech_pad_ms / frame_ms)
    max_samples = int(max_seg_s * sr)
    out = []
    i = 0
    while i < n_frames:
        if not voiced[i]:
            i += 1
            continue
        j = i
        last_voiced = i
        while j < n_frames:
            if voiced[j]:
                last_voiced = j
                j += 1
            elif j - last_voiced > gap_frames:
                break
            else:
                j += 1
        s = max(0, i - pad_frames) * frame
        e = min(n_frames, last_voiced + pad_frames) * frame
        while e - s > max_samples:
            out.append((s, s + max_samples))
            s += max_samples - int(0.5 * sr)
        if e - s > int(0.3 * sr):
            out.append((s, e))
        i = j
    return out


def transcribe_sherpa(wav_path):
    """sherpa-onnx 转写：固定短窗分段识别（长音频直接喂 paraformer 会判空）
    → 拼接 → 标点 → 按句切分 → 近似时间戳"""
    rec, punct = get_sherpa()
    with wave.open(wav_path, "rb") as w:
        sr = w.getframerate()
        data = w.readframes(w.getnframes())
    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    if sr != 16000:
        samples = scipy.signal.resample_poly(samples, 16000, sr)
    total_dur = len(samples) / 16000.0

    win = int(10.0 * 16000)
    hop = win - int(0.5 * 16000)  # 窗口重叠 0.5 秒，避免句中切断
    chunks_text = []
    n = len(samples)
    s = 0
    while s < n:
        e = min(n, s + win)
        if e - s < int(0.5 * 16000):
            break
        stream = rec.create_stream()
        stream.accept_waveform(16000, samples[s:e].tolist())
        rec.decode_stream(stream)
        t = stream.result.text.strip()
        if t:
            chunks_text.append(t)
        s += hop
    text = "".join(chunks_text).strip()
    if not text:
        return []

    if punct is not False:
        try:
            text = punct.add_punctuation(text)
        except Exception:
            pass
    return _assign_timestamps(_split_sentences(text), total_dur)


# ---- faster-whisper 引擎（备选，含真实时间戳） ----

_whisper_model = None


def get_whisper():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        _whisper_model = WhisperModel(WHISPER_MODEL_DIR, device="cpu",
                                      compute_type="int8")
    return _whisper_model


def transcribe_whisper(wav_path, language):
    model = get_whisper()
    lang = None if language == "auto" else language
    segments, info = model.transcribe(wav_path, language=lang,
                                      vad_filter=True, beam_size=1)
    return list(segments)


def transcribe(wav_path, engine, language):
    """统一转写入口。engine: sherpa / whisper"""
    if engine == "whisper":
        return transcribe_whisper(wav_path, language)
    return transcribe_sherpa(wav_path)


# ----------------------------------------------------------------------------
# 主界面
# ----------------------------------------------------------------------------

class KouboApp:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.msg_q = queue.Queue()
        self.recorder = None
        self.rec_start = None
        self.timer_job = None
        self.recording = False
        self.last_wav = None      # 最近一次录音的 wav 路径（用于回放）
        self._playing = False

        root.title("口播录音转文字工具")
        root.geometry("820x820")
        root.minsize(720, 700)

        self._build_ui()
        self.refresh_devices()
        self.refresh_history()
        self.root.after(150, self._poll_queue)

    # ---------- 界面构建 ----------

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        # 来源选择
        src_frame = ttk.LabelFrame(main, text=" 录音来源 ", padding=8)
        src_frame.pack(fill="x", **pad)
        self.src_var = tk.StringVar(value=self.cfg["source"])
        ttk.Radiobutton(src_frame, text="口播（麦克风）", value="mic",
                        variable=self.src_var, command=self.refresh_devices).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(src_frame, text="电脑内部声音（系统正在播放的声音）", value="loopback",
                        variable=self.src_var, command=self.refresh_devices).grid(row=0, column=1, sticky="w")
        self.dev_combo = ttk.Combobox(src_frame, state="readonly", width=46)
        self.dev_combo.grid(row=1, column=0, columnspan=2, sticky="we", pady=(6, 0))
        ttk.Button(src_frame, text="刷新设备", width=10,
                   command=self.refresh_devices).grid(row=1, column=2, padx=(8, 0))

        # 识别设置
        set_frame = ttk.LabelFrame(main, text=" 识别设置 ", padding=8)
        set_frame.pack(fill="x", **pad)
        ttk.Label(set_frame, text="引擎：").grid(row=0, column=0, sticky="w")
        engine_names = [n for n, _ in ENGINES]
        self.engine_combo = ttk.Combobox(set_frame, values=engine_names,
                                         state="readonly", width=24)
        cur_engine = next((n for n, v in ENGINES if v == self.cfg.get("engine", "sherpa")), engine_names[0])
        self.engine_combo.set(cur_engine)
        self.engine_combo.grid(row=0, column=1, sticky="w")
        self.engine_combo.bind("<<ComboboxSelected>>", self._on_engine_change)
        ttk.Label(set_frame, text="语言：").grid(row=0, column=2, sticky="w", padx=(16, 0))
        lang_names = [n for n, _ in LANGUAGES]
        self.lang_combo = ttk.Combobox(set_frame, values=lang_names, state="readonly", width=10)
        cur_lang = next((n for n, v in LANGUAGES if v == self.cfg["language"]), lang_names[0])
        self.lang_combo.set(cur_lang)
        self.lang_combo.grid(row=0, column=3, sticky="w")
        self.auto_tx = tk.BooleanVar(value=bool(self.cfg.get("auto_transcribe", True)))
        ttk.Checkbutton(set_frame, text="停止录音后自动转文字",
                        variable=self.auto_tx).grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self._on_engine_change()

        # 输出目录
        dir_frame = ttk.LabelFrame(main, text=" 保存位置（按 录音文稿/日期/ 自动归档） ", padding=8)
        dir_frame.pack(fill="x", **pad)
        self.dir_var = tk.StringVar(value=self.cfg["output_dir"])
        ttk.Entry(dir_frame, textvariable=self.dir_var, state="readonly").pack(side="left", fill="x", expand=True)
        ttk.Button(dir_frame, text="选择目录", width=10,
                   command=self.choose_dir).pack(side="left", padx=(8, 0))
        ttk.Button(dir_frame, text="打开", width=6,
                   command=self.open_dir).pack(side="left", padx=(4, 0))

        # 录音控制
        ctrl = ttk.Frame(main)
        ctrl.pack(fill="x", **pad)
        self.rec_btn = ttk.Button(ctrl, text="● 开始录音", command=self.toggle_record)
        self.rec_btn.pack(side="left")
        self.time_var = tk.StringVar(value="00:00")
        ttk.Label(ctrl, textvariable=self.time_var,
                  font=("Consolas", 14, "bold")).pack(side="left", padx=16)
        self.level = ttk.Progressbar(ctrl, length=200, maximum=100)
        self.level.pack(side="left", padx=8)
        ttk.Label(ctrl, text="音量").pack(side="left")
        self.play_btn = ttk.Button(ctrl, text="▶ 回放录音", command=self._toggle_playback)
        self.play_btn.pack(side="left", padx=(18, 0))

        # 结果区
        res_frame = ttk.LabelFrame(main, text=" 识别结果（自动保存到上面的目录） ", padding=8)
        res_frame.pack(fill="both", expand=True, **pad)
        self.result_text = tk.Text(res_frame, wrap="word", font=("Microsoft YaHei", 11),
                                   undo=True, height=10)
        sb = ttk.Scrollbar(res_frame, command=self.result_text.yview)
        self.result_text.configure(yscrollcommand=sb.set)
        self.result_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # 历史记录
        hist_frame = ttk.LabelFrame(main, text=" 历史录音（选中后可重新识别 / 回放） ", padding=8)
        hist_frame.pack(fill="x", **pad)
        self.hist_list = tk.Listbox(hist_frame, height=5,
                                    font=("Microsoft YaHei", 10))
        self.hist_list.pack(side="left", fill="x", expand=True)
        self.hist_list.bind("<<ListboxSelect>>", self._on_hist_select)
        hb = ttk.Frame(hist_frame)
        hb.pack(side="left", padx=(8, 0))
        ttk.Button(hb, text="重新识别", command=self._retranscribe_selected).pack(fill="x", pady=2)
        ttk.Button(hb, text="查看文稿", command=self._view_selected).pack(fill="x", pady=2)
        ttk.Button(hb, text="回放", command=self._play_selected).pack(fill="x", pady=2)
        ttk.Button(hb, text="删除", command=self._delete_selected).pack(fill="x", pady=2)
        ttk.Button(hb, text="刷新", command=self.refresh_history).pack(fill="x", pady=2)

        # 状态栏
        self.status_var = tk.StringVar(value="就绪。选择录音来源后点击「开始录音」。")
        ttk.Label(main, textvariable=self.status_var, relief="sunken",
                  anchor="w", padding=6).pack(fill="x", **pad)

    # ---------- 设备 ----------

    def refresh_devices(self):
        if sd is None:
            self.status_var.set("录音库未安装：请运行 python -m pip install sounddevice")
            return
        src = self.src_var.get()
        try:
            if src == "loopback":
                devices = list_loopback_devices()
                saved = self.cfg.get("output_device")
            else:
                devices = list_input_devices()
                saved = self.cfg.get("input_device")
        except Exception as e:
            self.status_var.set("读取设备失败：%s" % e)
            return
        self.device_list = devices
        self.dev_combo["values"] = [d[1] for d in devices]
        if not devices:
            self.dev_combo.set("")
            if src == "loopback":
                self.status_var.set("未找到可用的「电脑内部声音」设备，请确认电脑有正常的播放设备后点「刷新设备」。")
            else:
                self.status_var.set("未找到可用设备，请检查麦克风/声卡是否正常。")
            return
        # 恢复上次选择的设备
        idx = 0
        for i, (did, name) in enumerate(devices):
            if saved is not None and int(did) == int(saved):
                idx = i
                break
        self.dev_combo.current(idx)

    def get_selected_device(self):
        i = self.dev_combo.current()
        if i < 0 or i >= len(self.device_list):
            return None
        return self.device_list[i][0]

    # ---------- 目录 ----------

    def choose_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get() or APP_DIR,
                                    title="选择输出目录")
        if d:
            self.dir_var.set(d)
            self.cfg["output_dir"] = d
            save_config(self.cfg)
            self.refresh_history()

    def open_dir(self):
        d = self.dir_var.get()
        if d and os.path.isdir(d):
            os.startfile(d)
        else:
            messagebox.showinfo("提示", "输出目录不存在，请先选择有效目录。")

    # ---------- 录音 ----------

    def toggle_record(self):
        if self.recording:
            self.stop_record()
        else:
            self.start_record()

    def start_record(self):
        if sd is None:
            messagebox.showerror("缺少依赖", "录音库 sounddevice 未安装，请运行：\npython -m pip install sounddevice")
            return
        dev_id = self.get_selected_device()
        if dev_id is None:
            messagebox.showwarning("提示", "请先选择录音设备。")
            return
        src = self.src_var.get()
        loopback = (src == "loopback")
        try:
            if loopback:
                rec = Recorder(dev_id, loopback=True, channels=2)
            else:
                rec = Recorder(dev_id, channels=1)
            rec.start()
        except Exception as e:
            messagebox.showerror("录音失败", "无法开始录音：\n%s\n\n请检查设备是否被其他程序占用。" % e)
            return
        self.recorder = rec
        self.recording = True
        self.rec_start = time.time()
        self.rec_btn.configure(text="■ 停止录音")
        self.status_var.set("正在录音…（口播请对着麦克风说话，说完点击停止）")
        self._set_controls_enabled(False)
        self.time_var.set("00:00")
        self.level["value"] = 0
        self._tick()

    def _tick(self):
        if not self.recording:
            return
        elapsed = int(time.time() - self.rec_start)
        m, s = divmod(elapsed, 60)
        self.time_var.set("%02d:%02d" % (m, s))
        try:
            self.level["value"] = self.recorder.current_level()
        except Exception:
            pass
        self.timer_job = self.root.after(200, self._tick)

    def stop_record(self):
        rec = self.recorder
        if rec is None:
            return
        rec.stop()
        self.recording = False
        if self.timer_job:
            self.root.after_cancel(self.timer_job)
            self.timer_job = None
        self.rec_btn.configure(text="● 开始录音")
        self._set_controls_enabled(True)
        self.level["value"] = 0

        # 保存：用录音原生采样率（高音质，供回放/剪辑）；识别再用 16kHz
        raw_data = rec.get_audio(target_sr=rec.samplerate)
        if raw_data is None or len(raw_data) < TARGET_SR * 0.2:
            self.status_var.set("录音内容太短，未保存。请重新录制。")
            return

        # 保存音频
        out_dir = os.path.join(self.dir_var.get() or DEFAULT_OUTPUT_DIR,
                               datetime.date.today().strftime("%Y-%m-%d"))
        os.makedirs(out_dir, exist_ok=True)
        base = "口播_%s" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        wav_path = os.path.join(out_dir, base + ".wav")
        try:
            save_wav(wav_path, raw_data, rec.samplerate)
        except Exception as e:
            messagebox.showerror("保存失败", "音频保存失败：%s" % e)
            return

        self.status_var.set("录音已保存：%s" % wav_path)
        self.last_wav = wav_path
        self.play_btn.configure(state="normal", text="▶ 回放录音")
        self.refresh_history()
        if self.auto_tx.get():
            threading.Thread(target=self._transcribe_worker,
                             args=(wav_path, out_dir, base), daemon=True).start()
        else:
            self._append_result("【已保存，未转写】%s" % wav_path)

    # ---------- 回放 ----------

    def _toggle_playback(self):
        if self._playing:
            try:
                sd.stop()
            except Exception:
                pass
            self._playing = False
            self.play_btn.configure(text="▶ 回放录音")
            return
        if not self.last_wav or not os.path.exists(self.last_wav):
            messagebox.showinfo("提示", "还没有可回放的录音，请先录一段。")
            return
        if sd is None:
            messagebox.showwarning("提示", "sounddevice 未安装，无法回放。")
            return
        try:
            with wave.open(self.last_wav, "rb") as w:
                sr = w.getframerate()
                data = w.readframes(w.getnframes())
            samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
            self._playing = True
            self.play_btn.configure(text="■ 停止回放")
            sd.play(samples, sr)

            def _done():
                sd.wait()
                self._playing = False
                self.root.after(0, lambda: self.play_btn.configure(text="▶ 回放录音"))
            threading.Thread(target=_done, daemon=True).start()
        except Exception as e:
            self._playing = False
            self.play_btn.configure(text="▶ 回放录音")
            messagebox.showerror("回放失败", str(e))

    # ---------- 历史记录 ----------

    def refresh_history(self):
        self.history = list_history(self.dir_var.get())
        self.hist_list.delete(0, "end")
        for mtime, p, dur, has_txt in self.history:
            t = datetime.datetime.fromtimestamp(mtime).strftime("%m-%d %H:%M")
            mark = "✓有文稿" if has_txt else "未识别"
            self.hist_list.insert("end", "%s  %4.1f秒  %s  %s" % (t, dur, mark, os.path.basename(p)))

    def _selected_wav(self):
        sel = self.hist_list.curselection()
        if not sel:
            messagebox.showinfo("提示", "请先在下方历史列表里选一条录音。")
            return None
        return self.history[sel[0]][1]

    def _play_selected(self):
        p = self._selected_wav()
        if p:
            self.last_wav = p
            self._toggle_playback()

    def _retranscribe_selected(self):
        p = self._selected_wav()
        if not p:
            return
        out_dir = os.path.dirname(p)
        base = os.path.splitext(os.path.basename(p))[0]
        self.status_var.set("正在重新识别：%s …" % os.path.basename(p))
        threading.Thread(target=self._transcribe_worker,
                         args=(p, out_dir, base), daemon=True).start()

    def _on_hist_select(self, _event=None):
        """点选历史列表即自动显示该条文稿"""
        sel = self.hist_list.curselection()
        if not sel:
            return
        p = self.history[sel[0]][1]
        txt = p[:-4] + ".txt"
        self.result_text.delete("1.0", "end")
        if os.path.exists(txt):
            try:
                with open(txt, "r", encoding="utf-8") as f:
                    self.result_text.insert("end", f.read())
            except Exception as e:
                self.result_text.insert("end", "读取文稿失败：%s" % e)
        else:
            self.result_text.insert("end", "（这条还没有文稿，选中后点「重新识别」生成。）")

    def _view_selected(self):
        """在结果区单独显示选中录音的文稿（每条独立查看，不堆积）"""
        p = self._selected_wav()
        if not p:
            return
        txt = p[:-4] + ".txt"
        self.result_text.delete("1.0", "end")
        if os.path.exists(txt):
            try:
                with open(txt, "r", encoding="utf-8") as f:
                    self.result_text.insert("end", f.read())
            except Exception as e:
                self.result_text.insert("end", "读取文稿失败：%s" % e)
        else:
            self.result_text.insert("end", "（这条还没有文稿，选中后点「重新识别」生成。）")
        self.status_var.set("查看：%s" % os.path.basename(txt))

    def _delete_selected(self):
        """删除选中录音：连同 wav / txt / srt 一起删"""
        p = self._selected_wav()
        if not p:
            return
        if not messagebox.askyesno("确认删除",
                                   "确定删除这条录音及其文稿？\n\n%s\n\n此操作不可恢复。" % p):
            return
        for f in (p, p[:-4] + ".txt", p[:-4] + ".srt"):
            try:
                if os.path.exists(f):
                    os.remove(f)
            except Exception as e:
                messagebox.showwarning("删除失败", "删除 %s 失败：%s" % (f, e))
        if self.last_wav == p:
            self.last_wav = None
        self.refresh_history()
        self.status_var.set("已删除：%s" % os.path.basename(p))

    def _on_engine_change(self, _event=None):
        """sherpa 引擎只支持中文，切换时禁用语言选择"""
        engine = next((v for n, v in ENGINES if n == self.engine_combo.get()), "sherpa")
        if engine == "sherpa":
            self.lang_combo.set(LANGUAGES[0][0])
            self.lang_combo.configure(state="disabled")
        else:
            self.lang_combo.configure(state="readonly")

    def _set_controls_enabled(self, enabled):
        state = "normal" if enabled else "disabled"
        for w in (self.dev_combo, self.engine_combo, self.lang_combo, self.play_btn):
            w.configure(state=state)

    # ---------- 转写 ----------

    def _transcribe_worker(self, wav_path, out_dir, base):
        try:
            engine = next((v for n, v in ENGINES if n == self.engine_combo.get()), "sherpa")
            language = next((v for n, v in LANGUAGES if n == self.lang_combo.get()), "zh")
            self.msg_q.put(("status", "正在识别…（sherpa-onnx 引擎，首次加载模型约需几秒）"))
            t0 = time.time()
            segments = transcribe(wav_path, engine, language)
            elapsed = time.time() - t0

            txt_path = os.path.join(out_dir, base + ".txt")
            srt_path = os.path.join(out_dir, base + ".srt")
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(build_txt(segments))
            with open(srt_path, "w", encoding="utf-8") as f:
                f.write(build_srt(segments))

            head = "【%s】%s（识别用时 %.1f 秒）" % (datetime.datetime.now().strftime("%H:%M:%S"), os.path.basename(wav_path), elapsed)
            body = build_txt(segments)
            self.msg_q.put(("result", head, body, txt_path, srt_path))
        except Exception as e:
            self.msg_q.put(("error", "转写失败：%s" % e))

    # ---------- 消息轮询 ----------

    def _poll_queue(self):
        try:
            while True:
                msg = self.msg_q.get_nowait()
                kind = msg[0]
                if kind == "status":
                    self.status_var.set(msg[1])
                elif kind == "result":
                    _, head, body, txt_path, srt_path = msg
                    self.result_text.delete("1.0", "end")  # 每条单独显示，不堆积
                    self._append_result(head, body, txt_path, srt_path)
                    self.status_var.set("完成！已保存音频/文稿/字幕：%s" % os.path.dirname(txt_path))
                elif kind == "error":
                    self.status_var.set(msg[1])
                    messagebox.showerror("识别失败", msg[1])
        except queue.Empty:
            pass
        self.root.after(150, self._poll_queue)

    def _append_result(self, head, body=None, txt_path=None, srt_path=None):
        self.result_text.insert("end", "\n" + "─" * 60 + "\n" + head + "\n\n")
        if body:
            self.result_text.insert("end", body + "\n")
        if txt_path:
            self.result_text.insert("end", "\n📁 文稿：%s\n🎬 字幕：%s\n" % (txt_path, srt_path))
        self.result_text.see("end")

    # ---------- 退出 ----------

    def on_close(self):
        if self._playing:
            try:
                sd.stop()
            except Exception:
                pass
        if self.recording and self.recorder:
            try:
                self.recorder.stop()
            except Exception:
                pass
        # 记住当前设置
        self.cfg["output_dir"] = self.dir_var.get()
        self.cfg["source"] = self.src_var.get()
        self.cfg["engine"] = next((v for n, v in ENGINES if n == self.engine_combo.get()), "sherpa")
        self.cfg["language"] = next((v for n, v in LANGUAGES if n == self.lang_combo.get()), "zh")
        self.cfg["auto_transcribe"] = bool(self.auto_tx.get())
        dev = self.get_selected_device()
        if dev is not None:
            if self.src_var.get() == "loopback":
                self.cfg["output_device"] = dev
            else:
                self.cfg["input_device"] = dev
        save_config(self.cfg)
        self.root.destroy()


def check_dependencies():
    """启动自检：缺少依赖时给出明确提示，而不是闪退"""
    missing = []
    for name in ("numpy", "sounddevice", "scipy", "faster_whisper",
                 "pyaudiowpatch", "sherpa_onnx"):
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    return missing


def main():
    missing = check_dependencies()
    if missing:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "缺少依赖",
            "以下 Python 库未安装：\n%s\n\n请先运行：\npython -m pip install %s\n\n安装完成后重新双击启动。" % (
                "\n".join(missing), " ".join(missing)))
        root.destroy()
        return
    root = tk.Tk()
    app = KouboApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
