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
