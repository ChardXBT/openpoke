import json
import locale
from pathlib import Path


def test_write_prompt_sizes_uses_utf8_for_unicode(monkeypatch, tmp_path):
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "cp1252")
    real_write_text = Path.write_text
    seen_encodings = []

    def windows_write_text(path, data, encoding=None, errors=None, newline=None):
        seen_encodings.append(encoding)
        fallback = locale.getpreferredencoding(False)
        return real_write_text(path, data, encoding=encoding if encoding is not None else fallback,
                               errors=errors, newline=newline)

    monkeypatch.setattr(Path, "write_text", windows_write_text)

    from evals.harness.prompt_sizes import write_prompt_sizes

    payload = {"unicode": "★ ™ é 😀"}
    payload_text = json.dumps(payload, indent=2, ensure_ascii=False)
    path = tmp_path / "prompt_sizes.json"
    write_prompt_sizes(payload_text, path)

    assert seen_encodings == ["utf-8"]
    assert path.read_text(encoding="utf-8") == payload_text
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    assert path.read_bytes() == payload_text.encode("utf-8")
