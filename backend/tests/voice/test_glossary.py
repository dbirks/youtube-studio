"""Glossary expansion and written -> spoken span mapping."""

from studio.voice.glossary import Glossary

GLOSSARY = Glossary.from_pairs(
    [
        ("PLE", "P L E"),
        ("FP8", "F P eight"),
        ("INT4", "I N T four"),
        ("KV cache", "K V cache"),
        ("n-gram", "n gram"),
        ("Gemma 3n", "Gemma three n"),
        ("2.5 GB", "two point five gigabytes"),
    ]
)


def test_single_word_expansion():
    expansion = GLOSSARY.expand("The PLE weights are small.")
    assert expansion.spoken_text == "The P L E weights are small."
    assert len(expansion.spans) == len("The PLE weights are small.".split())


def test_multi_word_term_expansion_and_even_split():
    expansion = GLOSSARY.expand("The KV cache holds it.")
    assert expansion.spoken_text == "The K V cache holds it."
    # "KV cache" -> spoken "K V cache": 2 written words, 3 spoken tokens.
    kv_span = expansion.spans[1]
    cache_span = expansion.spans[2]
    assert (kv_span.spoken_start, kv_span.spoken_end) == (1, 3)  # K V
    assert (cache_span.spoken_start, cache_span.spoken_end) == (3, 4)  # cache
    assert kv_span.matched_entry == "KV cache"
    assert expansion.matched_written_indices == frozenset({1})


def test_number_unit_term():
    expansion = GLOSSARY.expand("About 2.5 GB of weights.")
    assert expansion.spoken_text == "About two point five gigabytes of weights."


def test_unmatched_text_passes_through():
    expansion = GLOSSARY.expand("DeepSeek uses per-layer embeddings.")
    assert expansion.spoken_text == "DeepSeek uses per-layer embeddings."
    assert expansion.matched_written_indices == frozenset()


def test_matching_ignores_case():
    expansion = GLOSSARY.expand("the ple is lowercase here")
    assert expansion.spoken_text == "the P L E is lowercase here"


def test_spans_cover_every_written_word_exactly_once():
    expansion = GLOSSARY.expand("The FP8 KV cache for Gemma 3n is 2.5 GB.")
    written = "The FP8 KV cache for Gemma 3n is 2.5 GB.".split()
    assert len(expansion.spans) == len(written)
    for index, span in enumerate(expansion.spans):
        assert span.written_index == index
        assert span.written_surface == written[index]
        assert 0 <= span.spoken_start < span.spoken_end <= len(expansion.spoken_text.split())


def test_longest_phrase_wins():
    glossary = Glossary.from_pairs([("KV", "K V"), ("KV cache", "Kay Vee cache")])
    expansion = glossary.expand("The KV cache works.")
    assert expansion.spoken_text == "The Kay Vee cache works."


# --- default glossary ------------------------------------------------------------

from studio.voice.glossary import (  # noqa: E402
    default_glossary_path,
    load_default_glossary,
)


def test_default_glossary_loads_with_all_required_terms():
    glossary = load_default_glossary()
    written = {entry.written for entry in glossary.entries}
    required = {
        "Engram",
        "PLE",
        "KV",
        "FP8",
        "INT4",
        "MoE",
        "GPU",
        "CPU",
        "SSD",
        "RAM",
        "API",
        "LLM",
        "TTS",
        "GB",
        "KB",
        "MB",
        "Qwen",
        "DeepSeek",
        "n-gram",
    }
    assert required <= written


def test_default_glossary_engram_heard_as_ngram_is_reviewed():
    glossary = load_default_glossary()
    entry = glossary.entry_for_written("Engram")
    assert entry is not None
    assert entry.spoken == "En-gram"
    assert "n-gram" in entry.heard_as


def test_default_glossary_expansion_works():
    glossary = load_default_glossary()
    expansion = glossary.expand("The Engram and the KV cache and the PLE.")
    assert "En-gram" in expansion.spoken_text
    assert "K V" in expansion.spoken_text
    assert "P L E" in expansion.spoken_text


def test_load_default_glossary_custom_path(tmp_path):
    import json

    path = tmp_path / "g.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "entries": [
                    {"written": "Foo", "spoken": "F O O", "heard_as": ["fo"], "note": "test"},
                ],
            }
        )
    )
    glossary = load_default_glossary(path)
    entry = glossary.entry_for_written("foo")
    assert entry.spoken == "F O O"
    assert entry.heard_as == ("fo",)
    assert entry.note == "test"


def test_load_default_glossary_rejects_incomplete_entry(tmp_path):
    import json

    import pytest

    path = tmp_path / "g.json"
    path.write_text(json.dumps({"entries": [{"written": "Foo"}]}))
    with pytest.raises(ValueError):
        load_default_glossary(path)


def test_default_glossary_path_is_shipped():
    assert default_glossary_path().exists()
