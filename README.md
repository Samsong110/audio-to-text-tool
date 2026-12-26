# Audio to Text Tool — 口播录音转文字工具

Offline desktop tool that records microphone or system audio and transcribes it locally into WAV, TXT and SRT files. Built for spoken-video scripts; audio never leaves the machine. Uses sherpa-onnx Paraformer by default with faster-whisper as fallback.

**Tech stack:** Python, sherpa-onnx, faster-whisper, tkinter

**Quick start:** Windows, Python 3.10; place models under `models/`, double-click `启动工具.bat`.

---

> **一句话**：录口播（或电脑内部声音）→ 本地离线转文字稿 → 出 WAV / TXT / SRT。
> 全程本地处理，音频不上传。**给公众号和视频号口播稿用的主力工具。**

---

## 项目状态

- **立项日期**：2026-10-13（2026-10-13 之前散在工作区根目录，本日归位到本项目）
- **当前阶段**：可用，稳定
- **运行环境**：系统 Python310（`C:\Users\%USERNAME%\AppData\Local\Programs\Python\Python310\python.exe`）

---

## 怎么用

**双击 `启动工具.bat`**（或项目根的 `启动.bat`，工作台也能点）。

1. 选录音来源：**口播（麦克风）** / **电脑内部声音**（WASAPI 环回，录正在播放的音）
2. 识别设置：默认 `sherpa` 引擎（约 60 倍速，中文准）；特殊情况切 `faster-whisper` 备用
3. 点「● 开始录音」→ 说完点「■ 停止录音」
4. 停止后自动转文字，自动存到 `录音文稿/YYYY-MM-DD/`

---

## 目录结构

```
261013_口播录音转文字工具\
├─ 启动.bat              ← 工作台收录入口
├─ 启动工具.bat          ← 实际启动器（Python310）
├─ main.py               ← 主程序（GUI + 识别）
├─ config.json           ← 配置：输出目录 / 引擎 / 设备号
├─ 使用说明.txt          ← 完整说明（含常见问题）
├─ models\               ← 语音模型（1015 MB，**不要删**）
│  ├─ sherpa-paraformer-zh-small   ← 默认中文模型
│  ├─ sherpa-punct-ct              ← 标点模型
│  ├─ faster-whisper-small         ← 备用
│  └─ models--Systran--faster-whisper-base
├─ 录音文稿\             ← 产出成果：日期分文件夹
├─ 资料\ 产出\ 备注\ journal\
```

---

## ⚠️ 迁移注意（2026-10-13 归位时确认）

`main.py` 用 `APP_DIR = os.path.dirname(os.path.abspath(__file__))` **相对定位** `models/` 和 `录音文稿/`，
所以整个文件夹可以随便搬，不用改代码。已验证在新位置解析正常。

**唯一需要手改的是 `config.json` 里的 `output_dir`**（绝对路径，已指向本项目）。
如果再移动本项目，记得同步改这一项，否则录音会存到旧路径。

---

## 输出文件说明

| 后缀 | 用途 |
|---|---|
| `.wav` | 录音原声，可直接拖进剪映 |
| `.txt` | 带时间戳的逐段文本 + 末尾全文（**口播文案直接用全文**） |
| `.srt` | 字幕，可拖进剪映自动生成字幕 |

---

## 常见问题

- **识别慢/不准** → 默认已是最快的 sherpa；仍不准就切 `faster-whisper` 对比；语言必须选中文
- **录不到电脑声音** → 环回录制依赖当前播放设备；下拉框换设备，或点「刷新设备」
- **换电脑** → `python -m pip install sounddevice numpy scipy faster-whisper pyaudiowpatch sherpa-onnx`，再把 `models\` 一起拷过去

## License

MIT — see [LICENSE](LICENSE).
