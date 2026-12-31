"""Model identity and per-model credential contracts, without network I/O."""

from dataclasses import FrozenInstanceError
import json

import pytest

import joi_observer.config as config
from joi_observer.config import ConfigError, load_config
from joi_observer.ipc.protocol import build_metadata


def write(tmp_path, suffix=""):
    path = tmp_path / "config.yaml"
    path.write_text("models:\n  - id: embedding\n    type: embedding\n"
                    "    name: Display label\n    base_url: http://127.0.0.1:8001\n" + suffix,
                    encoding="utf-8")
    return path


def test_explicit_served_identity_preserves_display_name(tmp_path):
    model = load_config(write(tmp_path, "    served_model_name: qwen3-embedding-4b\n")).models[0]
    assert model.name == "Display label"
    assert model.served_model_name == "qwen3-embedding-4b"


def test_omitted_identity_keeps_legacy_configuration(tmp_path):
    assert load_config(write(tmp_path)).models[0].served_model_name is None


@pytest.mark.parametrize("value", ["null", "''", "42", "true", "[]", "' trailing '",
                                   '"bad\\nname"', "'" + "x" * 129 + "'"])
def test_invalid_explicit_identity_has_field_error(tmp_path, value):
    with pytest.raises(ConfigError) as caught:
        load_config(write(tmp_path, f"    served_model_name: {value}\n"))
    assert caught.value.field == "models[0].served_model_name"
    assert "Unknown field" not in str(caught.value)


def test_printable_slash_identity_is_exact_not_a_filesystem_path(tmp_path):
    assert load_config(write(tmp_path, "    served_model_name: org/model\n")).models[0].served_model_name == "org/model"


def _write_models(tmp_path, *options):
    models = [
        dict(id=kind, type=kind, name=kind, base_url=f"http://127.0.0.1:{8000 + i}", **fields)
        for i, (kind, fields) in enumerate(zip(("chat", "embedding", "reranker"), options))
    ]
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps({"models": models}), encoding="utf-8")
    return path


@pytest.mark.parametrize("engine", ["basalt", "vllm"])
def test_explicit_engines_and_inline_key_boundaries(tmp_path, engine):
    """P-CFG-004, P-CFG-007"""
    visible = "".join(map(chr, range(0x21, 0x7f)))
    path = _write_models(tmp_path, dict(engine=engine, api_key="!"),
                         dict(engine="vllm", api_key=visible), dict(engine="vllm", api_key="~" * 4096))
    models = load_config(path).models
    assert [m.engine for m in models] == [config.ModelEngine(engine), config.ModelEngine.VLLM,
                                         config.ModelEngine.VLLM]
    assert [m.api_key for m in models] == ["!", visible, "~" * 4096]


@pytest.mark.parametrize("key,suffix,mode", [
    (b"!", b"", 0o600), (b"Token", b"\n", 0o640), (b"Token", b"\r\n", 0o644),
    (b"~Key", b"\r\n\n", 0o644), pytest.param(b"K" * 4096, b"\r\n" * 2048, 0o640, id="8192-bytes"),
])
def test_regular_key_file_and_relative_symlink_target(tmp_path, key, suffix, mode):
    """P-CFG-008, P-CFG-009"""
    target = tmp_path / "vault" / "test.key"
    target.parent.mkdir()
    target.write_bytes(key + suffix)
    target.chmod(mode)
    link = tmp_path / "keys" / "active.key"
    link.parent.mkdir()
    link.symlink_to("../vault/test.key")
    path = _write_models(tmp_path, dict(engine="basalt", api_key_file=str(link)),
                         dict(api_key_file=str(target)), {})
    assert [m.api_key for m in load_config(path).models] == [key.decode(), key.decode(), None]
    assert target.read_bytes() == key + suffix


def test_service_freezes_secrets_and_omits_them_from_repr_and_display(tmp_path):
    """P-CFG-015, P-CFG-016, P-CFG-017, P-CFG-018"""
    keyfile = tmp_path / "SENTINEL_DIR" / "SENTINEL_FILE"
    keyfile.parent.mkdir()
    keyfile.write_bytes(b"SENTINEL_KEY_V1")
    path = _write_models(tmp_path, dict(engine="basalt", api_key="SENTINEL_INLINE"),
                         dict(api_key_file=str(keyfile)), {})
    frozen = load_config(path)
    keyfile.write_bytes(b"SENTINEL_KEY_V2")
    assert load_config(path).models[1].api_key == "SENTINEL_KEY_V2"
    keyfile.unlink()
    with pytest.raises(ConfigError) as missing:
        load_config(path)
    assert not missing.value.__context__
    path.unlink()
    assert [m.api_key for m in frozen.models] == ["SENTINEL_INLINE", "SENTINEL_KEY_V1", None]
    with pytest.raises(FrozenInstanceError):
        frozen.models[0].api_key = "replacement"
    display = build_metadata(frozen, hostname="host", system="Ubuntu")
    for value in (frozen, *frozen.models, display, missing.value):
        assert "SENTINEL" not in str(value) + repr(value)
        assert not hasattr(value, "api_key_file")
    assert len(display.models) == 3
    for model in display.models:
        assert not {"api_key", "api_key_file", "engine"} & vars(model).keys()
