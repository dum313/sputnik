# -*- coding: utf-8 -*-
"""Изолированный процесс faster-whisper. В stdout возвращает только JSON."""

import json
import sys
import os


def main() -> int:
    if len(sys.argv) < 3:
        print(json.dumps({"error": "не указан файл или модель"}, ensure_ascii=False))
        return 2

    audio_path = sys.argv[1]
    model_name = sys.argv[2]
    device = sys.argv[3] if len(sys.argv) > 3 else "cpu"
    compute_type = sys.argv[4] if len(sys.argv) > 4 else "int8"
    try:
        from config import WHISPER_CACHE_DIR

        cache_root = os.path.expanduser(str(WHISPER_CACHE_DIR or "").strip())
        if not cache_root:
            cache_root = os.path.join(os.path.expanduser("~"), ".cache", "huggingface")
        os.makedirs(cache_root, exist_ok=True)
        cache_hub = os.path.join(cache_root, "hub")
        os.makedirs(cache_hub, exist_ok=True)
        env = os.environ.copy()
        env["HF_HUB_CACHE"] = cache_hub
        env["HF_HUB_HOME"] = cache_root
        env["HF_HOME"] = cache_root
        env["TRANSFORMERS_CACHE"] = cache_hub
        env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        os.environ.update(env)

        from faster_whisper import WhisperModel
        try:
            model = WhisperModel(
                model_name,
                device=device,
                compute_type=compute_type,
                download_root=cache_hub,
            )
        except TypeError:
            model = WhisperModel(
                model_name,
                device=device,
                compute_type=compute_type,
            )
        segments, _info = model.transcribe(
            audio_path,
            language="ru",
            vad_filter=True,
            condition_on_previous_text=False,
            temperature=0.0,
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
        print(json.dumps({"text": text}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
