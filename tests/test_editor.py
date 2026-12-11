import json
import shutil
import subprocess

import pytest

from clipper import packager
from clipper.config import load_config
from clipper.editor import captions
from clipper.editor.transcribe import Word

WORDS = [Word(0.5 + i * 0.4, 0.8 + i * 0.4, w) for i, w in enumerate(
    "no way he just did that chat is going crazy right now bro".split())]


def test_chunking_and_ass():
    chunks = captions.chunk_words(WORDS, per_line=3)
    assert all(len(c) <= 3 for c in chunks) and sum(len(c) for c in chunks) == len(WORDS)
    ass = captions.build_ass(WORDS, captions.STYLES["bold_yellow"], hook="wait for the ending")
    dialogues = [l for l in ass.splitlines() if l.startswith("Dialogue")]
    assert len(dialogues) == len(WORDS) + 1                 # one event per word + the hook
    assert "WAIT FOR THE ENDING" in dialogues[0]
    assert "&H0000D4FF" in dialogues[1]                     # highlighted word


def test_template_packager():
    p = packager.package(WORDS, peak_rel=3.0, cfg={"backend": "template", "streamer": "Kai",
                                                   "hashtags": ["#clips"], "required_tags": ["#KaiCenat"]})
    assert p["backend"] == "template" and p["hook"]
    assert p["post_text"].endswith("#KaiCenat #clips")


def test_ollama_falls_back_when_unreachable():
    p = packager.package(WORDS, 3.0, {"backend": "ollama", "ollama_url": "http://127.0.0.1:9"}, log=lambda *_: None)
    assert p["backend"] == "template"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg missing")
@pytest.mark.parametrize("layout", ["blur", "blur_zoom", "split"])
def test_render_layouts(tmp_path, layout):
    root = tmp_path
    (root / "config.yaml").write_text(open("config.yaml").read().replace("data_dir: data", f"data_dir: {root / 'data'}"))
    cfg = load_config(root / "config.yaml")
    cfg.raw["editor"]["facecam"] = {"x": 0.0, "y": 0.0, "w": 0.3, "h": 0.3}
    work = cfg.data_dir / "vods" / "test"
    work.mkdir(parents=True)
    vid = work / "test.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=20:r=30",
                    "-f", "lavfi", "-i", "sine=f=440:d=20", "-shortest",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(vid)], check=True)
    wav = work / "test_16k.wav"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(vid), "-ac", "1", "-ar", "16000",
                    str(wav)], check=True)
    (work / "candidates.json").write_text(json.dumps({
        "vod": "test", "video": str(vid), "audio": str(wav), "meta": {"channel": "TestStreamer"},
        "candidates": [{"rank": 1, "start_s": 2.0, "end_s": 10.0, "peak_s": 6.0, "score": 3.0, "features": {}}]}))

    from clipper.editor.run import edit
    res = edit(cfg, "test", [1], layout=layout, transcriber=lambda *a: WORDS, log=lambda *_: None)
    out = res[0]["file"]
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height,codec_type:format=duration",
                        "-of", "json", out], capture_output=True, text=True, check=True)
    j = json.loads(r.stdout)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (1080, 1920)
    assert abs(float(j["format"]["duration"]) - 8.0) < 0.3
    assert any(s["codec_type"] == "audio" for s in j["streams"])
    assert "TestStreamer" in res[0]["post_text"]
