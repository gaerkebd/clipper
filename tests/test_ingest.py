import json
import shutil
import subprocess

import numpy as np
import pytest

from clipper.config import load_config
from clipper.ingest import chat, fuse


def test_chat_signals_twitch_format(tmp_path):
    j = {"comments": [
        {"content_offset_seconds": 100 + i * 0.1, "commenter": {"_id": f"u{i % 7}"},
         "message": {"body": "KEKW KEKW" if i % 2 else "W"}} for i in range(50)]}
    p = tmp_path / "c.json"
    p.write_text(json.dumps(j))
    msgs = chat.load_chat(p)
    sig = chat.chat_signals(msgs, n_bins=200, bin_s=1, emotes=["KEKW", "W"], lag_s=8)
    assert sig["chat_rate"][92:97].sum() == 50          # shifted back by the 8 s lag
    assert sig["chat_unique"][92] <= 7
    assert sig["emote_burst"].sum() == 25 * 2 + 25


def test_fuse_finds_the_spike():
    n = 3600
    rng = np.random.default_rng(0)
    loud = rng.normal(-30, 2, n)
    rate = rng.poisson(3, n).astype(float)
    for t in (600, 1800, 3000):
        loud[t:t + 6] += 15
        rate[t:t + 8] += 40
    score, zs = fuse.fuse({"loudness": loud, "chat_rate": rate}, {"loudness": 0.7, "chat_rate": 1.0}, 5)
    w = fuse.pick_windows(score, zs, loud, 1, {"top_k": 3, "min_distance_s": 60, "pre_roll_s": 25,
                                              "post_roll_s": 8, "min_len_s": 12, "max_len_s": 58})
    peaks = sorted(c["peak_s"] for c in w)
    assert all(abs(p - t) <= 8 for p, t in zip(peaks, (600, 1800, 3000)))
    assert all(c["end_s"] - c["start_s"] <= 58 for c in w)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg missing")
def test_ingest_local_end_to_end(tmp_path):
    """10-min synthetic VOD: quiet tone with two loud bursts + matching chat spikes."""
    root = tmp_path
    (root / "config.yaml").write_text(open("config.yaml").read().replace("data_dir: data", f"data_dir: {root / 'data'}"))
    vid = root / "synthetic.mp4"
    expr = "0.02*sin(2*PI*220*t)+if(between(t,180,186)+between(t,420,426),0.8*sin(2*PI*880*t),0)"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=gray:s=320x180:d=600:r=10",
                    "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=16000:d=600",
                    "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(vid)], check=True)
    comments = [{"content_offset_seconds": float(t), "commenter": {"_id": f"u{t % 13}"}, "message": {"body": "hi"}}
                for t in range(0, 600, 4)]
    for burst in (190, 430):
        comments += [{"content_offset_seconds": burst + i * 0.05, "commenter": {"_id": f"b{i}"},
                      "message": {"body": "KEKW"}} for i in range(120)]
    (root / "chat.json").write_text(json.dumps({"comments": comments}))

    from clipper.ingest.run import run_ingest
    cfg = load_config(root / "config.yaml")
    cfg.raw["ingest"]["peaks"]["top_k"] = 2
    out = run_ingest(cfg, video=vid, chat_file=root / "chat.json", skip_download=True, log=lambda *_: None)
    peaks = sorted(c["peak_s"] for c in out["candidates"])
    assert len(peaks) == 2 and abs(peaks[0] - 183) <= 10 and abs(peaks[1] - 423) <= 10
