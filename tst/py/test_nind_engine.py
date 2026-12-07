"""End-to-end tests for nind_engine.py: NindIndexer writes a small corpus to
real .nindlexiconindex/.nindtermindex/.nindlocalindex files, and NindEngine
reads them back through the public search API.

This is the same path exercised manually while debugging the original
AttributeError/format bugs in nind_engine.py; these tests pin that behaviour
down permanently.
"""
import math
import os
import time

import pytest

from nind.nind_engine import NindEngine, NindIndexer


def make_corpus(tmp_path):
    """3 documents with a known, hand-countable vocabulary:
    doc 0: "cat cat dog" (length 3)
    doc 1: "dog dog dog" (length 3)
    doc 2: "bird"        (length 1)
    """
    contents = ["cat cat dog", "dog dog dog", "bird"]
    paths = []
    for i, text in enumerate(contents):
        path = tmp_path / f"doc{i}.txt"
        path.write_text(text, encoding="utf-8")
        paths.append(str(path))
    return paths


@pytest.fixture
def engine(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    file_paths = make_corpus(docs_dir)

    indexer = NindIndexer(index_dir=str(index_dir), prefix="corpus")
    indexer.index_files(file_paths)
    return NindEngine(str(index_dir))


def test_total_docs_and_avg_doc_len(engine):
    assert engine.total_docs == 3
    assert engine.avg_doc_len == pytest.approx(7 / 3)


def test_get_term_id_known_and_unknown_words(engine):
    assert engine.get_term_id("cat") != 0
    assert engine.get_term_id("dog") != 0
    assert engine.get_term_id("bird") != 0
    assert engine.get_term_id("cat") != engine.get_term_id("dog") != engine.get_term_id("bird")
    assert engine.get_term_id("fish") == 0


def test_term_frequency_per_document(engine):
    assert engine.get_tf("cat", 0) == 2
    assert engine.get_tf("dog", 0) == 1
    assert engine.get_tf("dog", 1) == 3
    assert engine.get_tf("bird", 2) == 1
    assert engine.get_tf("cat", 1) == 0
    assert engine.get_tf("fish", 0) == 0


def test_document_frequency(engine):
    assert engine.get_df("dog") == 2      # appears in doc 0 and doc 1
    assert engine.get_df("cat") == 1
    assert engine.get_df("bird") == 1
    assert engine.get_df("fish") == 0


def test_document_length(engine):
    assert engine.get_doc_len(0) == 3
    assert engine.get_doc_len(1) == 3
    assert engine.get_doc_len(2) == 1


def test_search_ranks_higher_term_frequency_first_at_equal_doc_length(engine):
    # doc 0 and doc 1 have the same length and the same idf("dog"); only the
    # term frequency differs (1 vs 3), so BM25 must rank doc 1 first.
    results = engine.search("dog")
    doc_ids = [doc_id for doc_id, _ in results]
    assert doc_ids == [1, 0]
    assert results[0][1] > results[1][1] > 0


def test_search_single_matching_document(engine):
    results = engine.search("cat")
    assert [doc_id for doc_id, _ in results] == [0]
    assert results[0][1] > 0


def test_search_unknown_term_returns_no_results(engine):
    assert engine.search("fish") == []


def test_search_multi_term_query_excludes_non_matching_documents(engine):
    results = engine.search("dog cat")
    doc_ids = {doc_id for doc_id, _ in results}
    assert doc_ids == {0, 1}      # doc 2 ("bird") matches neither term
    assert all(score > 0 for _, score in results)



def same_results(got, expected, rel=1e-9):
    """The native search's results against the Python formula's: the same documents, scores
    equal to rounding (the native scorer computes the same formula, not the same operations);
    documents whose scores tie to rounding may come in either order."""
    if len(got) != len(expected):
        return False
    close = lambda a, b: abs(a - b) <= rel * max(1.0, abs(b))
    if not all(close(g[1], e[1]) for g, e in zip(got, expected)):
        return False
    i = 0
    while i < len(expected):
        j = i + 1
        while j < len(expected) and close(expected[j][1], expected[i][1]):
            j += 1
        if {d for d, _ in got[i:j]} != {d for d, _ in expected[i:j]}:
            return False
        i = j
    return True

def test_search_respects_top_k(engine):
    results = engine.search("dog", top_k=1)
    assert len(results) == 1


def test_search_bm25_parameters(engine):
    # the defaults are those of bm25_score
    assert same_results(engine.search("dog cat"), [(d, engine.bm25_score("dog cat", d)) for d, _ in engine.search("dog cat")])
    for k1, b in ((0.9, 0.4), (1.2, 0.0), (2.0, 1.0)):
        results = engine.search("dog cat", k1=k1, b=b)
        assert same_results(results, [(d, engine.bm25_score("dog cat", d, k1=k1, b=b)) for d, _ in results])
        assert {d for d, _ in results} == {0, 1}
    # b = 0: no length normalization; k1 = 0: term frequency ignored, docs 0 and 1 tie on "dog"
    assert [s for _, s in engine.search("dog", k1=0.0, b=0.0)] == pytest.approx([engine.bm25_score("dog", 0, k1=0.0, b=0.0)] * 2, rel=1e-9)
    # the per-document length normalization is cached for the last (k1, b): switching back and forth
    for k1, b in ((1.5, 0.75), (0.9, 0.4), (1.5, 0.75), (1.5, 0.4), (0.9, 0.4)) * 2:
        results = engine.search("dog cat bird", k1=k1, b=b)
        assert same_results(results, [(d, engine.bm25_score("dog cat bird", d, k1=k1, b=b)) for d, _ in results]), (k1, b)


def test_underlying_files_are_structurally_consistent(engine):
    # (the files are format v2: the structural analysis through nind._native; the Python
    # per-format diagnostics, format v1 only, are tested on the v1 golden files)
    engine.lexicon.analyseFichierIndex(False)   # raises on inconsistency
    assert engine.term_index.analyseFichierIndex(False) is True
    assert engine.local_index.analyseFichierIndex(False) is True


def test_indexing_into_a_missing_directory_reports_the_missing_lexicon(tmp_path):
    with pytest.raises(FileNotFoundError):
        NindEngine(str(tmp_path))   # empty directory, no .nindlexiconindex


@pytest.mark.parametrize("text, expected_tokens", [
    ("AuthenticationManager", ["Authentication", "Manager"]),
    ("snake_case_word", ["snake", "case", "word"]),
    ("term123", ["term", "123"]),
    ("XMLHttpRequest", ["XML", "Http", "Request"]),
    ("", []),
])
def test_tokenize_splits_identifiers_like_source_code(text, expected_tokens):
    # tokenize() doesn't use any instance state, so it can be exercised
    # without a real index directory.
    engine = NindEngine.__new__(NindEngine)
    assert engine.tokenize(text) == expected_tokens


def test_indexer_handles_term_repeated_over_255_times(tmp_path):
    # the local index stores at most 255 positions per entry: longer runs are split, not rejected
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    doc = tmp_path / "doc.txt"
    doc.write_text("self " * 600 + "other", encoding="utf-8")
    NindIndexer(index_dir=str(index_dir), prefix="corpus").index_files([str(doc)])
    engine = NindEngine(str(index_dir))
    assert engine.get_tf("self", 0) == 600
    assert engine.get_doc_len(0) == 601


def test_index_files_replaces_an_existing_index(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_text("cat dog", encoding="utf-8")
    second.write_text("bird fish", encoding="utf-8")
    indexer = NindIndexer(index_dir=str(index_dir), prefix="corpus")
    indexer.index_files([str(first)])
    indexer.index_files([str(second)])
    engine = NindEngine(str(index_dir))
    assert engine.total_docs == 1
    assert engine.get_term_id("cat") == 0
    assert engine.get_tf("bird", 0) == 1


#: Files of one generation of an index written by NindIndexer (with a local index).
INDEX_FILES = ["corpus.ninddoclengths", "corpus.nindlexiconindex", "corpus.nindlocalindex", "corpus.nindmeta",
               "corpus.nindtermindex", "generation.lock"]


def generations(index_dir):
    return sorted(p for p in index_dir.iterdir() if p.is_dir())


def index_files_of(index_dir):
    """Files of the only generation of index_dir (checking it's the published one)."""
    [generation] = generations(index_dir)
    assert (index_dir / "corpus.CURRENT").read_text().strip() == generation.name
    return sorted(p.name for p in generation.iterdir())


SHARDED_TEXTS = ["cat cat dog", "dog dog dog", "bird", "cat bird fish", "fish fish",
                 "dog cat", "eel", "cat dog bird fish eel"]


def build_engine(tmp_path, name, texts, **kwargs):
    index_dir = tmp_path / name
    index_dir.mkdir()
    paths = []
    for i, text in enumerate(texts):
        path = tmp_path / ("%s-doc%d.txt" % (name, i))
        path.write_text(text, encoding="utf-8")
        paths.append(str(path))
    NindIndexer(index_dir=str(index_dir), prefix="corpus").index_files(paths, **kwargs)
    return NindEngine(str(index_dir))


@pytest.mark.parametrize("shards", [2, 3, 20])
def test_sharded_index_equals_direct_index(tmp_path, shards):
    direct = build_engine(tmp_path, "direct", SHARDED_TEXTS)
    sharded = build_engine(tmp_path, "sharded", SHARDED_TEXTS, shards=shards, workers=2)
    assert sharded.total_docs == direct.total_docs == len(SHARDED_TEXTS)
    assert sharded.avg_doc_len == pytest.approx(direct.avg_doc_len)
    for term in ["cat", "dog", "bird", "fish", "eel", "unknown"]:
        assert sharded.get_df(term) == direct.get_df(term)
        for doc_id in range(len(SHARDED_TEXTS)):
            assert sharded.get_tf(term, doc_id) == direct.get_tf(term, doc_id)
    for doc_id in range(len(SHARDED_TEXTS)):
        assert sharded.get_doc_len(doc_id) == direct.get_doc_len(doc_id)
    for query in ["cat", "dog fish", "eel bird"]:
        assert sharded.search(query) == pytest.approx(direct.search(query))
    # they stay segments; their temporary directory is removed
    files = index_files_of(tmp_path / "sharded")
    assert "corpus.nindsegments" in files and not [f for f in files if f.startswith(".shards-")]
    assert len(sharded._snapshot.index.segments()) == min(shards, len(SHARDED_TEXTS))
    # or merged into one standard index: the shards were built in a temporary directory inside the
    # new generation, and removed
    merged = build_engine(tmp_path, "merged", SHARDED_TEXTS, shards=shards, workers=2, merge=True)
    for query in ["cat", "dog fish", "eel bird"]:
        assert merged.search(query) == pytest.approx(direct.search(query))
    assert index_files_of(tmp_path / "merged") == \
        INDEX_FILES


def write_texts(directory, texts):
    directory.mkdir(exist_ok=True)
    paths = []
    for i, text in enumerate(texts):
        path = directory / ("doc%d.txt" % i)
        path.write_text(text, encoding="utf-8")
        paths.append(str(path))
    return paths


def test_engine_keeps_working_across_rebuilds_and_switches_by_itself(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    indexer.index_files(write_texts(tmp_path / "v1", ["cat dog", "dog"]))
    engine = NindEngine(str(index_dir))
    assert engine.get_df("dog") == 2

    indexer.index_files(write_texts(tmp_path / "v2", ["bird", "bird fish", "fish"]))
    # no reopen needed: the next call answers from the new build
    assert engine.total_docs == 3
    assert engine.get_df("dog") == 0
    assert engine.get_df("fish") == 2
    # and the previous generation was deleted, since nobody was opening it
    assert index_files_of(index_dir) == INDEX_FILES


def test_objects_taken_from_an_engine_keep_reading_their_build_after_a_rebuild(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    indexer.index_files(write_texts(tmp_path / "v1", ["cat dog", "dog"]))
    old_term_index = NindEngine(str(index_dir)).term_index
    old_lexicon = NindEngine(str(index_dir)).lexicon
    indexer.index_files(write_texts(tmp_path / "v2", ["bird"]))
    # its generation is gone from the directory, but its open files still read (POSIX)
    dog = old_lexicon.donneIdentifiant(["dog"])
    assert sum(len(cg.documents) for cg in old_term_index.donneListeTermesCG(dog)) == 2


def test_failed_indexing_leaves_the_published_index_untouched(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    indexer.index_files(write_texts(tmp_path / "v1", ["cat dog", "dog"]))
    engine = NindEngine(str(index_dir))
    before = index_files_of(index_dir)
    with pytest.raises(FileNotFoundError):
        indexer.index_files([str(tmp_path / "missing.txt")])
    assert index_files_of(index_dir) == before          # failed generation removed, CURRENT unchanged
    assert engine.get_df("dog") == 2
    assert NindEngine(str(index_dir)).get_df("dog") == 2


def test_concurrent_indexing_of_the_same_index_is_serialized(tmp_path):
    import threading
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    words = ["alpha", "beta", "gamma", "delta"]
    corpora = [write_texts(tmp_path / ("v%d" % i), [words[i]] * (i + 1)) for i in range(4)]
    errors = []

    def build(paths):
        try:
            NindIndexer(str(index_dir), prefix="corpus").index_files(paths, workers=1)
        except Exception as e:      # pragma: no cover - reported below
            errors.append(e)

    threads = [threading.Thread(target=build, args=(paths,)) for paths in corpora]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    # exactly one complete build is published: whichever ran last
    engine = NindEngine(str(index_dir))
    assert engine.total_docs in (1, 2, 3, 4)
    assert engine.get_df(words[engine.total_docs - 1]) == engine.total_docs
    assert len(generations(index_dir)) == 1


def test_engine_is_safe_from_several_threads_during_rebuilds(tmp_path):
    import threading
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    small = write_texts(tmp_path / "small", ["cat dog"] * 3)
    large = write_texts(tmp_path / "large", ["cat dog"] * 7)
    indexer.index_files(small)
    engine = NindEngine(str(index_dir))
    stop = threading.Event()
    errors = []

    def query():
        while not stop.is_set():
            try:
                # every answer comes from one complete build: 3 or 7 documents, never a mix
                results = engine.search("cat")
                assert len(results) in (3, 7)
                assert engine.get_df("dog") in (3, 7)
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)
                return

    readers = [threading.Thread(target=query) for _ in range(4)]
    for t in readers:
        t.start()
    for i in range(6):
        indexer.index_files(large if i % 2 == 0 else small)
    stop.set()
    for t in readers:
        t.join()
    assert errors == []
    assert engine.total_docs == 3


def test_index_in_the_flat_layout_of_older_versions_is_read_then_replaced(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    # an index written before generations existed: flat files in index_dir
    old = NindIndexer(str(index_dir), prefix="corpus")
    old._write_index([old._tokenize_file(p) for p in write_texts(tmp_path / "v1", ["cat dog", "dog"])],
                     0, str(index_dir / "corpus"))
    # older versions wrote neither the metadata nor the document lengths: read from the local index
    os.remove(str(index_dir / "corpus.nindmeta")) if (index_dir / "corpus.nindmeta").exists() else None
    os.remove(str(index_dir / "corpus.ninddoclengths"))
    engine = NindEngine(str(index_dir))
    assert engine.get_df("dog") == 2

    NindIndexer(str(index_dir), prefix="corpus").index_files(write_texts(tmp_path / "v2", ["bird"]))
    assert engine.get_df("bird") == 1                       # switched to the published generation
    assert not list(index_dir.glob("corpus.nind*"))         # flat files of the old index removed
    assert NindEngine(str(index_dir)).total_docs == 1


def test_engine_needs_a_prefix_only_when_several_indexes_share_a_directory(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    NindIndexer(str(index_dir), prefix="a").index_files(write_texts(tmp_path / "a", ["cat"]))
    NindIndexer(str(index_dir), prefix="b").index_files(write_texts(tmp_path / "b", ["dog", "dog"]))
    with pytest.raises(ValueError):
        NindEngine(str(index_dir))
    assert NindEngine(str(index_dir), prefix="a").get_df("cat") == 1
    assert NindEngine(str(index_dir), prefix="b").total_docs == 2
    with pytest.raises(FileNotFoundError):
        NindEngine(str(tmp_path / "a"))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork semantics")
def test_a_killed_writer_never_leaves_its_index_locked(tmp_path):
    # the writer forks a child (as its worker pools do) then dies mid-build:
    # the child outlives it but must not keep the index locked
    import subprocess
    import sys
    import textwrap
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    NindIndexer(str(index_dir), prefix="corpus").index_files(write_texts(tmp_path / "v1", ["cat dog", "dog"]))
    script = textwrap.dedent("""
        import os, signal, sys, time
        from nind._index_store import IndexStore
        with IndexStore(sys.argv[1], "corpus").new_generation():
            if os.fork() == 0:
                time.sleep(60)
                os._exit(0)
            os.kill(os.getpid(), signal.SIGKILL)
    """)
    subprocess.run([sys.executable, "-c", script, str(index_dir)], timeout=60)
    # the killed build's generation is still there, unpublished; the old index is intact
    assert len(generations(index_dir)) == 2
    assert NindEngine(str(index_dir)).get_df("dog") == 2
    started = time.monotonic()
    NindIndexer(str(index_dir), prefix="corpus").index_files(write_texts(tmp_path / "v2", ["bird"]))
    assert time.monotonic() - started < 10       # didn't wait for the orphan
    assert NindEngine(str(index_dir)).get_df("bird") == 1
    assert len(generations(index_dir)) == 1      # the killed build's leftover was deleted


# ---- incremental indexing ------------------------------------------------------

def assert_same_index(engine, expected, terms, doc_ids):
    assert engine.total_docs == expected.total_docs
    assert engine.avg_doc_len == pytest.approx(expected.avg_doc_len)
    for term in terms:
        assert engine.get_df(term) == expected.get_df(term), term
        for doc_id in doc_ids:
            assert engine.get_tf(term, doc_id) == expected.get_tf(term, doc_id), (term, doc_id)
    for doc_id in doc_ids:
        assert engine.get_doc_len(doc_id) == expected.get_doc_len(doc_id)
    for query in ["cat", "dog fish", "eel bird", "unknown"]:
        assert engine.search(query) == pytest.approx(expected.search(query))


INCREMENTAL_TERMS = ["cat", "dog", "bird", "fish", "eel", "unknown"]


def test_files_indexed_one_by_one_equal_a_full_build(tmp_path):
    expected = build_engine(tmp_path, "direct", SHARDED_TEXTS)
    index_dir = tmp_path / "incremental"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    paths = write_texts(tmp_path / "docs", SHARDED_TEXTS)
    # starts without any index: the first file creates it
    assert [indexer.add_file(path) for path in paths] == list(range(len(paths)))
    assert_same_index(NindEngine(str(index_dir)), expected, INCREMENTAL_TERMS, range(len(paths)))
    # one generation, of segments
    assert "corpus.nindsegments" in index_files_of(index_dir)
    # and merged into one
    engine = NindEngine(str(index_dir))
    assert indexer.force_merge().segments_nb == 1
    assert_same_index(engine, expected, INCREMENTAL_TERMS, range(len(paths)))
    assert engine.term_index is not None and engine.get_term_id("cat") != 0


def test_files_added_to_an_index_built_by_index_files(tmp_path):
    expected = build_engine(tmp_path, "direct", SHARDED_TEXTS)
    index_dir = tmp_path / "incremental"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    paths = write_texts(tmp_path / "docs", SHARDED_TEXTS)
    indexer.index_files(paths[:3])
    engine = NindEngine(str(index_dir))
    assert engine.total_docs == 3
    assert indexer.add_files(paths[3:5]) == [3, 4]
    with indexer.update() as update:
        for path in paths[5:]:
            update.add_file(path)
        # nothing is visible before the update ends
        assert engine.total_docs == 5
    # the engine switches to the update by itself
    assert_same_index(engine, expected, INCREMENTAL_TERMS, range(len(paths)))


def test_documents_are_replaced_and_removed(tmp_path):
    index_dir = tmp_path / "incremental"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    with indexer.update() as update:
        assert update.add_text("cat cat dog") == 0
        assert update.add_text("dog fish") == 1
        assert update.add_text("bird", doc_id=10) == 10
        assert update.add_text("eel") == 11
    engine = NindEngine(str(index_dir))
    assert engine.total_docs == 4
    # replace document 0, remove 1 and 10
    with indexer.update() as update:
        update.add_text("fish fish fish", doc_id=0)
        assert update.remove(1)
        assert update.remove(10)
        assert not update.remove(10)
        assert not update.remove(5)
        # added then removed in the same update: never stored
        assert update.add_text("whale") == 12
        assert update.remove(12)
    assert engine.total_docs == 2
    assert engine.get_df("cat") == 0 and engine.get_df("dog") == 0 and engine.get_df("bird") == 0
    assert engine.get_df("whale") == 0
    assert engine.get_tf("fish", 0) == 3 and engine.get_df("fish") == 1
    assert engine.get_tf("eel", 11) == 1
    assert engine.get_doc_len(0) == 3
    assert [doc_id for doc_id, _ in engine.search("fish eel")] == [0, 11]
    assert indexer.remove_documents([0, 0, 3]) == [True, False, False]
    assert engine.total_docs == 1
    # new ids follow the highest one still in the index
    assert indexer.add_file(write_texts(tmp_path / "more", ["cat"])[0]) == 12


def test_failed_or_empty_update_publishes_nothing(tmp_path):
    index_dir = tmp_path / "incremental"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    with indexer.update():
        pass
    assert list(index_dir.iterdir()) == [index_dir / "corpus.lock"]
    indexer.add_files(write_texts(tmp_path / "docs", ["cat dog", "dog"]))
    published = (index_dir / "corpus.CURRENT").read_text()
    with pytest.raises(ZeroDivisionError):
        with indexer.update() as update:
            update.add_text("bird")
            1 / 0
    with indexer.update() as update:
        assert not update.remove(7)
    assert (index_dir / "corpus.CURRENT").read_text() == published
    engine = NindEngine(str(index_dir))
    assert engine.total_docs == 2 and engine.get_df("bird") == 0
    assert len(generations(index_dir)) == 1
    with pytest.raises(RuntimeError):
        update.add_text("outside")


def test_updates_cost_what_they_change_and_segments_stay_few(tmp_path, monkeypatch):
    from nind.nind_engine import IndexUpdate
    monkeypatch.setattr(IndexUpdate, "MERGE_FACTOR", 3)
    index_dir = tmp_path / "incremental"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    words = ["w%c%c" % (a, b) for a in "abcdefgh" for b in "abcdefgh"]
    texts = [" ".join(words[i:i + 5]) for i in range(0, len(words), 4)]
    merges = 0
    for text in texts:
        with indexer.update() as update:
            update.add_text(text)
        merges += update.stats.merges_nb
        # (3 tiers at most here, each with less than the factor)
        assert update.stats.segments_nb <= 6
    assert merges > 0
    expected = build_engine(tmp_path, "direct", texts)
    assert_same_index(NindEngine(str(index_dir)), expected, words[:3] + words[-3:] + ["unknown"], range(len(texts)))


def test_an_update_leaves_the_published_segments_files_as_they_are(tmp_path):
    index_dir = tmp_path / "incremental"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    indexer.add_files(write_texts(tmp_path / "docs", ["cat dog", "dog", "bird", "fish", "eel"]))
    engine = NindEngine(str(index_dir))
    before = engine._snapshot.index.segments()[0]
    inode = os.stat(before.base + ".nindtermindex").st_ino
    with indexer.update() as update:
        update.remove(1)
        update.add_text("whale")
    assert engine.total_docs == 5
    segments = engine._snapshot.index.segments()
    assert len(segments) == 2 and segments[0].name == before.name and segments[0].deleted_nb == 1
    # the same file, linked in the new generation; the old generation is gone
    assert os.stat(segments[0].base + ".nindtermindex").st_ino == inode
    assert len(generations(index_dir)) == 1
    assert engine.search("dog") and [d for d, _ in engine.search("dog")] == [0]
    assert engine.get_df("dog") == 1


# -- JSON Lines input -----------------------------------------------------------

def write_jsonl(path, records, blank_lines=False):
    import json
    with open(path, "w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record) + "\n")
            if blank_lines:
                f.write("\n")
    return str(path)


def assert_same_corpus(engine, direct, n_docs, terms):
    assert engine.total_docs == direct.total_docs == n_docs
    assert engine.avg_doc_len == pytest.approx(direct.avg_doc_len)
    for term in terms:
        assert engine.get_df(term) == direct.get_df(term)
        for doc_id in range(n_docs):
            assert engine.get_tf(term, doc_id) == direct.get_tf(term, doc_id)


def test_index_jsonl_equals_index_files(tmp_path):
    direct = build_engine(tmp_path, "direct", SHARDED_TEXTS)
    records = [{"id": "d%d" % (100 + i), "contents": text} for i, text in enumerate(SHARDED_TEXTS)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records, blank_lines=True)
    index_dir = tmp_path / "jsonl"
    index_dir.mkdir()
    ids = NindIndexer(str(index_dir), prefix="corpus").index_jsonl(path)
    assert ids == [record["id"] for record in records]
    assert_same_corpus(NindEngine(str(index_dir)), direct, len(SHARDED_TEXTS),
                      ["cat", "dog", "bird", "fish", "eel", "unknown"])


def test_index_jsonl_limit_and_custom_fields(tmp_path):
    records = [{"docid": i, "text": text} for i, text in enumerate(SHARDED_TEXTS)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records, blank_lines=True)
    index_dir = tmp_path / "jsonl"
    index_dir.mkdir()
    ids = NindIndexer(str(index_dir)).index_jsonl(path, id_field="docid", text_field="text", limit=3)
    assert ids == [0, 1, 2]
    engine = NindEngine(str(index_dir))
    assert engine.total_docs == 3
    assert engine.get_df("fish") == 0          # only in records past the limit
    assert engine.get_df("dog") == 2


def test_index_jsonl_in_parallel_parts(tmp_path, monkeypatch):
    # many parts, some lines longer than a part: every record is read exactly once, in order
    def tag(i):     # one distinct, letters-only word per record (the tokenizer splits digits off)
        return "tag" + "".join("abcdefghij"[int(c)] for c in str(i))
    texts = ["%s common %s" % (tag(i), "pad " * (i % 50)) for i in range(400)]
    records = [{"id": "d%d" % i, "contents": text} for i, text in enumerate(texts)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    monkeypatch.setattr(NindIndexer, "JSONL_PARALLEL_MIN_BYTES", 0)
    index_dir = tmp_path / "jsonl"
    index_dir.mkdir()
    ids = NindIndexer(str(index_dir)).index_jsonl(path, workers=8, limit=399)
    assert ids == ["d%d" % i for i in range(399)]
    engine = NindEngine(str(index_dir))
    assert engine.get_df("common") == 399
    for i in (0, 1, 57, 398):
        assert engine.get_tf(tag(i), i) == 1
    assert engine.get_df(tag(399)) == 0


@pytest.mark.parametrize("shards", [2, 7, 1000])
def test_sharded_jsonl_equals_direct_jsonl(tmp_path, monkeypatch, shards):
    records = [{"id": "d%d" % i, "contents": "tag%s common %s" % ("abcdefghij"[i % 10], "pad " * (i % 50))}
               for i in range(400)]
    lines = [json.dumps(record) for record in records]
    lines[5:5] = ["", "   "]     # blank lines count for no document
    path = tmp_path / "corpus.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # shards parsed in several pieces
    monkeypatch.setattr(NindIndexer, "JSONL_SHARD_PIECE_BYTES", 512)
    (tmp_path / "direct").mkdir()
    (tmp_path / "sharded").mkdir()
    direct_ids = NindIndexer(str(tmp_path / "direct")).index_jsonl(str(path), limit=399, workers=1)
    ids = NindIndexer(str(tmp_path / "sharded")).index_jsonl(str(path), limit=399, workers=2, shards=shards)
    assert len(ids) == 399
    assert list(ids) == direct_ids
    assert ids == direct_ids and direct_ids == ids and ids != direct_ids[:-1]
    assert ids[7] == "d7" and ids[-1] == "d398" and ids[1:3] == ["d1", "d2"]
    with pytest.raises(IndexError):
        ids[399]
    direct, sharded = NindEngine(str(tmp_path / "direct")), NindEngine(str(tmp_path / "sharded"))
    assert sharded.total_docs == direct.total_docs == 399
    assert sharded.avg_doc_len == pytest.approx(direct.avg_doc_len)
    for doc_id in (0, 1, 57, 398):
        assert sharded.get_doc_len(doc_id) == direct.get_doc_len(doc_id)
        assert sharded.doc_name(doc_id) == direct.doc_name(doc_id)
    for query in ["taga", "common pad", "tagj pad"]:
        direct_results, sharded_results = direct.search(query, doc_names=True), sharded.search(query, doc_names=True)
        assert [name for name, _ in sharded_results] == [name for name, _ in direct_results]
        assert [score for _, score in sharded_results] == pytest.approx([score for _, score in direct_results])
    # a sound index, without the shards' files
    from nind import _native as native
    assert native.verify_index(sharded._snapshot.base, cross_check=True).ok
    assert not [entry for entry in os.listdir(os.path.dirname(sharded._snapshot.base)) if entry.startswith(".shards-")]


def test_sharded_jsonl_rejects_names_in_several_shards_and_keeps_previous_index(tmp_path):
    index_dir = tmp_path / "jsonl"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    indexer.index_jsonl(write_jsonl(tmp_path / "good.jsonl", [{"id": "a", "contents": "cat"}]))
    bad = write_jsonl(tmp_path / "bad.jsonl", [{"id": "same", "contents": "x" * 100}, {"id": "same", "contents": "y" * 100}])
    with pytest.raises(ValueError):
        indexer.index_jsonl(bad, shards=2, workers=2)
    assert NindEngine(str(index_dir), prefix="corpus").total_docs == 1


def test_jsonl_ranges_are_line_aligned(tmp_path):
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": i, "contents": "x" * (i * 7)} for i in range(30)])
    data = open(path, "rb").read()
    for pieces in (1, 2, 7, 64, 1000):
        ranges = NindIndexer._jsonl_ranges(path, len(data), pieces)
        assert ranges[0][0] == 0 and ranges[-1][1] == len(data)
        for (_, stop), (start, _) in zip(ranges, ranges[1:]):
            assert stop == start and data[start - 1:start] == b"\n"


def test_jsonl_sample_counts_or_estimates(tmp_path, monkeypatch):
    # 10 tokens a document, of 1 term (1 posting); 1 document of 4 tokens, 3 postings
    records = [{"id": "d%d" % i, "contents": "word " * 10} for i in range(400)] + [{"id": "x", "contents": "a b a c"}]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    indexer = NindIndexer(str(tmp_path))
    end = os.path.getsize(path)
    assert indexer._jsonl_sample(path, end, "id", "contents") == (4004, 401, 4004, 4, 403, 401)   # small: counted
    assert indexer._jsonl_sample(path, 0, "id", "contents") == (0, 0, 0, 0, 0, 0)
    monkeypatch.setattr(NindIndexer, "JSONL_SAMPLE_PIECES", 4)
    monkeypatch.setattr(NindIndexer, "JSONL_SAMPLE_BYTES", 300)
    sample = indexer._jsonl_sample(path, end, "id", "contents")
    assert sample.tokens == pytest.approx(4000, rel=0.05) and sample.documents == pytest.approx(400, rel=0.05)
    assert sample.postings == pytest.approx(400, rel=0.05)
    assert sample.sampled_tokens < 4000 and sample.sampled_terms in (1, 4)


def test_plan_jsonl_memory(tmp_path, monkeypatch):
    # a model of 16 KiB per token, nothing per document or term, 1 MiB per process: 4000 tokens,
    # 62.5 MiB
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": "d%d" % i, "contents": "word " * 10} for i in range(400)])
    end = os.path.getsize(path)
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_TOKEN", 16 << 10)
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_POSTING", 0)
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_DOCUMENT", 0)
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_TERM", 0)
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_PROCESS", 1 << 20)
    monkeypatch.setattr(NindIndexer, "MEMORY_GB_MARGIN", 1)
    indexer = NindIndexer(str(tmp_path))

    def plan(workers, shards, mib):
        shards, workers, postings_budget = indexer._plan_jsonl_memory(path, end, "id", "contents", workers, shards,
                                                                      mib / 1024)
        assert postings_budget == 0                     # nothing per posting: one pass
        return shards, workers
    need = 62.5
    assert plan(4, 1, 64) == (1, 4)                     # 62.5 + 1 MiB: direct
    assert plan(4, 10, 64) == (10, 4)                   # more shards than needed asked for: kept
    for workers, mib in ((2, 20), (4, 30), (4, 60), (8, 50)):
        shards, used = plan(workers, 1, mib)
        assert used == workers and shards >= 2
        assert 1 + workers * (1 + need / shards) <= mib                     # fits, beside this process
        assert shards == 2 or 1 + workers * (1 + need / (shards - 1)) > mib  # the fewest that fit
    shards, used = plan(8, 1, 6)                        # beside this process, 2 processes of 2 MiB
    assert used == 2 and 1 + used * (1 + need / shards) <= 6
    assert plan(8, 100, 6) == (100, 2)
    with pytest.raises(ValueError):
        plan(1, 1, 2.5)
    # the builds planned in a part of the budget
    monkeypatch.setattr(NindIndexer, "MEMORY_GB_MARGIN", 0.5)
    assert plan(4, 1, 128) == (1, 4) and plan(4, 1, 126)[0] > 1
    monkeypatch.undo()


def test_plan_jsonl_memory_builds_postings_in_passes(tmp_path, monkeypatch):
    # 1 MiB per posting, 1 MiB per process, nothing else: 400 documents of one term, 400 MiB of
    # postings, built in up to 4 passes before more shards
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": "d%d" % i, "contents": "word " * 10} for i in range(400)])
    for name, value in (("BUILD_BYTES_PER_TOKEN", 0), ("BUILD_BYTES_PER_POSTING", 1 << 20),
                        ("BUILD_BYTES_PER_DOCUMENT", 0), ("BUILD_BYTES_PER_TERM", 0),
                        ("BUILD_BYTES_PER_PROCESS", 1 << 20), ("MEMORY_GB_MARGIN", 1)):
        monkeypatch.setattr(NindIndexer, name, value)
    indexer = NindIndexer(str(tmp_path))

    def plan(mib):
        return indexer._plan_jsonl_memory(path, os.path.getsize(path), "id", "contents", 4, 1, mib / 1024)
    assert plan(402) == (1, 4, 0)                               # 400 + 1: direct, one pass
    assert plan(300) == (1, 4, 200 << 20)                       # 200 + 1: 2 passes
    assert plan(120) == (1, 4, 100 << 20)                       # 100 + 1: 4 passes
    # beside this process, 4 shards at a time of 400/s MiB of postings: 5 shards in 4 passes
    assert plan(90) == (5, 4, 20 << 20)                         # 1 + 4 * (1 + 80/4) = 85


def test_plan_jsonl_memory_counts_the_vocabulary(tmp_path, monkeypatch):
    # every token a new term: 1 MiB per term, nothing else but 1 MiB per process; 1000 terms of
    # which a shard over 1/s of them has 1000 * (1/s)^0.7
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": "d%d" % i, "contents": "w%s" % "".join(
        "abcdefghij"[int(c)] for c in str(i))} for i in range(1000)])
    for name, value in (("BUILD_BYTES_PER_TOKEN", 0), ("BUILD_BYTES_PER_POSTING", 0), ("BUILD_BYTES_PER_DOCUMENT", 0),
                        ("BUILD_BYTES_PER_TERM", 1 << 20), ("BUILD_BYTES_PER_PROCESS", 1 << 20),
                        ("MEMORY_GB_MARGIN", 1)):
        monkeypatch.setattr(NindIndexer, name, value)
    indexer = NindIndexer(str(tmp_path))
    shards, workers, _ = indexer._plan_jsonl_memory(path, os.path.getsize(path), "id", "contents", 2, 1, 400 / 1024)
    assert workers == 2

    def peak(parts):
        return 1 + 2 * (1000 * (1 / parts) ** 0.7 + 1)
    assert peak(shards) <= 400 < peak(shards - 1)


def test_index_jsonl_memory_budget_builds_segments(tmp_path, monkeypatch):
    records = [{"id": "d%d" % i, "contents": "tag%s common %s" % ("abcdefghij"[i % 10], "pad " * (i % 50))}
               for i in range(400)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    (tmp_path / "direct").mkdir()
    (tmp_path / "budget").mkdir()
    direct_ids = NindIndexer(str(tmp_path / "direct")).index_jsonl(path, workers=1)
    # 1 MiB per token: 10,600 tokens need 10.35 GiB; 2 builds at a time beside this process, in 2
    # GiB, 0.24 each for its process: 2 * 10.35 / (2 - 3 * 0.24) -> 17 segments
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_TOKEN", 1 << 20)
    monkeypatch.setattr(NindIndexer, "MEMORY_GB_MARGIN", 1)
    ids = NindIndexer(str(tmp_path / "budget")).index_jsonl(path, workers=2, memory_gb=2)
    assert ids == direct_ids
    direct, budget = NindEngine(str(tmp_path / "direct")), NindEngine(str(tmp_path / "budget"))
    assert len(budget._snapshot.index.segments()) == 17
    for query in ["taga", "common pad", "tagj pad"]:
        direct_results, budget_results = direct.search(query, doc_names=True), budget.search(query, doc_names=True)
        assert [name for name, _ in budget_results] == [name for name, _ in direct_results]
        assert [score for _, score in budget_results] == pytest.approx([score for _, score in direct_results])
    # within budget: built directly, one index
    (tmp_path / "fits").mkdir()
    monkeypatch.undo()
    NindIndexer(str(tmp_path / "fits")).index_jsonl(path, workers=2, memory_gb=1)
    assert len(NindEngine(str(tmp_path / "fits"))._snapshot.index.segments()) == 1
    # only postings, 3.5 times the budget: a direct build in 4 passes, the same files
    (tmp_path / "passes").mkdir()
    indexer = NindIndexer(str(tmp_path / "passes"))
    end = os.path.getsize(path)
    postings = indexer._jsonl_sample(path, end, "id", "contents").postings
    for name, value in (("BUILD_BYTES_PER_TOKEN", 0), ("BUILD_BYTES_PER_POSTING", 3.5 * 2 ** 30 / postings),
                        ("BUILD_BYTES_PER_DOCUMENT", 0), ("BUILD_BYTES_PER_TERM", 0), ("BUILD_BYTES_PER_PROCESS", 0),
                        ("MEMORY_GB_MARGIN", 1)):
        monkeypatch.setattr(NindIndexer, name, value)
    assert indexer._plan_jsonl_memory(path, end, "id", "contents", 2, 1, 1) == (1, 2, math.ceil(3.5 * 2 ** 30 / 4))
    indexer.index_jsonl(path, workers=2, memory_gb=1)

    def term_index(index_dir):
        with open(os.path.join(index_dir, "corpus.CURRENT")) as f:
            with open(os.path.join(index_dir, f.read().strip(), "corpus.nindtermindex"), "rb") as g:
                return g.read()
    # (but the lexicon's identification, its time, in the last 8 bytes)
    passes, direct = term_index(str(tmp_path / "passes")), term_index(str(tmp_path / "direct"))
    assert len(passes) == len(direct) and passes[:-8] == direct[:-8]


def test_files_sample_counts_or_estimates(tmp_path, monkeypatch):
    # 40 files of 10 tokens of 1 term (50 bytes each); 1 file of 4 tokens, 3 postings
    paths = write_texts(tmp_path / "files", ["word " * 10] * 40 + ["a b a c"])
    indexer = NindIndexer(str(tmp_path))
    assert indexer._files_sample(paths) == (404, 41, 404, 4, 43, 41)                # small: counted
    assert indexer._files_sample(write_texts(tmp_path / "empty", [""] * 3)) == (0, 3, 0, 0, 0, 0)
    monkeypatch.setattr(NindIndexer, "JSONL_SAMPLE_PIECES", 4)
    monkeypatch.setattr(NindIndexer, "JSONL_SAMPLE_BYTES", 120)
    sample = indexer._files_sample(paths)                       # 4 runs of 3 files
    assert sample.documents == 41 and sample.sampled_tokens == 120 and sample.sampled_terms == 1
    # 10 tokens and 1 posting per 50 bytes, over 2,007 bytes
    assert sample.tokens == pytest.approx(401.4) and sample.postings == pytest.approx(40.14)


def test_index_files_memory_budget_builds_segments(tmp_path, monkeypatch):
    texts = ["tag%s common %s" % ("abcdefghij"[i % 10], "pad " * (i % 50)) for i in range(400)]
    paths = write_texts(tmp_path / "files", texts)
    names = ["d%d" % i for i in range(400)]
    for name in ("direct", "budget", "fits"):
        (tmp_path / name).mkdir()
    NindIndexer(str(tmp_path / "direct")).index_files(paths, workers=1, doc_names=names)
    # 1 MiB per token and per process: 10,600 tokens, 2 builds at a time beside this process in
    # 2 GiB: 1 + 2 * (1 + 10600 / s) <= 2048 -> 11 segments
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_TOKEN", 1 << 20)
    monkeypatch.setattr(NindIndexer, "BUILD_BYTES_PER_PROCESS", 1 << 20)
    monkeypatch.setattr(NindIndexer, "MEMORY_GB_MARGIN", 1)
    indexer = NindIndexer(str(tmp_path / "budget"))
    assert indexer._plan_files_memory(paths, 2, 1, 2)[:2] == (11, 2)
    # 9 tokens in 5 MiB: 1 + 2 * (1 + 9 / s) <= 5 -> 9 shards, at most one a file
    assert indexer._plan_files_memory(paths[:3], 2, 1, 5 / 1024)[0] == 3
    indexer.index_files(paths, workers=2, doc_names=names, memory_gb=2)
    direct, budget = NindEngine(str(tmp_path / "direct")), NindEngine(str(tmp_path / "budget"))
    assert len(budget._snapshot.index.segments()) == 11
    for query in ["taga", "common pad", "tagj pad"]:
        direct_results, budget_results = direct.search(query, doc_names=True), budget.search(query, doc_names=True)
        assert [name for name, _ in budget_results] == [name for name, _ in direct_results]
        assert [score for _, score in budget_results] == pytest.approx([score for _, score in direct_results])
    monkeypatch.undo()
    NindIndexer(str(tmp_path / "fits")).index_files(paths, workers=2, memory_gb=1)  # within budget: direct
    assert len(NindEngine(str(tmp_path / "fits"))._snapshot.index.segments()) == 1


def test_index_jsonl_rejects_bad_records_and_keeps_previous_index(tmp_path):
    index_dir = tmp_path / "jsonl"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    indexer.index_jsonl(write_jsonl(tmp_path / "good.jsonl", [{"id": "a", "contents": "cat"}]))
    before = index_files_of(index_dir)
    for bad in ('{"id": "b"}\n', 'not json\n', '{"id": "c", "contents": 3}\n'):
        path = tmp_path / "bad.jsonl"
        path.write_text('{"id": "a", "contents": "dog"}\n' + bad, encoding="utf-8")
        with pytest.raises(ValueError):
            indexer.index_jsonl(str(path))
    assert index_files_of(index_dir) == before
    assert NindEngine(str(index_dir)).get_df("cat") == 1


# -- local_index=False, tokenizer options, long tokens, Python tokenizers ------------

import json

from nind.nind_engine import (TOKENIZER_DEFAULTS, STOPWORD_LISTS, LIMA_DEFAULTS, LIMA_FUNCTION_POS,
                               _tokenizer_options, _tokenize_text)


def build_with(tmp_path, name, texts, indexer_kwargs=None, **kwargs):
    index_dir = tmp_path / name
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus", **(indexer_kwargs or {}))
    indexer.index_files(write_texts(tmp_path / (name + "-docs"), texts), **kwargs)
    return indexer, NindEngine(str(index_dir))


@pytest.mark.parametrize("kwargs", [{}, {"shards": 3, "workers": 2}])
def test_index_without_local_index_answers_like_one_with(tmp_path, kwargs):
    _, full = build_with(tmp_path, "full", SHARDED_TEXTS)
    _, light = build_with(tmp_path, "light", SHARDED_TEXTS, {"local_index": False}, **kwargs)
    if not kwargs:
        assert light.local_index is None
    assert not list((tmp_path / "light").rglob("corpus.nindlocalindex"))
    assert_same_index(light, full, INCREMENTAL_TERMS, range(len(SHARDED_TEXTS)))


def test_updates_of_an_index_without_local_index(tmp_path):
    texts = ["cat cat dog", "dog fish", "bird", "eel"]
    indexer, light = build_with(tmp_path, "light", texts, {"local_index": False})
    full_indexer, full = build_with(tmp_path, "full", texts)
    for each in (indexer, full_indexer):
        with each.update() as update:
            update.add_text("fish fish fish", doc_id=0)     # replaced
            update.remove(1)
            update.add_text("whale cat")
    assert not list((tmp_path / "light").rglob("corpus.nindlocalindex"))
    assert light.total_docs == 4
    assert_same_index(light, full, INCREMENTAL_TERMS + ["whale"], range(6))
    # the layout of an existing index can't be changed by an update
    with pytest.raises(ValueError):
        with NindIndexer(str(tmp_path / "light"), prefix="corpus", local_index=True).update() as update:
            update.add_text("cat")
    assert light.get_df("cat") == 1


def test_tokenizer_options_are_stored_and_used_for_queries_and_updates(tmp_path):
    indexer, engine = build_with(tmp_path, "lower", ["getHTTPServer", "my_var"],
                                 {"tokenizer": {"lowercase": True, "split_underscore": False}})
    meta = json.loads((generations(tmp_path / "lower")[0] / "corpus.nindmeta").read_text())
    # options at their default added since (stop words, LIMA) are left out: older versions read it
    defaults = {name: value for name, value in TOKENIZER_DEFAULTS.items() if name not in ("stopwords", "lima")}
    assert meta["tokenizer"] == dict(defaults, lowercase=True, split_underscore=False)
    assert meta["local_index"] is True
    assert engine.tokenize("GetHTTP my_var") == ["get", "http", "my_var"]
    assert engine.get_df("http") == 1 and engine.get_df("my_var") == 1
    assert [doc_id for doc_id, _ in engine.search("HTTP")] == [0]
    # an update tokenizes like the index, even from an indexer with default options
    with NindIndexer(str(tmp_path / "lower"), prefix="corpus").update() as update:
        update.add_text("HTTP_Client")
    assert engine.get_df("http_client") == 1
    # but refuses explicitly different options
    with pytest.raises(ValueError):
        with NindIndexer(str(tmp_path / "lower"), prefix="corpus", tokenizer={"lowercase": False}).update():
            pass
    with pytest.raises(ValueError):
        NindIndexer(str(tmp_path), tokenizer={"no_such_option": True})
    with pytest.raises(ValueError):
        NindIndexer(str(tmp_path), tokenizer={"max_length": 255})


@pytest.mark.parametrize("kwargs", [{}, {"shards": 2, "workers": 2}])
def test_stopwords_are_dropped_from_documents_and_queries(tmp_path, kwargs):
    texts = ["The cat and the dog", "a cat_of_mine", "THE END"]
    _, engine = build_with(tmp_path, "stop", texts, {"tokenizer": {"stopwords": "english", "lowercase": True}},
                           **kwargs)
    meta = json.loads((generations(tmp_path / "stop")[0] / "corpus.nindmeta").read_text())
    assert meta["tokenizer"]["stopwords"] == sorted(STOPWORD_LISTS["english"])
    assert engine.get_df("the") == 0 and engine.get_df("and") == 0 and engine.get_df("of") == 0
    assert engine.get_df("cat") == 2 and engine.get_df("end") == 1
    # document lengths count the tokens kept
    assert [engine.get_doc_len(d) for d in range(3)] == [2, 2, 1]
    assert engine.tokenize("The Cat of THE year") == ["cat", "year"]
    assert [doc_id for doc_id, _ in engine.search("the end")] == [2]
    # an update drops them too, and refuses other stop words
    with NindIndexer(str(tmp_path / "stop"), prefix="corpus").update() as update:
        update.add_text("the bird is THERE")
    assert engine.get_df("bird") == 1 and engine.get_df("there") == 0 and engine.get_doc_len(3) == 1
    with pytest.raises(ValueError):
        with NindIndexer(str(tmp_path / "stop"), prefix="corpus", tokenizer={"stopwords": ["x"],
                                                                            "lowercase": True}).update():
            pass
    # the same options, given differently, are the same
    with NindIndexer(str(tmp_path / "stop"), prefix="corpus", tokenizer={
            "lowercase": True, "stopwords": [w.upper() for w in STOPWORD_LISTS["english"]]}).update() as update:
        update.add_text("an eel")
    assert engine.get_df("eel") == 1 and engine.get_df("an") == 0


def test_stopwords_are_compared_to_tokens_as_output():
    # without lowercasing, case-sensitive; with it, the stop words are lowercased too
    assert _tokenizer_options({"stopwords": ["The"]})["stopwords"] == ["The"]
    assert _tokenizer_options({"stopwords": ["The", "the", ""], "lowercase": True})["stopwords"] == ["the"]
    with pytest.raises(ValueError):
        _tokenizer_options({"stopwords": "no-such-list"})
    with pytest.raises(ValueError):
        _tokenizer_options({"stopwords": [1]})
    engine_options = _tokenizer_options({"stopwords": ["The", "of"]})
    assert _tokenize_text(engine_options, "The end of the World") == ["end", "the", "World"]


class FakeLima:
    """aymara.lima's Lima, analyzing like a caricature: words split on spaces, a final "s"
    removed for the lemma, a few parts of speech."""

    created = []

    def __init__(self, langs, pipes, meta=None):
        FakeLima.created.append((langs, pipes, meta))

    class Token:
        def __init__(self, text):
            self.text = text
            self.lemma = text[:-1] if text.endswith("s") and len(text) > 1 else text
            self.pos = {"the": "DET", "a": "DET", ".": "PUNCT", "of": "ADP"}.get(text.lower(), "NOUN")

    def pipe(self, texts, batch_size=1):
        for text in texts:
            assert text.strip(), "LIMA fails on texts of spaces alone"
            yield [FakeLima.Token(word) for word in text.split()]


@pytest.fixture
def fake_lima(monkeypatch):
    import types
    import nind.nind_engine as engine_module
    FakeLima.created = []
    monkeypatch.setattr(engine_module, "_import_lima", lambda: types.SimpleNamespace(Lima=FakeLima))
    monkeypatch.setattr(engine_module, "_lima_default_model", lambda language: "fake-" + language)
    monkeypatch.setattr(engine_module, "_lima_analyzers", {})
    return FakeLima


def test_lima_analyses_documents_queries_and_updates(tmp_path, fake_lima):
    texts = ["The cats of Paris .", "   ", "a cat", "États"]
    _, engine = build_with(tmp_path, "lima", texts, {"tokenizer": {
        "lima": {"language": "ud-fre", "exclude_pos": LIMA_FUNCTION_POS}, "lowercase": True,
        "stopwords": ["PARI"]}})
    meta = json.loads((generations(tmp_path / "lima")[0] / "corpus.nindmeta").read_text())
    tokenizer = meta["tokenizer"]
    assert tokenizer["lima"] == {"language": "fra", "model": "fake-fra", "pipeline": "deepud", "term": "lemma",
                                 "exclude_pos": sorted(LIMA_FUNCTION_POS)}
    assert tokenizer["stopwords"] == ["pari"] and not tokenizer["split_camel_case"]
    assert fake_lima.created[0] == ("ud-fra", "deepud", {"udlang": "fake-fra"})
    # lemmas, lowercased (all letters), function words and stop words left out
    assert engine.get_df("cat") == 2 and engine.get_df("cats") == 0 and engine.get_df("the") == 0
    assert engine.get_df("pari") == 0 and engine.get_df("état") == 1
    assert [engine.get_doc_len(d) for d in range(4)] == [1, 0, 1, 1]
    assert engine.tokenize("The Cats") == ["cat"] and engine.tokenize("  ") == []
    assert [doc_id for doc_id, _ in engine.search("cats")] == [0, 2]
    with NindIndexer(str(tmp_path / "lima"), prefix="corpus").update() as update:
        update.add_text("dogs of war")
        update.add_texts(["more cats", ""])
    assert engine.get_df("dog") == 1 and engine.get_df("cat") == 3 and engine.get_doc_len(6) == 0
    # other LIMA options are refused
    with pytest.raises(ValueError):
        with NindIndexer(str(tmp_path / "lima"), prefix="corpus", tokenizer={"lima": {"language": "fra"}}).update():
            pass


def test_lima_options_are_checked(fake_lima):
    options = _tokenizer_options({"lima": True})
    assert options["lima"] == dict(LIMA_DEFAULTS, model="fake-eng", exclude_pos=sorted(LIMA_DEFAULTS["exclude_pos"]))
    assert _tokenizer_options({"lima": {"model": "m", "term": "form"}})["lima"]["model"] == "m"
    assert _tokenize_text(_tokenizer_options({"lima": {"term": "form", "exclude_pos": []}}), "cats .") == \
        ["cats", "."]
    for bad in ({"lima": {"term": "stem"}}, {"lima": {"no_such": 1}}, {"lima": "eng"},
                {"lima": {"exclude_pos": "PUNCT"}}, {"lima": True, "split_digits": True}):
        with pytest.raises(ValueError):
            _tokenizer_options(bad)
    # the split options don't apply, and are recorded so
    assert _tokenizer_options({"lima": True, "split_digits": False})["split_digits"] is False


def test_lima_workers_fit_in_memory(monkeypatch, fake_lima):
    import nind.nind_engine as engine_module
    monkeypatch.setattr(engine_module, "_available_memory", lambda: 3 * engine_module.LIMA_PROCESS_BYTES)
    monkeypatch.setattr(os, "cpu_count", lambda: 48)
    assert NindIndexer(".", tokenizer={"lima": True})._default_workers() == 2
    assert NindIndexer(".")._default_workers() == 48
    monkeypatch.setattr(engine_module, "_available_memory", lambda: 0)
    assert NindIndexer(".", tokenizer={"lima": True})._default_workers() == 1


_REAL_LIMA_SCRIPT = """
import json, sys
from nind.nind_engine import NindIndexer, NindEngine, LIMA_FUNCTION_POS


def main():
    tmp, path = sys.argv[1], sys.argv[2]
    indexer = NindIndexer(tmp + "/lima", tokenizer={"lima": {"exclude_pos": LIMA_FUNCTION_POS}, "lowercase": True})
    indexer.index_jsonl(path)
    engine = NindEngine(tmp + "/lima")
    # in worker processes (started by a fork server, each loading LIMA): the same index
    parallel = NindIndexer(tmp + "/parallel", tokenizer=indexer.tokenizer_options)
    parallel.JSONL_PARALLEL_MIN_BYTES = 0
    parallel.index_jsonl(path, workers=2)
    other = NindEngine(tmp + "/parallel")
    terms = ("cat", "sit", "mat", "dog", "bark", "the")
    print(json.dumps({"df": [engine.get_df(t) for t in terms], "parallel_df": [other.get_df(t) for t in terms],
                      "query": engine.tokenize("sitting cats"), "top": engine.search("cat", doc_names=True)[0][0]}))


if __name__ == "__main__":     # worker processes are started by a fork server
    main()
"""


def test_real_lima(tmp_path):
    # in a process of its own: LIMA's threads would remain in this one, every later fork warned
    import subprocess
    import sys
    pytest.importorskip("aymara.lima")
    from aymara.lima_models import default_udlang
    if not default_udlang("eng"):
        pytest.skip("no LIMA model for English: python -m aymara.lima_models -i eng")
    texts = ["The cats were sitting on the mats.", "A cat sat.", "Dogs bark loudly."]
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": "d%d" % i, "contents": t} for i, t in enumerate(texts)])
    (tmp_path / "lima").mkdir()
    (tmp_path / "parallel").mkdir()
    script = tmp_path / "real_lima.py"
    script.write_text(_REAL_LIMA_SCRIPT)
    run = subprocess.run([sys.executable, str(script), str(tmp_path), str(path)], capture_output=True, text=True,
                         timeout=600)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout.strip().splitlines()[-1])
    assert result["df"] == [2, 2, 1, 1, 1, 0]     # "sat" is "sit" too
    assert result["parallel_df"] == result["df"]
    assert result["query"] == ["sit", "cat"]
    assert result["top"] in ("d0", "d1")


def test_tokens_too_long_for_the_lexicon_are_dropped(tmp_path):
    # a word of a nind lexicon is at most 254 bytes: longer tokens (base64 blobs, separator lines...)
    # used to make indexing fail
    long_token = "a" * 300
    texts = ["cat %s dog" % long_token, "x" * 254 + " " + "y" * 255]
    _, engine = build_with(tmp_path, "files", texts)
    assert engine.get_df("cat") == 1 and engine.get_doc_len(0) == 2
    assert engine.get_df("x" * 254) == 1 and engine.get_doc_len(1) == 1
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": i, "contents": t} for i, t in enumerate(texts)])
    (tmp_path / "jsonl").mkdir()
    NindIndexer(str(tmp_path / "jsonl")).index_jsonl(path)
    assert NindEngine(str(tmp_path / "jsonl")).get_doc_len(0) == 2

    class WholeWords(NindIndexer):
        def _default_tokenize(self, text):
            return text.split()
    (tmp_path / "python").mkdir()
    WholeWords(str(tmp_path / "python"), prefix="corpus").index_files(write_texts(tmp_path / "python-docs", texts))
    assert NindEngine(str(tmp_path / "python")).get_doc_len(0) == 2


class SplitOnSpaces(NindIndexer):
    """A tokenizer in Python: overriding _default_tokenize bypasses the native one."""

    def _default_tokenize(self, text):
        return text.split(" ")


@pytest.mark.parametrize("kwargs", [{}, {"shards": 2, "workers": 2}])
def test_an_overridden_tokenizer_is_used(tmp_path, kwargs):
    texts = ["fooBar baz", "fooBar", "baz_qux baz"]
    index_dir = tmp_path / "python"
    index_dir.mkdir()
    SplitOnSpaces(str(index_dir), prefix="corpus").index_files(write_texts(tmp_path / "docs", texts), **kwargs)
    engine = NindEngine(str(index_dir))
    assert engine.get_df("fooBar") == 2 and engine.get_df("foo") == 0
    assert engine.get_tf("baz", 2) == 1 and engine.get_df("baz_qux") == 1
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": i, "contents": t} for i, t in enumerate(texts)])
    (tmp_path / "jsonl").mkdir()
    SplitOnSpaces(str(tmp_path / "jsonl")).index_jsonl(path)
    assert NindEngine(str(tmp_path / "jsonl")).get_df("fooBar") == 2


def test_python_and_native_paths_build_the_same_index(tmp_path):
    class NativeInPython(NindIndexer):
        def _default_tokenize(self, text):
            return super()._default_tokenize(text)
    paths = write_texts(tmp_path / "docs", SHARDED_TEXTS + ["getHTTPServer x86_64 été"])
    for name, cls in (("native", NindIndexer), ("python", NativeInPython)):
        (tmp_path / name).mkdir()
        cls(str(tmp_path / name), prefix="corpus").index_files(paths)
    # same bytes, but for the lexicon's creation time in each file's identification (its last 4 bytes)
    for extension in (".nindlexiconindex", ".nindtermindex", ".nindlocalindex"):
        native_file = generations(tmp_path / "native")[0] / ("corpus" + extension)
        python_file = generations(tmp_path / "python")[0] / ("corpus" + extension)
        assert native_file.read_bytes()[:-4] == python_file.read_bytes()[:-4], extension
    for extension in (".ninddoclengths", ".nindmeta"):
        native_file = generations(tmp_path / "native")[0] / ("corpus" + extension)
        python_file = generations(tmp_path / "python")[0] / ("corpus" + extension)
        assert native_file.read_bytes() == python_file.read_bytes(), extension


def test_update_of_an_index_written_before_tokenizer_options_keeps_its_tokenizer(tmp_path):
    index_dir = tmp_path / "indices"
    index_dir.mkdir()
    old = NindIndexer(str(index_dir), prefix="corpus")
    old._write_index([["BAR"]], 0, str(index_dir / "corpus"))
    os.remove(str(index_dir / "corpus.ninddoclengths"))     # older versions didn't write it, nor .nindmeta
    engine = NindEngine(str(index_dir))
    assert engine.tokenize("FOO_BAR") == ["BAR"]        # the original tokenizer
    with NindIndexer(str(index_dir), prefix="corpus").update() as update:
        update.add_text("FOO_BAR")
    assert engine.get_df("BAR") == 2 and engine.get_df("FOO") == 0
    meta = json.loads((generations(index_dir)[0] / "corpus.nindmeta").read_text())
    assert meta["tokenizer"] == "legacy"
    assert engine.total_docs == 2 and engine.get_doc_len(0) == 1


def test_empty_corpus(tmp_path):
    (tmp_path / "empty").mkdir()
    NindIndexer(str(tmp_path / "empty"), prefix="corpus").index_files([])
    engine = NindEngine(str(tmp_path / "empty"))
    assert engine.total_docs == 0 and engine.search("cat") == []


def test_text_not_encodable_in_utf8_is_indexed(tmp_path):
    # json.loads accepts lone surrogates ("\ud800" escapes): they must not abort indexing
    path = tmp_path / "corpus.jsonl"
    path.write_text('{"id": "a", "contents": "a\\ud800b cat"}\n{"id": "b", "contents": "dog"}\n', encoding="utf-8")
    (tmp_path / "native").mkdir()
    assert NindIndexer(str(tmp_path / "native")).index_jsonl(str(path)) == ["a", "b"]
    engine = NindEngine(str(tmp_path / "native"))
    assert engine.total_docs == 2 and engine.get_df("cat") == 1
    assert engine.tokenize("x\ud800y") == ["x", "y"]
    (tmp_path / "python").mkdir()
    SplitOnSpaces(str(tmp_path / "python")).index_jsonl(str(path))
    engine = NindEngine(str(tmp_path / "python"))
    assert engine.get_df("cat") == 1 and engine.get_doc_len(0) == 1     # "a\ud800b" can't be stored
    with NindIndexer(str(tmp_path / "native")).update() as update:
        update.add_text("fish\udfff")
    assert NindEngine(str(tmp_path / "native")).get_df("fish") == 1


# -- search from the postings lists --------------------------------------------------

import random

from nind import _native as native


def full_scan_search(engine, query, top_k=10):
    """The former NindEngine.search: every document scored with bm25_score."""
    scores = []
    for doc_id in engine._snapshot.doc_ids:
        score = engine.bm25_score(query, doc_id)
        if score > 0:
            scores.append((doc_id, score))
    scores.sort(key=lambda x: x[1], reverse=True)
    return scores[:top_k]


def test_search_from_postings_equals_the_full_scan(tmp_path):
    rng = random.Random(42)
    words = ["w%s" % "abcdefghij"[i % 10] * (1 + i // 10) for i in range(40)]
    texts = [" ".join(rng.choice(words[:rng.randint(3, 40)]) for _ in range(rng.randint(1, 30)))
             for _ in range(300)]
    texts[7] = texts[3]         # identical documents: equal scores, kept in index order
    texts[12] = ""              # an empty document isn't stored
    _, engine = build_with(tmp_path, "random", texts)
    queries = ["wa", "wa wb", "wa wa wc", "wjjjj wa unknown", "unknown", "", " ".join(words)]
    queries += [" ".join(rng.sample(words, 3)) for _ in range(20)]
    for query in queries:
        expected = full_scan_search(engine, query, None)
        for top_k in (10, 0, 1, 1000, None, -3):
            assert same_results(engine.search(query, top_k=top_k), expected[:top_k]), (query, top_k)


def test_search_with_several_categories_per_term(tmp_path):
    # Amose-style term definitions: a term in several grammatical categories, a document in
    # more than one of them: its frequency is the first category's, df counts both
    _, engine = build_with(tmp_path, "cg", ["cat dog", "cat", "dog dog", "bird"])
    base = str(generations(tmp_path / "cg")[0] / "corpus")
    lexicon = native.NindLexiconIndex(base, is_writer=False)
    identification = lexicon.get_identification()
    cat = lexicon.get_word_id(["cat"])
    del lexicon
    first, second = native.TermCG(1, 5), native.TermCG(2, 3)
    first.documents = [native.Document(0, 2), native.Document(1, 3)]
    second.documents = [native.Document(0, 1), native.Document(3, 2)]
    term_index = native.NindTermIndex(base, is_writer=True, lexicon_identification=identification,
                                      specifics_number=0)
    term_index.set_term_def(cat, [first, second], identification, [])
    del term_index
    engine = NindEngine(str(tmp_path / "cg"))
    assert engine.get_df("cat") == 4 and engine.get_tf("cat", 0) == 2
    for query in ["cat", "cat dog", "cat cat bird"]:
        assert engine.search(query) == full_scan_search(engine, query), query
    assert [doc_id for doc_id, _ in engine.search("cat")] == [1, 3, 0]   # tf 3; tf 2 in 1 token; tf 2 in 2


def test_search_with_sparse_document_ids(tmp_path):
    # ids far above the number of documents: the scorer finds positions by binary search
    # instead of a dense table; its scratch arrays are reused (and reset) from one search to the next
    rng = random.Random(7)
    words = ["s%d" % i for i in range(15)]
    texts = [" ".join(rng.choice(words) for _ in range(rng.randint(1, 12))) for _ in range(30)]
    indexer, engine = build_with(tmp_path, "sparse", texts)
    with indexer.update() as update:
        for i, doc_id in enumerate((3_000_000, 4_000_000_000, 123_456_789)):
            update.add_text(texts[i] + " s0 rare" + "abc"[i], doc_id=doc_id)
    engine = NindEngine(str(tmp_path / "sparse"))
    assert engine.total_docs == 33
    queries = ["s0", "s0 s1", "rareb", "rarec s3 s3", "s14 unknown", " ".join(words)]
    expected = {query: full_scan_search(engine, query, None) for query in queries}
    assert [doc_id for doc_id, _ in expected["rareb"]] == [4_000_000_000]
    for _ in range(3):
        for query in queries:
            # (scores equal to rounding: the native scorer and the Python formula differ in the
            # last bit on some compilers and C libraries, e.g. GitHub's ubuntu-latest)
            assert same_results(engine.search(query, top_k=None), expected[query]), query
            assert same_results(engine.search(query, top_k=5), expected[query][:5]), query


def test_search_scales_with_the_postings_not_the_corpus(tmp_path):
    # a corpus where the query term is in one document out of 10000: answered without
    # scoring the others (the full scan took minutes at this size)
    texts = ["filler%s" % "abcdefghij"[i % 10] for i in range(10000)]
    texts[2345] = "needle filler"
    _, engine = build_with(tmp_path, "big", texts, workers=1)
    started = time.perf_counter()
    for _ in range(100):
        assert same_results(engine.search("needle"), [(2345, engine.bm25_score("needle", 2345))])
    assert time.perf_counter() - started < 2


# -- document names (the corpus's own identifiers) ----------------------------------

def test_index_jsonl_stores_the_records_ids(tmp_path):
    records = [{"id": "d%d" % (1000 - i), "contents": text} for i, text in enumerate(SHARDED_TEXTS)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    (tmp_path / "jsonl").mkdir()
    NindIndexer(str(tmp_path / "jsonl")).index_jsonl(path)
    engine = NindEngine(str(tmp_path / "jsonl"))
    for doc_id, record in enumerate(records):
        assert engine.doc_name(doc_id) == record["id"]
        assert engine.doc_id(record["id"]) == doc_id
    assert engine.doc_name(len(records)) is None and engine.doc_id("nope") is None
    hits = engine.search("fish eel", doc_names=True)
    assert hits == [(engine.doc_name(doc_id), score) for doc_id, score in engine.search("fish eel")]
    assert hits[0][0] == "d994"         # document 6, "eel": the shortest match
    # numeric ids are stored as strings
    path = write_jsonl(tmp_path / "numeric.jsonl", [{"id": 7, "contents": "cat"}, {"id": 3, "contents": "dog"}])
    (tmp_path / "numeric").mkdir()
    assert NindIndexer(str(tmp_path / "numeric")).index_jsonl(path) == [7, 3]
    assert NindEngine(str(tmp_path / "numeric")).doc_id("3") == 1


def test_duplicate_record_ids_are_refused(tmp_path):
    (tmp_path / "jsonl").mkdir()
    indexer = NindIndexer(str(tmp_path / "jsonl"), prefix="corpus")
    indexer.index_jsonl(write_jsonl(tmp_path / "good.jsonl", [{"id": "a", "contents": "cat"}]))
    before = index_files_of(tmp_path / "jsonl")
    path = write_jsonl(tmp_path / "dup.jsonl", [{"id": "a", "contents": "cat"}, {"id": "a", "contents": "dog"}])
    with pytest.raises(ValueError):
        indexer.index_jsonl(path)
    assert index_files_of(tmp_path / "jsonl") == before


@pytest.mark.parametrize("kwargs", [{}, {"shards": 3, "workers": 2}])
def test_index_files_with_doc_names(tmp_path, kwargs):
    names = ["file-%s.py" % chr(ord("a") + i) for i in range(len(SHARDED_TEXTS))]
    _, engine = build_with(tmp_path, "named", SHARDED_TEXTS, doc_names=names, **kwargs)
    assert [engine.doc_name(i) for i in range(len(names))] == names
    assert engine.doc_id("file-c.py") == 2
    _, unnamed = build_with(tmp_path, "unnamed", SHARDED_TEXTS)
    assert unnamed.doc_name(0) is None and unnamed.doc_id("file-a.py") is None
    assert unnamed.search("cat", doc_names=True) == [(None, score) for _, score in unnamed.search("cat")]
    assert "corpus.ninddocnames" not in index_files_of(tmp_path / "unnamed")
    with pytest.raises(ValueError):
        NindIndexer(str(tmp_path / "unnamed"), prefix="corpus").index_files(["x"], doc_names=["a", "b"])


def test_add_texts_is_add_text_in_a_batch(tmp_path):
    # the same changes, one text at a time and in batches: the same index
    steps = [
        [("cat cat dog", None, "a"), ("dog fish", None, "b"), ("bird", 10, None), ("eel", None, None)],
        [("fish fish fish", 0, None),       # replaced: keeps its name a
         ("whale cat", None, "b"),          # replaces the document named b
         ("", 10, None),                    # no token: removes 10
         ("Ünïcode HTTP_Client", 20, "c"),
         ("cow", 21, None), ("cow cow", 21, "d")],   # twice in the batch: the last one
    ]
    engines = []
    for batched in (False, True):
        index_dir = tmp_path / ("batched" if batched else "one-by-one")
        index_dir.mkdir()
        indexer = NindIndexer(str(index_dir), prefix="corpus")
        returned = []
        for step in steps:
            with indexer.update() as update:
                if batched:
                    returned.append(update.add_texts([text for text, _, _ in step], [doc_id for _, doc_id, _ in step],
                                                     [name for _, _, name in step]))
                else:
                    returned.append([update.add_text(text, doc_id=doc_id, name=name) for text, doc_id, name in step])
                if len(returned) == 2:
                    update.add_text("eel eel", doc_id=11)    # a later change of a document: after the batch
        engines.append((NindEngine(str(index_dir)), returned))
    (expected, expected_ids), (engine, ids) = engines
    assert ids == expected_ids == [[0, 1, 10, 11], [0, 1, 10, 20, 21, 21]]
    assert engine.total_docs == expected.total_docs == 5
    for term in ("cat", "dog", "fish", "bird", "eel", "whale", "cow", "HTTP", "Client", "Ünïcode"):
        assert engine.get_df(term) == expected.get_df(term), term
    for doc_id in (0, 1, 10, 11, 20, 21):
        assert engine.get_doc_len(doc_id) == expected.get_doc_len(doc_id)
        assert engine.doc_name(doc_id) == expected.doc_name(doc_id)
    assert [engine.doc_name(i) for i in (0, 1, 20, 21)] == ["a", "b", "c", "d"]
    assert engine.get_tf("eel", 11) == 2 and engine.get_tf("cow", 21) == 2
    for query in ("cat fish", "eel cow whale", "HTTP"):
        assert engine.search(query) == pytest.approx(expected.search(query))
    with NindIndexer(str(tmp_path / "batched"), prefix="corpus").update() as update:
        with pytest.raises(ValueError):
            update.add_texts(["x"], doc_ids=[0], names=["b"])                 # b is another document
        with pytest.raises(ValueError):
            update.add_texts(["x", "y"], doc_ids=[0])


def test_updates_keep_document_names(tmp_path):
    path = write_jsonl(tmp_path / "corpus.jsonl",
                       [{"id": "a", "contents": "cat"}, {"id": "b", "contents": "dog"}, {"id": "c", "contents": "eel"}])
    index_dir = tmp_path / "jsonl"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus")
    indexer.index_jsonl(str(path))
    engine = NindEngine(str(index_dir))
    with indexer.update() as update:
        assert update.doc_id("b") == 1
        assert update.add_text("bird bird", name="b") == 1           # replaces the document named b
        assert update.add_text("fish", name="d") == 3                # a new document
        assert update.add_text("whale", doc_id=0) == 0               # replaced: keeps its name
        assert update.remove(2)                                      # its name goes with it
        with pytest.raises(ValueError):
            update.add_text("x", doc_id=0, name="d")                 # d is another document
        assert update.add_text("cow", doc_id=3, name="e") == 3       # renamed
    assert [engine.doc_name(i) for i in range(5)] == ["a", "b", None, "e", None]
    assert engine.doc_id("c") is None and engine.doc_id("d") is None
    assert engine.get_tf("bird", engine.doc_id("b")) == 2
    assert engine.search("whale cow", doc_names=True)[0][0] in ("a", "e")
    assert indexer.add_file(write_texts(tmp_path / "more", ["cat"])[0], name="a") == 0
    assert engine.get_df("whale") == 0 and engine.get_tf("cat", 0) == 1
    # an index without names gets them with its first named document
    _, unnamed = build_with(tmp_path, "unnamed", ["cat", "dog"])
    with NindIndexer(str(tmp_path / "unnamed"), prefix="corpus").update() as update:
        update.add_text("eel", name="x")
    assert unnamed.doc_name(2) == "x" and unnamed.doc_name(0) is None


@pytest.mark.parametrize("workers", [1, 3])
def test_update_add_jsonl_equals_adding_texts_one_by_one(tmp_path, monkeypatch, workers):
    # new records, records replacing documents by name, one emptying a document, non-ASCII words
    monkeypatch.setattr(NindIndexer, "JSONL_PARALLEL_MIN_BYTES", 0)
    base = write_jsonl(tmp_path / "base.jsonl", [{"id": "d%d" % i, "contents": "common tag%s %s" % (
        "abcde"[i % 5], "pad " * (i % 7))} for i in range(60)])
    records = [{"id": "d%d" % i, "contents": "fresh common tag%s caf\u00e9 %s" % ("fghij"[i % 5], "pad " * (i % 3))}
               for i in range(55, 100)]
    records += [{"id": "d3", "contents": "replaced common"}, {"id": "d20", "contents": ""}]
    add = write_jsonl(tmp_path / "add.jsonl", records)
    engines = []
    for way in ("batch", "texts"):
        (tmp_path / way).mkdir()
        indexer = NindIndexer(str(tmp_path / way))
        indexer.index_jsonl(base)
        with indexer.update() as update:
            if way == "batch":
                ids = update.add_jsonl(add, workers=workers)
            else:
                ids_by_text = [update.add_text(r["contents"], name=r["id"]) for r in records]
        engines.append(NindEngine(str(tmp_path / way)))
    assert ids == ids_by_text and ids[-2:] == [3, 20] and ids[0] == 55
    batch, texts = engines
    assert batch.total_docs == texts.total_docs == 99          # d20 emptied: removed
    assert batch.doc_id("d20") is None and batch.doc_name(99) == "d99"
    for term in ("common", "fresh", "tagf", "taga", "caf\u00e9", "replaced", "pad"):
        assert batch.get_df(term) == texts.get_df(term)
    for query in ("fresh pad", "replaced", "taga common"):
        assert batch.search(query, doc_names=True) == texts.search(query, doc_names=True)


def test_update_add_jsonl_then_changes_of_its_documents(tmp_path):
    index_dir = tmp_path / "jsonl"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir))
    indexer.index_jsonl(write_jsonl(tmp_path / "base.jsonl", [{"id": "a", "contents": "cat"},
                                                              {"id": "b", "contents": "dog"}]))
    add = write_jsonl(tmp_path / "add.jsonl", [{"id": "c", "contents": "eel"}, {"id": "d", "contents": "owl"},
                                               {"id": "b", "contents": "bird"}, {"id": "e", "contents": "yak"}])
    with indexer.update() as update:
        ids = update.add_jsonl(add, workers=1)
        assert ids == [2, 3, 1, 4] and update.doc_id("c") == 2
        assert update.remove(3)                                 # a batch's new document: not written
        assert update.add_text("zebra", name="e") == 4          # a batch's document, replaced
        assert update.remove(1)                                 # a batch's replacement, removed
    engine = NindEngine(str(index_dir))
    assert engine.total_docs == 3
    assert [engine.doc_name(i) for i in range(5)] == ["a", None, "c", None, "e"]
    assert engine.get_df("owl") == engine.get_df("yak") == engine.get_df("bird") == engine.get_df("dog") == 0
    assert engine.get_tf("zebra", 4) == 1 and engine.get_tf("eel", 2) == 1


def test_mapped_lengths_answer_as_copied_ones(tmp_path):
    records = [{"id": "d%d" % i, "contents": "tag%s common %s" % ("abcdefghij"[i % 10], "pad " * (i % 50))}
               for i in range(400)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    for shards in (1, 3):
        index_dir = tmp_path / ("index%d" % shards)
        index_dir.mkdir()
        NindIndexer(str(index_dir)).index_jsonl(path, workers=2, shards=shards)
        copied, mapped = NindEngine(str(index_dir)), NindEngine(str(index_dir), map_lengths=True)
        assert mapped.avg_doc_len == copied.avg_doc_len
        for doc_id in (0, 7, 399):
            assert mapped.get_doc_len(doc_id) == copied.get_doc_len(doc_id)
        for query in ("taga", "common pad", "tagj pad common"):
            for k in (3, 1000):
                assert mapped.search(query, top_k=k, doc_names=True) == copied.search(query, top_k=k, doc_names=True)


def test_document_names_are_stored_compactly(tmp_path):
    records = [{"id": "d%d" % i, "contents": "word%s" % "abcdefghij"[i % 10]} for i in range(2000)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    (tmp_path / "jsonl").mkdir()
    NindIndexer(str(tmp_path / "jsonl"), prefix="corpus").index_jsonl(path)
    names_file = generations(tmp_path / "jsonl")[0] / "corpus.ninddocnames"
    # consecutive document ids aren't stored: 8 bytes per document plus the names
    assert names_file.stat().st_size == 24 + 4 + 8 * 2000 + sum(len(r["id"]) for r in records)


# -- concurrent searches ----------------------------------------------------------

from concurrent.futures import ThreadPoolExecutor


def concurrency_corpus(seed, n=400):
    rng = random.Random(seed)
    words = ["c%d" % i for i in range(60)]
    return [" ".join(rng.choice(words[:rng.randint(5, 60)]) for _ in range(rng.randint(1, 40))) for _ in range(n)]


CONCURRENCY_QUERIES = ["c0", "c1 c2", "c3 c3 c4", "c59 unknown", "c10 c20 c30 c40 c50"] + \
    ["c%d c%d" % (i, i + 7) for i in range(0, 50, 3)]


def answers(engine):
    """Everything a query computes: the results, and a few scores and statistics."""
    return [(engine.search(q, top_k=20), engine.bm25_score(q, 3), engine.get_df(q.split()[0])) for q in CONCURRENCY_QUERIES]


@pytest.mark.parametrize("pruning", [False, True])
def test_concurrent_searches_answer_like_sequential_ones(tmp_path, monkeypatch, pruning):
    if pruning:         # (block-max MaxScore: the native scorer's other path)
        from nind import nind_engine
        monkeypatch.setattr(nind_engine, "PRUNING_DOCS_PER_RESULT", 1)
    _, engine = build_with(tmp_path, "concurrent", concurrency_corpus(1))
    expected = answers(engine)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for got in pool.map(lambda _: answers(engine), range(64)):
            assert got == expected


def test_concurrent_searches_while_a_new_build_is_published(tmp_path):
    # every call answers from one build: the old one or the new one, never a mix
    indexer, engine = build_with(tmp_path, "switch", concurrency_corpus(2))
    old = [engine.search(q, top_k=20) for q in CONCURRENCY_QUERIES]
    new_texts = concurrency_corpus(3)
    # the new build, computed apart
    _, reference = build_with(tmp_path, "reference", new_texts)
    new = [reference.search(q, top_k=20) for q in CONCURRENCY_QUERIES]
    assert old != new

    def one_pass(_):
        return [engine.search(q, top_k=20) for q in CONCURRENCY_QUERIES]

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(one_pass, i) for i in range(200)]
        indexer.index_files(write_texts(tmp_path / "switch-new", new_texts))
        results = [f.result() for f in futures]
    for passes in results:
        for i, result in enumerate(passes):
            assert result in (old[i], new[i])
    # once published, every new call answers from the new build
    assert one_pass(0) == new


def test_opening_an_engine_parses_nothing_in_python(tmp_path):
    # the readers' lookups go through nind._native; the Python envelope (indirection blocks,
    # the local index's id table) is parsed on first use, by the diagnostic methods only
    _, engine = build_with(tmp_path, "lazy", ["alpha beta", "beta gamma", "gamma"])
    snapshot = engine._snapshot
    assert engine.search("beta") and engine.get_df("gamma") == 2
    for reader in (snapshot.lexicon, snapshot.term_index, snapshot.local_index):
        assert "entriesBlocksMap" not in reader.__dict__
    assert "docIdTradExtInt" not in snapshot.local_index.__dict__
    assert "nombreIndirection" not in snapshot.lexicon.__dict__
    # ... and on demand the Python diagnostics refuse the format v2 files cleanly (they parse v1)
    assert snapshot.term_index.analyseFichierIndex(False) is True      # (through nind._native)
    with pytest.raises(NotImplementedError, match="format v2"):
        snapshot.term_index.entriesBlocksMap
    with pytest.raises(NotImplementedError, match="format v2"):
        snapshot.local_index.docIdTradExtInt


def test_block_max_pruning_returns_the_exhaustive_top_k(tmp_path):
    # Bm25Scorer.search(prune=True) skips the blocks that can't reach the top k: the results
    # (scores, ties in index order) must be exactly the exhaustive search's (opt-in: not faster
    # than the exhaustive top k yet, see docs/proposals/format-v2-blocks.md)
    rng = random.Random(11)
    vocabulary = ["z%d" % i for i in range(400)]
    weights = [1.0 / (i + 1) for i in range(len(vocabulary))]        # Zipf-like: a few very frequent words
    texts = [" ".join(rng.choices(vocabulary, weights, k=rng.randint(3, 60))) for _ in range(3000)]
    texts[17] = texts[5]                                               # equal scores: ties
    _, engine = build_with(tmp_path, "zipf", texts, indexer_kwargs={"local_index": False})
    queries = ["z0", "z0 z1", "z0 z1 z2 z3", "z399", "z0 z250", "z1 z1 z7", "z5 z0 z2 z300 z9"]
    queries += [" ".join(rng.choices(vocabulary, weights, k=rng.randint(1, 6))) for _ in range(200)]
    queries += [" ".join(rng.sample(vocabulary, rng.randint(1, 5))) for _ in range(100)]
    snapshot = engine._snapshot
    term_index = snapshot.term_index._native
    from array import array
    doc_ids, lengths = array('Q'), array('I')
    for values, data in zip((doc_ids, lengths), snapshot.index.documents()):
        values.frombytes(data)
    scorer = native.Bm25Scorer(doc_ids, lengths, snapshot.avg_doc_len)
    for query in queries:
        term_ids = [snapshot.term_id(t) or 0 for t in engine.tokenize(query)]
        everything = scorer.search(term_index, term_ids, 1.2, 0.75, -1)
        for k in (1, 3, 10, 50):
            pruned = scorer.search(term_index, term_ids, 1.2, 0.75, k, prune=True)
            assert pruned == everything[:k], (query, k)
            assert scorer.search(term_index, term_ids, 1.2, 0.75, k) == everything[:k], (query, k)



def test_block_max_pruning_on_a_format_v1_term_index():
    # format v1 (every list inline, read-only): the same results as the exhaustive search
    import itertools
    from array import array
    golden = os.path.join(os.path.dirname(__file__), "..", "cpp", "unit", "NindIndex", "golden", "v1", "golden")
    term_index = native.NindTermIndex(golden, is_writer=False, lexicon_identification=native.Identification(0, 0),
                                      specifics_number=2)
    terms = {}
    for ident in range(1, 13):
        definition = term_index.get_term_def(ident)
        if definition:
            terms[ident] = definition
    doc_ids = sorted({d.ident for definition in terms.values() for category in definition for d in category.documents})
    lengths = [1 + doc_id % 17 for doc_id in doc_ids]
    scorer = native.Bm25Scorer(array('Q', doc_ids), array('I', lengths), sum(lengths) / len(lengths))
    single = [ident for ident, definition in terms.items() if len(definition) == 1]
    assert len(single) >= 3
    queries = [[i] for i in terms] + [list(q) for q in itertools.combinations(terms, 2)]
    queries += [list(q) for q in itertools.combinations(single, 3)] + [[single[0], single[0], single[1]]]
    for query in queries:
        everything = scorer.search(term_index, query, 1.2, 0.75, -1)
        for k in (1, 2, 3, 5):
            assert scorer.search(term_index, query, 1.2, 0.75, k, prune=True) == everything[:k], (query, k)


def test_engine_search_prunes_when_k_is_small_for_the_corpus(tmp_path, monkeypatch):
    # NindEngine turns pruning on from PRUNING_DOCS_PER_RESULT documents per result: same results
    from nind import nind_engine
    rng = random.Random(5)
    vocabulary = ["w%d" % i for i in range(200)]
    weights = [1.0 / (i + 1) for i in range(len(vocabulary))]
    texts = [" ".join(rng.choices(vocabulary, weights, k=rng.randint(3, 40))) for _ in range(1500)]
    _, engine = build_with(tmp_path, "gate", texts, indexer_kwargs={"local_index": False})
    queries = [" ".join(rng.choices(vocabulary, weights, k=rng.randint(1, 5))) for _ in range(100)]
    exhaustive = [engine.search(query, top_k=None) for query in queries]
    monkeypatch.setattr(nind_engine, "PRUNING_DOCS_PER_RESULT", 1)
    for query, everything in zip(queries, exhaustive):
        for k in (1, 10, 100):
            assert engine.search(query, top_k=k) == everything[:k], (query, k)
            assert engine.search(query, top_k=k, threads=4) == everything[:k], (query, k)
    # the engine's default number of threads per search, and its checks
    four = NindEngine(engine.index_dir, search_threads=4)
    for query, everything in zip(queries, exhaustive):
        assert four.search(query, top_k=10) == everything[:10], query
        assert four.search(query, top_k=10, threads=1) == everything[:10], query
    with pytest.raises(ValueError):
        NindEngine(engine.index_dir, search_threads=0)
    with pytest.raises(ValueError):
        engine.search("w0", threads=0)


# the texts of the format v1 indexes in tst/py/data/v1 (written by NindIndexer before format v2,
# named "n0".."n7"; see tst/py/data/v1/README.md)
V1_TEXTS = ["the quick brown fox", "jumps over the lazy dog", "the dog sleeps", "a fox and a dog",
            "quick quick quick", "lazy afternoon in the sun", "brown bread and brown sugar", "sun and moon"]
V1_QUERIES = ["the dog", "quick", "brown sun", "moon unknown", "a a fox", "lazy the"]


@pytest.mark.parametrize("layout, flat", [("with-local", False), ("without-local", False), ("with-local", True)])
def test_a_format_v1_index_is_read_then_migrated_by_its_first_update(tmp_path, layout, flat):
    # indexes written by nind before format v2: read as they are, rebuilt in format v2 by the
    # first update (document ids and names kept); flat: the generation's files in the index
    # directory itself, no CURRENT (indexes written before generations existed)
    import glob
    import shutil
    index_dir = tmp_path / "v1"
    source = os.path.join(os.path.dirname(__file__), "data", "v1", layout)
    if flat:
        index_dir.mkdir()
        for path in glob.glob(os.path.join(source, "corpus.gen-*", "corpus.*")):
            shutil.copy(path, str(index_dir))
    else:
        shutil.copytree(source, str(index_dir))
    kwargs = {} if layout == "with-local" else {"local_index": False}
    names = ["n%d" % i for i in range(len(V1_TEXTS))]
    reference_indexer, reference = build_with(tmp_path, "reference", V1_TEXTS, kwargs, doc_names=names)
    engine = NindEngine(str(index_dir))
    assert not engine._snapshot.lexicon._native.is_format_v2()
    report = native.verify_index(engine._snapshot.base, cross_check=True)
    assert report.ok and not report.format_v2, report.problems
    for query in V1_QUERIES:
        assert engine.search(query, top_k=None) == reference.search(query, top_k=None), query
        assert engine.search(query, top_k=2, doc_names=True) == reference.search(query, top_k=2, doc_names=True)
    # an update: the v1 index stays a segment; a merge rewrites it in format v2
    more = write_texts(tmp_path / "more", ["a new dog", "the sun"])
    for indexer in (NindIndexer(str(index_dir), prefix="corpus", **kwargs), reference_indexer):
        with indexer.update() as update:
            update.add_file(more[0], name="m0")
            update.add_file(more[1], name="n5")        # replaces document 5
            update.remove(2)
    for query in V1_QUERIES + ["new", "sun"]:
        assert engine.search(query, top_k=None) == reference.search(query, top_k=None), query
    report = native.verify_index(engine._snapshot.base, cross_check=True)
    assert report.ok and not report.format_v2, report
    assert engine.doc_id("m0") == reference.doc_id("m0") and engine.doc_name(5) == "n5"
    NindIndexer(str(index_dir), prefix="corpus", **kwargs).force_merge()
    for query in V1_QUERIES + ["new", "sun"]:
        assert engine.search(query, top_k=None) == reference.search(query, top_k=None), query
    snapshot = engine._snapshot
    assert snapshot.lexicon._native.is_format_v2() and snapshot.term_index._native.is_format_v2()
    if snapshot.local_index is not None:
        assert snapshot.local_index._native.is_format_v2()
    assert engine.doc_id("m0") == reference.doc_id("m0") and engine.doc_name(5) == "n5"
    report = native.verify_index(engine._snapshot.base, cross_check=True)
    assert report.ok and report.format_v2 and report.documents_nb == (8 if layout == "with-local" else 0), report


@pytest.mark.parametrize("local_index", [True, False])
def test_documents_with_64_bit_ids_are_replaced_and_removed(tmp_path, local_index):
    # format v2: external ids over 32 bits, through updates (a replaced document's terms come from
    # the local index's get_term_idents, or from a scan of the terms without one)
    big = 2 ** 40 + 3
    index_dir = tmp_path / "big"
    index_dir.mkdir()
    indexer = NindIndexer(str(index_dir), prefix="corpus", local_index=local_index)
    paths = write_texts(tmp_path / "docs", ["alpha beta", "beta gamma", "gamma delta"])
    with indexer.update() as update:
        update.add_file(paths[0], doc_id=7)
        update.add_file(paths[1], doc_id=big)
        update.add_file(paths[2], doc_id=2 ** 64 - 1)
    engine = NindEngine(str(index_dir))
    assert [d for d, _ in engine.search("beta", top_k=None)] == [big, 7] or \
        sorted(d for d, _ in engine.search("beta", top_k=None)) == [7, big]
    with indexer.update() as update:
        update.add_file(paths[0], doc_id=big)          # replaced: alpha beta
        update.remove(2 ** 64 - 1)
    assert sorted(d for d, _ in engine.search("alpha", top_k=None)) == [7, big]
    assert engine.search("gamma", top_k=None) == []
    if local_index:
        indexer.force_merge()
        assert engine.total_docs == 2
        local = engine.local_index._native
        assert sorted(t.term for t in local.get_local_def(big)) == sorted(local.get_term_idents(big))
        assert local.get_local_def(2 ** 64 - 1) is None
    assert native.verify_index(engine._snapshot.base, cross_check=True).ok


def assert_blocks_hold_their_shortest_document(engine):
    # every block's min_length is its documents' shortest length (the lengths the engine scores with)
    from nind.nind_engine import _read_doc_length_arrays
    engine.search("common")                 # (switches to the last published build)
    snapshot = engine._snapshot
    blocks = 0
    for segment in snapshot.index.segments():
        lexicon = native.NindLexiconIndex(segment.base, is_writer=False)
        identification = lexicon.get_identification()
        term_index = native.NindTermIndex(segment.base, is_writer=False, lexicon_identification=identification, specifics_number=0)
        lengths = dict(zip(*_read_doc_length_arrays(segment.base)))
        for term_id in range(1, identification.lexicon_words_nb + 1):
            for category in term_index.get_term_directory(term_id) or ():
                if not category.blocks:
                    continue
                postings = [d.ident for d in term_index.get_term_def(term_id)[0].documents]
                for block in category.blocks:
                    docs = [d for d in postings if block.first <= d <= block.last]
                    assert len(docs) == block.docs_nb
                    assert block.min_length == min(lengths[d] for d in docs), (term_id, block.first)
                    # the impacts: the (frequency, length) Pareto frontier, at most 4 (then a corner)
                    frequencies = {d.ident: d.frequency for d in term_index.get_term_def(term_id)[0].documents}
                    pairs = sorted({(frequencies[d], lengths[d]) for d in docs}, key=lambda p: (-p[0], p[1]))
                    frontier = []
                    for pair in pairs:
                        if not frontier or pair[1] < frontier[-1][1]:
                            frontier.append(pair)
                    if len(frontier) > 4:
                        frontier = frontier[:3] + [(frontier[3][0], frontier[-1][1])]
                    assert block.impacts == frontier, (term_id, block.first)
                    blocks += 1
    assert native.verify_index(snapshot.base, cross_check=True).ok
    return blocks


@pytest.mark.parametrize("kwargs", [{}, {"shards": 3, "workers": 2}])
def test_blocks_hold_their_shortest_document(tmp_path, kwargs):
    # format v2 <longueurMin>: written by builds, sharded builds and updates (a top-k search
    # bounds a block's contributions with it)
    rng = random.Random(3)
    texts = ["common " + " ".join(rng.choice(["x", "y", "z", "w%d" % i]) for _ in range(rng.randint(1, 30)))
             for i in range(700)]
    indexer, engine = build_with(tmp_path, "minlen", texts, **kwargs)
    assert assert_blocks_hold_their_shortest_document(engine) >= 5     # "common": 6 blocks at least
    # documents made shorter (the shortest of their blocks), one removed, one added
    short = write_texts(tmp_path / "short", ["common", "common x"])
    with indexer.update() as update:
        update.add_file(short[0], doc_id=200)
        update.add_file(short[1], doc_id=450)
        update.remove(10)
        update.add_file(short[1], doc_id=5000)
    assert assert_blocks_hold_their_shortest_document(engine) >= 5


def test_direct_builds_fix_the_mmap_threshold_unless_told_not_to(tmp_path, monkeypatch):
    from nind import nind_engine
    calls = []
    monkeypatch.setattr(nind_engine, "_fix_mmap_threshold", lambda: calls.append(1))
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": "a", "contents": "cat"}])
    files = write_texts(tmp_path / "files", ["cat"])
    for name in ("on", "off"):
        (tmp_path / name).mkdir()
    NindIndexer(str(tmp_path / "on")).index_jsonl(path, workers=1)
    NindIndexer(str(tmp_path / "on")).index_files(files, workers=1)
    assert len(calls) == 2
    monkeypatch.setattr(NindIndexer, "FIX_MMAP_THRESHOLD", False)
    NindIndexer(str(tmp_path / "off")).index_jsonl(path, workers=1)
    NindIndexer(str(tmp_path / "off")).index_files(files, workers=1)
    assert len(calls) == 2


def test_directory_cache_size_changes_no_result(tmp_path):
    # the term directories cached (NindBm25Scorer::setDirectoryCacheBytes): any size, the same results
    records = [{"id": "d%d" % i, "contents": " ".join("w%d" % ((i * j) % 97) for j in range(1, 40))}
               for i in range(3000)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    (tmp_path / "index").mkdir()
    NindIndexer(str(tmp_path / "index")).index_jsonl(path, workers=1, shards=3)
    default, small = NindEngine(str(tmp_path / "index")), NindEngine(str(tmp_path / "index"), directory_cache_mb=0)
    for query in ["w1 w2 w3", "w5 w7 w11 w13 w17", "w96"]:
        for top_k in (10, 100):
            assert small.search(query, top_k=top_k) == default.search(query, top_k=top_k)
    with pytest.raises(ValueError):
        NindEngine(str(tmp_path / "index"), directory_cache_mb=-1)


def test_builds_without_local_index_write_the_same_term_index(tmp_path):
    # without a local index the builder keeps documents compact (their distinct terms): the same
    # term index, from batches (index_jsonl) as from token lists (index_files), with passes too
    records = [{"id": "d%d" % i, "contents": " ".join(["w%d" % ((i * j) % 89) for j in range(1, 30)]
                                                       + ["often"] * (300 if i % 50 == 0 else i % 3))}
               for i in range(1500)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)

    def term_index(name, **kwargs):
        index_dir = tmp_path / name
        index_dir.mkdir()
        NindIndexer(str(index_dir), **kwargs).index_jsonl(path, workers=1)
        with open(index_dir / "corpus.CURRENT") as f:
            with open(index_dir / f.read().strip() / "corpus.nindtermindex", "rb") as g:
                return g.read()
    with_local, without = term_index("local"), term_index("compact", local_index=False)
    assert len(with_local) == len(without) and with_local[:-8] == without[:-8]


def test_compact_builds_stream_their_batches(tmp_path, monkeypatch):
    # workers' batches added as they come (direct) and pieces as tokenized (shards) when documents
    # are compact: the same indexes and record ids as builds holding them first (local index)
    records = [{"id": "d%d" % i, "contents": " ".join("w%d" % ((i * j) % 97) for j in range(1, 25 + i % 7))}
               for i in range(2000)]
    path = write_jsonl(tmp_path / "corpus.jsonl", records)
    monkeypatch.setattr(NindIndexer, "JSONL_PARALLEL_MIN_BYTES", 0)
    monkeypatch.setattr(NindIndexer, "JSONL_SHARD_PIECE_BYTES", 20000)

    def build(name, **kwargs):
        index_dir = tmp_path / name
        index_dir.mkdir()
        local_index = kwargs.pop("local_index", None)
        ids = list(NindIndexer(str(index_dir), local_index=local_index).index_jsonl(path, workers=3, **kwargs))
        with open(index_dir / "corpus.CURRENT") as f:
            generation = index_dir / f.read().strip()
        files = sorted(generation.rglob("*.nindtermindex"))
        return ids, [g.read_bytes()[:-8] for g in files], NindEngine(str(index_dir))
    for kwargs in ({}, {"shards": 3}):
        local_ids, local_files, local = build("local%d" % len(kwargs), **kwargs)
        ids, files, compact = build("compact%d" % len(kwargs), local_index=False, **kwargs)
        assert ids == local_ids == [record["id"] for record in records]
        assert files == local_files and len(files) == (3 if kwargs else 1)
        for query in ["w1 w2", "w3 w5 w7 w11 w13", "w96"]:
            assert compact.search(query, top_k=10, doc_names=True) == local.search(query, top_k=10, doc_names=True)


def test_plan_jsonl_memory_of_compact_builds_counts_postings(tmp_path, monkeypatch):
    # without a local index, a build keeps its postings, not its tokens: 1 MiB a posting and 1 MiB a
    # posting of a frequency above 1, nothing else but 1 MiB a process; 400 documents of 10 tokens of
    # one term: 400 postings, all repeated, 800 MiB
    path = write_jsonl(tmp_path / "corpus.jsonl", [{"id": "d%d" % i, "contents": "word " * 10} for i in range(400)])
    for name, value in (("BUILD_BYTES_PER_TOKEN", 1 << 30), ("BUILD_BYTES_PER_KEPT_POSTING", 1 << 20),
                        ("BUILD_BYTES_PER_REPEATED", 1 << 20), ("BUILD_BYTES_PER_POSTING", 0),
                        ("BUILD_BYTES_PER_DOCUMENT", 0), ("BUILD_BYTES_PER_TERM", 0),
                        ("BUILD_BYTES_PER_PROCESS", 1 << 20), ("MEMORY_GB_MARGIN", 1)):
        monkeypatch.setattr(NindIndexer, name, value)
    indexer = NindIndexer(str(tmp_path), local_index=False)

    def plan(mib):
        return indexer._plan_jsonl_memory(path, os.path.getsize(path), "id", "contents", 4, 1, mib / 1024)[:2]
    assert plan(802) == (1, 4)                                  # 800 + 1: direct (tokens not counted)
    shards, workers = plan(300)
    assert workers == 4 and 1 + 4 * (1 + 800 / shards) <= 300 < 1 + 4 * (1 + 800 / (shards - 1))
