"""Layer-model prerequisites of the TTML Studio."""
from marea.lab import env
from marea.ui.ttml_studio.prereq import prerequisites


def test_missing_layer_validation_names_the_asset_and_actual_lab_path(tmp_path, monkeypatch):
    root = tmp_path / 'custom-lab'
    audio = tmp_path / 'audio.wav'
    audio.write_bytes(b'x')
    monkeypatch.setattr(env, 'is_installed', lambda root: True)
    monkeypatch.setattr(env, 'hf_model_ready', lambda *args: True)
    monkeypatch.setattr(env, 'separation_installed', lambda root: True)
    monkeypatch.setattr(env, 'separator_model_ready', lambda root, filename=env.SEPARATION_MODEL: filename != env.KARAOKE_MODEL)
    message = prerequisites(root, lang='es', separate=True, audio=audio, karaoke=True, asr=True)
    assert env.KARAOKE_MODEL in message
    assert str(root / 'separator-models') in message
    assert 'Turn off' in message
    assert prerequisites(root, lang='es', separate=True, audio=audio, karaoke=False, asr=True) is None
