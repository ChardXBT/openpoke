import json
import locale
import os


def test_write_prompt_sizes_uses_utf8_for_unicode(monkeypatch, tmp_path):
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "cp1252")
    real_fdopen = os.fdopen
    seen_encodings = []

    def spy_fdopen(fd, mode="r", *args, **kwargs):
        seen_encodings.append(kwargs.get("encoding"))
        fallback = locale.getpreferredencoding(False)
        if kwargs.get("encoding") is None:
            kwargs["encoding"] = fallback
        return real_fdopen(fd, mode, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", spy_fdopen)

    from evals.harness.prompt_sizes import write_prompt_sizes

    payload = {"unicode": "★ ™ é 😀"}
    payload_text = json.dumps(payload, indent=2, ensure_ascii=False)
    path = tmp_path / "prompt_sizes.json"
    write_prompt_sizes(payload_text, path)

    assert seen_encodings == ["utf-8"]
    assert path.read_text(encoding="utf-8") == payload_text
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    assert path.read_bytes() == payload_text.encode("utf-8")
