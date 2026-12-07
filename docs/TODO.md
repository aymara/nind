# nind to-do list

Kept up to date as items are done; the decisions behind them are in
`docs/proposals/` and `bench/README.md`. Started 2026-11-04, after the release
of 3.0.0 (format v2).

## In progress (branch `v2-perf`)

- [x] Writers fill each block's `<longueurMin>` (the shortest document length
  in the block: tighter MaxScore bounds); MaxScore's threshold
  (`PRUNING_DOCS_PER_RESULT`) measured again at the target sizes (≥ 4M
  documents; 1–2M isn't a target).
- [x] Cheap updates: an update rewrites only what changed (the touched terms'
  last blocks and directories), in the C++ API (`NindIndexUpdate`,
  `NindTermIndex::updateTermDef`).
- [x] Updates, what's left proportional to the index: gone for Python
  (segments, hard-linked generations: `docs/proposals/segments.md`). A C++
  client writing one index in place (`NindIndexUpdate`) still rewrites a touched
  term whole on a first update after a build (builds leave no room).
- [x] Bit-packed blocks (flag 73): 18% smaller index, MaxScore 19–26% faster
  (nind ≥ 3.1 needed to read them).
- [x] Everything in the C++ API (Amose and other clients use it directly):
  `NindBm25Scorer` (block-max MaxScore), `NindIndexBuilder`, and
  `IndexUpdate`'s change logic (done: `NindIndexUpdate`); Python keeps the
  generations and publishing.

## Later

- **v1-only diagnostics.** The per-format structural statistics
  (`analyseFichierLexiconindex`/`Termindex`/`Localindex`/`Retrolexicon`
  beyond the native base) and the lexicon's own tools (`dumpeFichier`,
  `debogueIndex`, `donneCollisions`, `donneMax`, `donneClef`, and the retro
  lexicon's `dumpeFichier`) still parse v1 only and raise
  `NotImplementedError` on v2. Move them to native (see CLAUDE.md, "Planned
  follow-up work").
- **Amose and LIMA readers.** They need adapting to format v2 (nind's own
  `NindAmose` classes already write v2); until then they need nind < 3.
  From `Amose/amose/docs/search-algorithms.md` (§10, §13), for that work,
  on the Amose side (the plugin `amose_nindindex`):
  - `CoreNindIndexInvertedfileReader.cpp:249` passes a `std::list<unsigned int>`
    to `NindTermAmose::getDocList` (64-bit `NindDocId` since 3.0.0).
  - `tf` is read from the local index once per posting
    (`DocListIteratorImpl.cpp:80`, unlocked): `NindTermAmose::getDocPostings`
    (3.1.1) returns the postings with their frequencies.
  - Deletion only empties the node's local definition: postings and statistics
    keep the node until a rebuild (`NindTermAmose::removeDocFromTerm` exists).
  - One `QMutex` per reader around nind's sequential API: the `const` paths
    (`getDocPostings(…, buffer)`, `getTermDef(…, buffer)`...) are thread-safe.
  - `reset()` removes files with the old extensions (`.lexiconindex`, …), not
    `.nindlexiconindex`.
  - List mode's MaxScore is compiled out (`SATURATION`): the block descriptors
    (`NindTermIndex::getTermDirectory`, `getTermBlocks`: max frequency, shortest
    length per 128 postings) could drive it.
  On the nind side, done in 3.1.1: `NindTermAmose::addDocsToTerm` appends in
  place (node-by-node indexing, no bulk mode: per call cost flat, 12.9 vs
  66.4 µs at 50k nodes).
- **Hundreds of millions of documents** (`docs/proposals/segments.md`). Done:
  `index_jsonl(shards=N)`, a merge without lists, Python dicts or global sort,
  search across segments, updates that cost what they change, tiered merges
  (+88k documents in 2.6 s at 8.8M, build 25 s vs 46 s, identical top 10). Left:
  - [x] **Run it for real.** MS MARCO v2, 138M passages (`bench/README.md`
    section 7): builds direct and in 8 or 32 segments, updates, search with
    threads, `verify_index` on every segment (4.0G and 5.2G postings), the same
    top 10 for every layout.
  - [x] **Worst-case term.** A synthetic term in 350M documents through 4
    shards and their merge, read back (`bench/worst_case_term.py`, 2026-11-12,
    `bench/retrieval/results/2026-11-12-server/worst-case-term.log`): shards
    8.4 s and 4.38 GB each, merge 27.0 s and 17.45 GB (71 MB), `verify_index`
    clean in 16.3 s (13.59 GB), the pruned top 10 right (documents 0 to 9).
  - **Merge memory.** Postings vectors grew by doubling (18.3 GB there). Done: a
    term of a million postings or more in a shard gets its categories reserved
    from every shard's directory (1.5M documents in 3 shards: the same index as
    a direct build); on the worst-case term 18.3 -> 17.45 GB only, the ~12
    estimated was wrong. What's left, for 350M postings: the merged postings at
    16 bytes each (`NindTermIndex::Document`: 5.6 GB, 8 would do: 32-bit
    positions and frequencies), one shard's read before appending (1.4 GB),
    and the documents' lengths given as `pair<NindDocId, unsigned>` (16 bytes a
    document, 5.6 GB, freed once the writer has its copy) from the caller's
    arrays (the script's 4.2 GB). The merge is still one thread, and needs the
    shards and the merged index on disk together.
  - **MaxScore on equal scores.** The worst-case term's pruned top 10 took 41 s
    (15.5 GB): every document scores the same (length 1, frequency 1), so no
    block's bound falls under theta and nothing is skipped, ~117 ns a posting.
    Ties go by increasing id: a block whose bound equals theta, after the top
    k's last document, could be skipped. Synthetic, but a stopword in documents
    of similar lengths comes close.
  - **Local index readers.** Opening an index no longer reads a header per
    document (0.4 s at 8.8M, was 7.3 s), but the first local index lookup does,
    once (~4 min at 300M, extrapolated): store the id map in the file?
  - [x] **Names and lengths.** They were read whole at open: at 138M, 6.6 GB read
    (names 4.96 GB, lengths 1.66 GB) and 7.5 GB of the search process's memory,
    against 1.3 GB for Lucene. Names are mapped now (`NindMappedFile`: page
    cache, shared, checked lookup by lookup, whole by `check()` in
    `verify_index`); lengths are read mapped, ids left out when consecutive;
    MaxScore searches no longer take an 8-byte-per-document scores array (1 GB
    per concurrent search at 138M). 138M: open 6.4 -> 1.0 s, the process's own
    memory 5.15 -> 0.52 GiB opened, 6.50 -> 0.85 GiB after queries; same
    search speed. The names check of a sharded build: 7.2 -> 2.6 GiB.
  - **Exhaustive searches' scratch.** Still 8 bytes per document per concurrent
    exhaustive search, kept in a pool of up to one per hardware thread: 1 GB at
    138M each, but only for a top k over documents / 4000 (34,500 at 138M) or
    several categories (Amose). Accumulate in the touched documents only (sorted
    postings: the same additions in the same order) when they are few?
  - **Merges.** A commit's merges are synchronous and single-threaded (17.6 s for
    the first update of a 16-shard 8.8M build): in the background, published as
    their own generation?
  - **Writer memory.** An update needing a lookup (removal, replacement, name)
    opens the whole index, ~40 bytes per document (~12 GB at 300M): lookups in
    the files instead? (The scorers' directory caches share one budget, see "Term directories".)
  - [x] **Search at 100M+ with threads** (section 7): one index stops gaining at
    4 threads (2.6×), 8 segments reach 7× on 8–12. An exhaustive search takes 12
    bytes per document of scratch per concurrent search (per segment, so at most
    its own size at a time).
  - **Build memory.** A direct build at 138M took 102 GiB and 1,426 s (one
    writer), 4 times Lucene's 26 GiB for a similar index (13.8 vs 12.7 GiB): 23
    bytes per token, 7.4 times the index. Done:
    - [x] **The builder's buffers.** `NindIndexBuilder` writes the term index
      from 5 bytes per posting (32-bit document positions, 8-bit frequencies,
      255 and more apart) instead of 12, its buffers are reserved up front (they
      were copied at every batch), `_write_chunks` frees each tokenized chunk
      once added, the names are written without a dict. The same files; 8M:
      6.5 -> 4.3 GiB, adds 11.5 -> 3.5 s; 138M: 102 -> 57 GiB, 1,426 -> 1,127 s.
    - [x] **Segments, the documented route past ~10M documents** (README,
      quickstart, `index_jsonl`): faster builds, bounded memory, same results.
    - [x] **A memory budget**, `index_jsonl(memory_gb=X)`: the fewest shards
      (and, if needed, fewer workers) that fit, from samples of the file and a
      model of a build (`BUILD_BYTES_PER_*`: tokens, documents, and the
      vocabulary, ~1 KB per distinct term, extrapolated from the samples with
      Heaps' law); pool workers give freed memory back after each shard
      (`malloc_trim`: a worker's next shard started 0.4 GiB higher). 138M,
      8 workers: 16 GiB -> 56 segments, 14.3 GiB peak, 388 s; 12 GiB -> 86
      segments, 10.3 GiB, 400 s; 8M in 2 GiB: 13 segments, 2 workers, 1.3 GiB.
    - [x] **Term-range passes.** `NindIndexBuilder::setPostingsBudget`
      (`IndexBuilder.postings_budget`): the postings of a range of terms at a
      time, the tokens scanned once per range; the same file. 16M direct:
      4.85 -> 3.19 GiB in 4 passes, +2 s a pass; from ~4 passes the tokenizing
      phase is the peak. `memory_gb` uses up to 4 (`MAX_BUILD_PASSES`), the
      fewest that fit, before more shards; the samples count the postings
      (each document's distinct terms). Model refit on shards built alone
      (7M, 14M: within 2%): 4.5 bytes per token, 5 per posting / passes, 35
      per document, 100 per term, 300 MB per process (refit below).
    - [x] **The plan's margin.** Built in a pool, a worker's later shards start
      from what its earlier ones left and equal shards peak together: 23 shards
      planned for 14.2 GiB peaked at 14.0 to 17.8 GiB from run to run (largest
      worker 2.55 GiB, model 1.7). Planned in 75% of the budget
      (`MEMORY_GB_MARGIN`); a direct build counts its tokenizing workers, which
      parse 64 MB pieces (1/32 of the file each was 5 GiB at 138M). 138M, 8
      workers: 16 GiB -> 29 segments, 11.5-12.2 GiB, 268 s; 8 GiB -> 83
      segments, 5.8-6.3 GiB; 44 GiB -> 2 segments, 31.5 GiB, 992 s (a direct
      build needs ~44: 31 GiB and its workers, in 75%).
    - [x] **Why later shards cost more**: glibc's mmap threshold, raised to the
      size of each mmapped block freed (up to 32 MiB), so that after a first
      build a worker's buffers came from its heap, fragmented. The same 4.77M
      passages again and again in one worker: 1.45 GiB, then ~2.0 each time;
      with the threshold fixed at its default (`mallopt` in the pool workers'
      initializer, `_fix_mmap_threshold`), 1.27-1.30 each, as fast. Model refit
      on shards of 1M to 9.5M built in a worker (0 to 6% over, 1M: 14%): 4.0
      bytes per token, 250 MiB per process; margin back to 90%. 138M, 8
      workers: 16 GiB -> 20 segments (29), 12.7-13.0 GiB, 273 s; 8 GiB -> 51
      (83), 6.4-6.5 GiB, 246-254 s; largest worker 1.8 GiB (2.55).
      A direct build fixes it in the caller's process too, for good
      (`NindIndexer.FIX_MMAP_THRESHOLD`, default True): 4.77M passages 2.13 ->
      1.51 GiB, as fast (model 1.79).
    Left:
    - **Compressed tokens.** Term ids in variable-length bytes: ~2 of the 4
      bytes per token (~9 GiB of a direct 138M build), now the largest part of
      a build in passes. But the ids are the lexicon's (by bytes, not by
      frequency): short codes for frequent words need a renumbering mapped back
      when writing, a decoding in every scan and documents by byte offsets.
      Segments already bound the memory: not worth it for now.
    - **Sorted runs on disk and a merge** (Lucene's way): memory bounded
      whatever the corpus, for I/O and a merge; segments already give it.
    - [x] **What Python held.** The vocabulary was ~1 KB per distinct term in a
      build: each chunk's word list, the union, `term_to_id`, and mostly the
      lexicon writer (`addWords`: every bucket and its retro words, ~380 bytes
      a word). Tokenizer batches are packed now, the builder numbers their words
      and writes the lexicon bucket by bucket (`addSimpleWords`, 4.6x faster);
      the same files. Shards of 1M to 14M passages: -8 to -13%; refit, the model
      is ~9 bytes per token, 110 per document, 100 per term, 300 MB per process
      (the old "per term" cost was mostly that fixed part): 138M in 16 GiB now
      35 segments (56) in 267 s (388), in 8 GiB 90 segments. A direct
      `index_jsonl` kept the record ids (77 bytes per document, 10.6 GiB at
      138M), as it returned them: now packed by the workers (`_PackedNames`,
      ~24 bytes), written first (`NindDocNames.write_packed`, streamed, 12
      bytes a document besides them; the string `write` no longer copies the
      names) and returned read from the file (`_RecordNames`, as sharded
      builds; numeric ids still a list). 16M direct: 6.15 -> 4.85 GiB, 100 ->
      77 s; 138M direct: 41.6 GiB, 775 s (57 GiB and 1,127 s at 4.1.0).
    - [x] **The names check after a sharded build** merged the shards' names to
      a file then removed (5 GB written, 20 bytes per document: 2.6 GiB at 138M,
      which no number of shards divided: `memory_gb` couldn't go below ~3.9 GiB).
      `NindDocNames::checkUnique`: each shard's `check()`, their name orders
      merged through a heap; 138M: 0.01 GiB, 13.9 s instead of 19-27, nothing
      written.
    - **The model is fitted on MS MARCO v2** (shards of 1M to 14M passages). Check it on another
      kind of corpus (long documents, code: `index_files(memory_gb=...)` now
      plans too, from runs of consecutive files scaled by their sizes);
      `merge=True`'s memory isn't in the budget.
    - [x] **The benchmarks page** showed the builds and the search memory
      before these changes: stage 7 (`bench/README.md` section 7) reran
      stages 1, 2 and 5 for nind at `8ba3ff1`. 138M: one index 958 s and 55 GB
      (1,426 s, 102 GB), 32 segments 306 s and 20 GB (507 s, 30 GB); nind's own
      search memory 1.22 GB (6.98). Not rerun: 4.2.0's builds (less memory
      again, above), and the 48-thread builds (stage 3).
    - **Mapped names under a small page cache.** The harness asks every hit's
      name: at 138M with 1 GB of cache, top 1000 604 ms (48.2 when nind read
      the names whole, outside the budget; Lucene 2,022), top 10 37.2 ms
      (19.8). A name lookup touches the offsets array and the names blob: a
      few pages per hit, spread over 5 GB.
  - [x] **Updates at 138M**: +1% took 60–84 s (a new segment) against 12 s for
    Lucene and 17 s for tantivy; 12.4 s now (16M: 7.8 -> 1.6 s, Lucene 3.5 s).
    Where it went:
    - the new segment's vocabulary in a tree of every token: words are ids of
      the update's own vocabulary now, hashed once as added (`NindSegmentedUpdate`);
      the merge policy reads segment counts from the side files' headers instead
      of opening the index;
    - per token in Python (the harness's JSON parsing and `add_tokens`, 20 s at
      138M; lists of strings to C++, 4 s): `IndexUpdate.add_jsonl` parses and
      tokenizes in worker processes and hands batches to C++
      (`SegmentedUpdate.add_documents`); the harness uses it (Lucene's update gets
      the raw JSON lines too); `add_tokens` skips encoding ASCII tokens;
    - writing the new segment's term index (12 of the last 17 s): its document
      lengths, for the blocks, were a table by id only for ids starting near 0;
      an update's (and a shard's) start far from it, so a binary search per
      posting, twice. A table from the first id: also 8M in 8 shards 25 -> 18 s.
    The new segment is still written by one thread.
  - **Amose.** Adapt it to `NindSegmentedIndex`/`NindSegmentedUpdate` (compound
    words on updates, term specifics: see the proposal); `NindAmoseMerge` needs
    its CLI (below). This doesn't constrain nind's design any more.
- [x] **Concurrency benchmark** on format v2, up to 48 threads and 138M
  (section 7): 20.6× on 24 cores.
- [x] **Several callers, all systems** (`docs/benchmarks.md`, Threads; stage 6 in
  `bench/retrieval/results/2026-11-11-server`). `concurrency.py` drives any system:
  threads sharing one searcher (pyjnius and tantivy-py release the GIL too) or
  processes each opening the index. 8.8M: Lucene up to 19% more with few
  callers, a tie with 12, nind ahead past them (4,303 queries/s with 48, Lucene
  2,574). 138M: **Lucene serves more at every load**, 1.6× with 48 callers.
  - Optional: queries arriving at a fixed rate (50% and 80% of each system's
    maximum) for tail latency, closer to a service.
- [x] **Throughput at 138M.** The medians tied with Lucene's, but nind's slow
  queries were slower (99th percentile 353 ms against 247 with one caller):
  queries of many terms (8+: 231 ms against 136), most of their time in the
  window scan, a million windows a query, each sorting its terms from scratch
  (a quarter of the time), each scoring a few documents. From 5 terms, MaxScore
  now scans windows of at least 4096 documents, a term's bound there the largest
  of its blocks', the essential terms' postings added term at a time into a dense
  array, the terms' order kept from one window to the next (`scanRangeByWindow`;
  fewer terms stay document at a time: 2 terms 3.5 -> 8.3 ms the other way). 138M
  one thread: mean 37.7 -> 29.8 ms (Lucene 35.9), median 17.0 -> 16.6 (18.6), p99
  271 -> 192 (188); 8.8M mean -17%. Identical results. Under load (stage 6
  again for nind, `stage6b.sh`): 8.8M, nind first at every load (48 threads
  4,303 -> 4,847 queries/s, Lucene 2,574); 138M, nind first up to 4 threads
  (24 processes), Lucene from 8 (48 threads: nind 477 -> 519, 8 segments 673,
  Lucene 786).
- **Many threads on a large index.** At 138M nind's threads scale less than
  Lucene's past 8: with 48, repeated runs give nind 634–642 queries/s, Lucene
  753–770 (`scale-repeat.txt`; stage 6b's 519 was a low run). perf at 12 and 48
  threads: the same profile, no lock; per-core efficiency with hardware threads,
  memory traffic (each search decodes its blocks into its own buffers)?
- [x] **Term directories at 138M.** The scorer's directory cache (256 MB, emptied
  when full) holds a fifth of what 2,000 queries need: their 3,737 terms have
  15M blocks of 88 bytes (1.3 GB; "you": 286k blocks, 25 MB). With 2 GB, the
  138M mean is 6% lower (34.8 -> 32.8 ms), 8.8M unchanged; and each query also
  rebuilds its terms' block bounds from their directories (4–5%). Tried: the
  least recently used evicted instead of everything, at 256 MB: no gain at 138M,
  -2–4% at 8.8M (the working set doesn't fit, whatever goes). Done: the blocks'
  bounds without the idf cached with their directory for the parameters last
  asked (a bound: multiplicity * (idf * tf), the same value), the blocks read in
  the directory instead of copied each query, parsing reserving its blocks:
  138M mean -3.5%, 8.8M -2–4%, medians -2–4%, identical results. Then, with
  long documents (see "Long documents"): a cached block takes 32 bytes and its
  bound 8 (first, last, offset, length, count, largest frequency: what a scan
  reads; the impacts only for the bounds, from the directory read again when the
  parameters change), the terms used longest ago dropped past the limit (down to
  3/4 of it) instead of everything, the limit 1 GB by default
  (`NindBm25Scorer::setDirectoryCacheBytes`, `NindEngine(directory_cache_mb=)`),
  shared by an index's segments by their documents. A query set's directories:
  ~0.43 GiB of a search process's own memory after a pass (MS MARCO v2 138M
  passages 0.80 -> 1.22 GiB, 10.96M documents 0.31 -> 0.74). Top 10 medians:
  138M passages 19.4 -> 16.8 ms, long documents 6.65 -> 4.55 ms (the server
  busy, timed alternately; identical results on every dev query).
- [x] **A search process's own memory**, 138M: nind 1.06 GB, Lucene 0.83 (its JVM),
  tantivy 0.04 (both map their index). `NindEngine(map_lengths=True)` reads the
  documents' lengths in their mapped files (none of the process's memory: 0.33
  GiB after queries instead of 0.85, opened in 0.6 s instead of 1.0) for 3-6%
  slower searches (4 KB pages, not a copy's huge pages: lengths on fewer bytes
  wouldn't help, see "Search, what's left"); copied by default. Update lookups
  map them. Left: the term index's and lexicon's indirection maps; the directory
  cache takes up to 1 GB since (its default, see "Term directories": ~0.4 GiB
  for a query set).
- [x] **Top 100** in the comparison benchmark.
- **Stopwords kept at scale.** MS MARCO v2 138M, top 10 on one thread: 138 ms vs
  36 ms for Lucene (16M: 15.5 vs 6.1 ms) with 3.2.0. With the windowed scan
  (5 terms or more) nind is level with Lucene from 5 terms; short queries were
  far behind (4 terms 58.6 ms against 16.4): a stopword's hundreds of thousands
  of blocks each ended a window of the document-at-a-time scan. Windows now also
  when the terms average 8 blocks or more per 4096 documents (102 of 153 short
  queries with stopwords, 5 of 637 without): 3 terms 19.9 -> 9.8 ms (Lucene 9.4),
  4 terms 58.6 -> 23.7 (16.4); median 42.4 -> 32.2 ms (28.8), mean 66.6 -> 59.8
  (46.7, 500 queries). Left: queries of 10 terms or more (282 ms against 169).
- **Long documents** (MS MARCO v2.1, 10.96M web pages, 13.05G tokens; `bench/README.md`
  section 8). Done: lexicons of over 16.7M words (39.3M here) no longer break the writers
  (`NindPadFile::MAX_ENTRIES_BLOC_SIZE`). Left, all from stage 8:
  - [x] **Search on one thread** (stage 9: 3.21 ms against Lucene's 3.86, nind ahead at every size;
    the TREC topics alone: 6.31 against 5.36): 6.73 ms against Lucene's 3.86 (p99 62.6 vs 36.5) where nind led
    on passages; it leads at 1M documents, trails from 4M. Measured (`nind-bench/scripts`:
    `per_query.py`, `block_bounds.py`, `profile_queries.py`; socket 1, the other busy):
    - every query of 3 terms or more is slower, by 2.4 times at the median (1.6 to 3.6 for 80%
      of them); 4 terms 6.00 ms against 2.21;
    - not the bounds: a block's bound (its largest frequency with its shortest length) is 4%
      over its best posting's weight at the median, 14% at the 90th percentile (passages: alike);
    - not the windows: 3 and 4 terms are windowed here (dense lists), and slower document at
      a time (4.90 and 8.83 ms against 3.96 and 5.95);
    - not the lengths on 4 bytes (some documents over 65,535 tokens): on 2 bytes, the same times;
    - the work per posting: counted in the window scan, ~70 ns per essential posting on both
      corpora (5 terms: 129,900 postings a query here, 478,200 on the 138M passages, which also
      have 12 times the windows and 16 times the blocks: the overheads Lucene pays more for);
      2.63 instructions per cycle, 1.4% branch misses, ~390 instructions per essential posting.
      Lucene does the same work at ~25 ns: blocks decoded and scored in batches, with vectors
      (Panama, 512 bits here). nind's wheel is compiled for generic x86-64 (no AVX), its loop
      scalar and per posting: the bitset, the window's posting list, a prefetch, the position,
      the length, BM25 with a division; then a second pass over the touched documents.
    Tried, all with identical results (`exact_results.py`: every dev query's top 10 and top 100,
    ids and scores, on both corpora), timed alternately against HEAD (`ab.sh`; the server busy):
    - a block's postings weighed at once (`bm25Weights`, in its own file, `-ffp-contract=off
      -fno-trapping-math`, `target_clones` AVX-512/AVX2/default: vectorized): slower, 6.55 ->
      6.87 ms here, 5 terms on passages 31.9 -> 36.6: a window has ~16 postings of an essential
      term here, ~5 on passages, too few for the call, the gathers and a second pass. Dropped;
    - a touched document rejected before its position and length are read: kept, exact;
    - **the directory cache**: at 4 GB instead of 256 MB, 6.55 -> 3.65 ms (round 2: 4.93) here,
      19.3 -> 17.1 ms on passages. A query set's directories take ~1.7 GB on both corpora (18.4M
      blocks of 88 bytes and a bound), so the cache empties and refills, and queries parse their
      terms' directories and recompute their bounds again (the profile's ~15% understated it).
    Done: compact cached blocks, eviction of the terms used longest ago, 1 GB by default (see
    "Term directories at 138M"): 6.65 -> 4.55 ms here (Lucene 3.86 on the idle server; the
    stage to run again), 19.4 -> 16.8 on passages. Then, each exact, timed alternately:
    - decoding (a quarter of a search's samples): a block's bits unpacked from a zero-padded copy,
      one 64-bit load a value, then with the width a constant (a template per width), postings
      constructed in place (no zeroing resize): 1% at most, dropped;
    - the touched documents filtered without a branch (a list of those that may reach theta,
      then the probes on them; the test's outcome was unpredictable): 4.45 -> 4.18 ms, kept.
    Left: what remains is spread over each window (its blocks' bounds, the essential terms'
    postings one at a time, their lengths read).
  - [x] **Build memory**: 77.5 GB for one index (6 bytes a token, Lucene 20.9 GB); 8 segments 69
    GB (8 builds at once, nothing bounds them without `memory_gb`). Done: without a local index the
    builder keeps documents compact (`IndexBuilder.keep_tokens`, `NindIndexBuilder::setKeepTokens`:
    their distinct terms, 4 bytes each, and frequencies above 1 apart, 4 more, in chunks of 2^20,
    nothing copied as they grow; the same term index, tested), and `index_jsonl` adds each
    tokenizer batch as it comes (direct) or each piece once tokenized (shards) instead of holding
    them all. Here 2.7 tokens a posting: MS MARCO v2.1's first 4M documents, direct, 31.05 ->
    23.14 GiB (586 -> 473 s), with a 2 GiB postings budget 16.85; v2 passages (1.2 tokens a
    posting): the same. The `memory_gb` model of a compact build counts postings
    (`BUILD_BYTES_PER_KEPT_POSTING` 5, `BUILD_BYTES_PER_REPEATED` 4: the samples count the postings
    of a frequency above 1), refit on shards built by a pool worker: long documents 0.98 to 1.08
    of the model, passages 1.04 to 1.21.
  - **Index size**: 11.2 GB against Lucene's 8.45, 9.9 GB since format v3 (stage 10; the analysis below is v2's) (`nind-bench/scripts/term_index_parts.py`,
    `postings_bytes.py`). The term index, 10,235 MB: blocks 7,655 MB for 4.69G postings (1.63 bytes
    each; Lucene's `.doc` 7,668 MB for all of them: the same), their directories 1,044 MB (28 bytes a
    block: first, last, count, largest frequency, shortest length, offset, length, impacts), 38.9M
    terms of 128 postings or fewer inline, 129M postings, ~1,143 MB (29 bytes a term: its header,
    a gap and a frequency byte a posting, where Lucene folds a frequency of 1 into the gap) and
    their indirections, 393 MB (10 bytes a term). Packing the widest 10% of a block's values apart
    (Lucene's PFor) would save ~6% of the blocks. What's left is in the format (a v3): smaller
    directories (offsets from the lengths, impacts on fewer bytes), short lists with frequencies of
    1 folded, rare terms' postings in the lexicon. Done: format v3 (`docs/proposals/format-v3.md`):
    the term index 10,235 -> 8,855 MB here (-13.5%), 7,908 -> 7,237 MB on the 138M passages (-8.5%),
    identical results, searches 1-5% faster. Left: patched blocks (~7% of the bodies), the lexicon
    (996 MB against 727).
  - [x] **The 32-segment index's first update** merged a tier of 9.76M documents: 1,689 s for +1%
    (11.9 s for 8 segments). `MAX_MERGED_DOCS` counts documents, not their tokens: a tier of long
    documents is many times the work. Done: a second limit, the merged segments' term index bytes
    (`NindSegmentedUpdate::Options::maxMergedBytes`, `IndexUpdate.MAX_MERGED_BYTES`: 512 MiB, ~5M
    passages; a segment at half of it full). The 32 segments here (~350 MB each) are full: the
    update writes its segment.
- **Latency varies over time, not between pinnings.** The same search, one
  process per run: 2.12 or 2.67 ms (8.8M, one thread), seen again while
  measuring (runs of a setting 10-20% apart, the code path unchanged); THP
  ruled out. One CPU against twelve on the idle machine (2026-11-12, 10
  processes each, alternated, 3 passes of 6,980 queries;
  `results/2026-11-12-server/latency-pinning.jsonl`): no difference, a process
  free on 12 CPUs migrates 0-1 times in 3 passes; both at 2.37-2.40 ms, except
  4 consecutive runs (2 of each) at 2.23-2.25 and the first run's last 2
  passes at 1.88: a state of the machine, changing within a run (other
  services on the server; CPU frequency?). So compare settings in alternated
  runs, several each, as the benchmarks do.
- [x] **Index larger than memory** (section 7): with 1 GB of page cache for a
  14 GB index, nind's top 10 is unchanged; 8 segments with 8 threads lose
  their lead (3.8 -> 19 ms).
- **Search, what's left** (done in 3.1.2–3.2: windowed block-max MaxScore,
  intra-query threads with a persistent pool, impacts, a directory cache,
  length prefetching; MS MARCO 8.8M top 10: 2.4–2.5 ms on one thread, about
  1.5× Lucene's 1.6 ms). perf shows the window scan at ~70% of a search and
  charges it to the length of each scored document and the BM25 division;
  decoding ~17%. Tried after 3.2.0 and dropped, measured with alternated runs
  (identical results each time):
  - batch scoring (a decoded essential block's contributions computed at once,
    lengths gathered first): +1–2%, no gain;
  - re-sorting the window's terms from the previous order (nearly sorted):
    +4%;
  - lengths on one byte (Lucene's norms, 8.8 MB instead of 17.7): no gain
    (2.63 vs 2.58 ms), so scores weren't changed for it.
  So the cost isn't the lengths' memory: ~70 ns (~250 cycles) per scored
  document goes to instructions spread over windows and probes. Done since:
  windows of documents scored term at a time into an array and a bitset, as
  Lucene's MaxScoreBulkScorer, for queries of 5 terms or more (see "Throughput
  at 138M"; the re-sorting above pays there: a million windows a query). Left:
  the same for fewer terms without the cost it has there (2 terms: 2.4× slower
  at 138M; fixed costs per window), compare documents scored per query with
  Lucene's, SIMD decoding. Several categories (Amose) aren't pruned yet.
- **Large k on small corpora.** The v2 exhaustive path is ~25% slower than v1
  at top 1000 on 1–2M documents (block decoding); not a target size.
- **Original author's to-do.** `NindLexiconIndex::addWord` doesn't check that
  words are UTF-8.
- **`NindLexiconAmose::getWord`.** It reads past the end of the component list
  for the lexicon word `§` alone (undefined behaviour).
- **CLI for Amose/LIMA multi-process indexing.** A small C++ program running
  `NindAmoseMerge` over shard prefixes.
- **Milvus integration** (`examples/milvus/`, `docs/milvus.md`; a proof of
  concept since 4.2.0). Left:
  - Ship it: a `nind.milvus` module with a `milvus` extra (pymilvus 3.0) instead of a file to copy.
  - Avoid the Milvus query that fetches `output_fields` and applies filters (one
    round trip, 5–7 ms: a search with fields is on par with Milvus's own): store
    chosen fields with nind, or filter values as nind document masks.
  - Analyzers beyond standard/whitespace/lowercase/stop words (stemming, languages,
    Milvus's built-in stop lists such as `_english_`) as nind tokenizer options.
  - Writes logged so that a failure between Milvus and nind repairs itself
    (today: `rebuild_bm25`).
  - Insertion at 8.8M is 28% slower than Milvus's (segment merges during the load:
    one update per 500k rows); merge only at the end of a bulk load.
  - `bm25_batch` isn't thread-safe; `using_database` isn't followed.
