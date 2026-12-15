"""Opt-in real DDColor stage on a generated grayscale image."""
import json
import os
import sys
from pathlib import Path

import pytest

from create_people_posters import remote_worker_pipeline as pipeline
from create_people_posters.people_process import run_process


@pytest.mark.skipif(not os.environ.get("PEOPLE_REAL_MODEL_CACHE"), reason="real model cache not configured")
def test_real_ddcolor_stage_on_synthetic_grayscale(tmp_path):
    from PIL import Image, ImageDraw

    cache = Path(os.environ["PEOPLE_REAL_MODEL_CACHE"])
    pipeline.verify_cache(cache)
    source = tmp_path / "source.jpg"
    image = Image.new("RGB", (1000, 1500), (180, 180, 180))
    draw = ImageDraw.Draw(image)
    draw.ellipse((250, 200, 750, 800), fill=(110, 110, 110))
    draw.rectangle((180, 750, 820, 1499), fill=(45, 45, 45))
    image.save(source)
    work = tmp_path / "stage"
    work.mkdir()
    env = pipeline.stage_environment(work, cache)
    for stage in ("normalize", "ddcolor"):
        result = run_process([sys.executable, "-I", "-B", "-X", f"pycache_prefix={work / 'bytecode'}",
                              str(pipeline.ROOT / "remote_worker_pipeline.py"), "--stage", stage,
                              "--input", str(source), "--work", str(work), "--cache", str(cache),
                              "--quality-evidence"], env=env, cwd=work, timeout=600)
        assert result.returncode == 0
    normalized = json.loads((work / "normalize.json").read_text())
    colorized = json.loads((work / "ddcolor.json").read_text())
    assert normalized["needs_colorization"] is True
    assert colorized["colorization_skipped"] is False
    assert colorized.get("quality_failure") in {None, "noncolor"}
    assert (work / "colorized.jpg").is_file()
