"""Whisper writes video credits over silence; they must not reach the draft, and real lyrics must."""
import pytest

from sidecar.layers import is_whisper_credit


@pytest.mark.parametrize("text", ["¡Suscríbete al canal!", "Gracias por ver el video.", "¡Suscríbete! ¡Suscríbete!",
                                  "Subtítulos realizados por la comunidad de Amara.org", "Thanks for watching!"])
def test_credits_are_dropped(text):
    assert is_whisper_credit(text)


@pytest.mark.parametrize("text", ["Gracias por verme así", "Suscríbete a mis besos", "¡Gracias!", "Thank you for the music", ""])
def test_lyrics_are_kept(text):
    assert not is_whisper_credit(text)
