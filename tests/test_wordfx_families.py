"""The four letter families (life, photo, water, flight): their triggers, and the effects each one draws."""
import pytest

from marea.model.lyrics import Line, Lyrics, Syllable
from marea.render.letterfx import standard_recipe
from marea.wordfx.library import load
from marea.wordfx.matcher import match_lyrics

LIB = load()

TRIGGERS = {
    "growth": "viviste viva esencial floreció renaciste alive essential essence",
    "healing": "curaste aliviaste sanaste healed relief",
    "photo": "Fotografía enfócame desenfoque desenfocado cámara retrato photographs pictures unfocus blurred snapshot",
    "water": "olas fuentes lluvias tsunami waves raining rivers fountains ocean",
    "air": "volando voló vuela alas talarias elevarse despegamos flying flew wings soaring",
}


def lyric(text: str, step: int = 600) -> Lyrics:
    words = text.split()
    syllables = [Syllable(w, 1000 + step * i, 1000 + step * i + step - 100, word_end=True) for i, w in enumerate(words)]
    return Lyrics([Line(1000, 1000 + step * len(words), syllables=syllables)])


def matches(text: str):
    return list(match_lyrics(lyric(text), LIB).values())


@pytest.mark.parametrize("category, word", [(c, w) for c, words in TRIGGERS.items() for w in words.split()])
def test_inflected_and_accented_forms_reach_their_category(category, word):
    (match,) = matches(word)
    assert category in match.categories


@pytest.mark.parametrize("text", ["to live", "wanna live", "live forever", "living again", "let me live"])
def test_live_triggers_only_where_it_means_being_alive(text):
    (match,) = matches(text)
    assert "growth" in match.categories


def test_take_off_is_flight_and_me_rio_is_laughter():
    assert "air" in matches("take off")[0].categories
    assert "water" in matches("el río")[0].categories
    assert not matches("me río")


def recipe(text: str):
    found = matches(text)
    return standard_recipe(found[0].categories, text.split()[-1], found[0].lemma) if found else None


@pytest.mark.parametrize("text", "vivir viviste vida vive esencia esencial curaste aliviaste sanaste respirando floreció renacer "
                         "life alive healed relief breathe breathing blooming essence".split())
def test_life_words_grow_leaves(text):
    assert recipe(text) == "leaf"


@pytest.mark.parametrize("text", ["crecer", "voz", "paz", "no puedo respirar", "we live", "libertad"])
def test_neighbouring_words_keep_their_own_look(text):
    assert recipe(text) != "leaf"
