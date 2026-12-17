# 2026-12-16 — Independent fact-check: N-gram / PLE research note

Checked: docs/research/2026-12-16-topic-ngram-ple.md (the "note").
Checker: independent worker, 2026-12-17. Method: per the task, I first searched the
open questions on my own and drafted Part 1 below from my own primary-source reads,
then opened the note and re-checked every ledger row (D1–D25, V1–V9, Q1–Q21,
G1–G13, A1–A11, E1–E6 = 85 rows) against the cited URLs myself. Every cited URL was
opened by me (arXiv abs/HTML, HF raw files, HF API, GitHub raw, the V4.1 tech-report
PDF and the Qwen tech-report PDF extracted in full). No claim below rests on a
search-engine snippet alone.

## Verdict summary

| verdict | count |
|---|---|
| confirmed | 85 |
| wrong | 0 |
| not in the source | 0 |
| source unreachable | 0 |

Caveats that do not change any verdict (detailed in Parts 4–5):

1. **V9 page locator is off.** Content confirmed in §4.2.2, but the printed page is
   22, not 18 (section number is right).
2. **D4/D5/D7/D8 and G9 cite `arxiv.org/e-print` (.tex line numbers).** I verified the
   same text verbatim in the rendered HTML v2 (2601.07372v2, 2607.02770); I did not
   unpack the .tex tarballs. Quotes match exactly.
3. **D16 is a real internal inconsistency in the paper** (abstract "MMLU +3.4" vs
   Table 1's 57.4→60.4 = +3.0). New observation: +3.4 is exactly the **MMLU-Redux**
   delta (60.6→64.0), so the abstract likely conflated the two benchmarks.
4. **New source-side discrepancy found while checking G10/A3:** the Gemma 4 report's
   Table 1 lists the E2B PLE embedder as **2,340M**, but the config-derived count is
   262,144 × 35 × 256 = **2,348.8M** (the E4B figure 2,820M ≈ derived 2,818.6M checks
   out). The note quotes the report faithfully and does not claim equality, but the
   ~0.4% gap is unexplained and needs a caveat if used on screen.
5. The note's A5 hedge ("Table 5 does not define whether Engram Vocab Size is per
   head") is stricter than needed: paper Eq. (1) defines one table per (order, head)
   pair, and d_mem = 1280 over 16 slots pins 80 dims/head; the per-token byte figure
   is identical under either reading anyway.

## Part 1 — My independent answer (written from my own searches before checking the note)

**Question: does any Qwen model, including Qwen4, use an n-gram lookup table or
per-layer embeddings? How does it compare with DeepSeek Engram and with Gemma's PLE?**

**Yes — and Qwen calls its version "PLE" too, which collides with Google's acronym.**

What I found, from the primary sources:

- **Qwen3.8-Flash-Next** (`Qwen/Qwen3.8-Flash-Next`, `model_type: qwen4_exp`,
  `Qwen4ExpForConditionalGeneration`) ships a hashed n-gram embedding table:
  `config.json` has `ngram_size: 3`, `ngram_vocab_size_base: 20000000`,
  `heads_per_ngram: 8`, `ple_embed_dim: 2560`, `ple_layer_ids: [2]`,
  `ple_conv_kernel_size: 4`, `hc_count: 4` (HF raw config.json, opened 2026-12-17).
  Its model card: "Number of Parameters: 125B with 6B activated, plus 51B n-gram
  embedding and 4B MTP … N-gram Embedding: 20,000,000 (bigrams/trigrams at layer 2)".
- **Qwen4-35B-A3B** (`Qwen/Qwen4-35B-A3B`, `model_type: qwen4_moe`,
  `Qwen4MoeForConditionalGeneration`) is the same design at smaller scale:
  "35B with 3B activated, plus 20B n-gram embedding and 2B MTP", base
  `10000000`, `ple_layer_ids: [2]`, `ple_embed_dim: 2048`, padding multiple 512
  (HF README + config.json, opened 2026-12-17).
- The **QwenLM/Qwen4 README** frames both as early architectural releases: the
  changes are shipped "before the full Qwen4 model family is built on top of them",
  and "the embedding table can be offloaded to host memory and overlapped with model
  computation through asynchronous prefetching". So strictly: released Qwen-branded
  models with this table are Qwen3.8-Flash-Next and Qwen4-35B-A3B; the full Qwen4
  family is announced to build on it, not yet (as of 2026-12-17) a separate release
  I could verify.
- **Mechanism (transformers `qwen4_moe`, opened 2026-12-17):** raw token IDs are
  suffixed into bigram/trigram contexts; each context is mixed with SplitMix64-derived
  odd multipliers via XOR, reduced modulo per-head prime bucket sizes, offset into one
  concatenated `nn.Embedding` (16 heads = (3−1)×8; 128 dims/head for Qwen4, 160 for
  Qwen3.8). `Qwen4MoeTextPLELayer`'s docstring: "Inject hashed n-gram features into
  every hyper-connection stream. PLE projects each token's concatenated n-gram
  embedding to a shared value and one key per residual stream." Gate =
  sigmoid(signed-sqrt of normalized dot/sqrt(hidden)); output passes a dilated
  depthwise conv (kernel 4, dilation 3) and is added residually **before attention at
  layer 2 only** (`hidden_states = hidden_states + self.ple(...)`). The config field
  `ple_layer_ids` is documented as "One-indexed decoder layer ids that use Per-Layer
  Embedding (PLE)".
- **Training (Qwen3.8-Flash-Next tech report, §2.3, §3.1):** 300 tokens/active-param
  ablations; placement at layer 2 chosen so host prefetch overlaps layer-1 compute;
  table on Adam with weight decay disabled, key/value projections on Muon; token
  normalization was tried "but … we observed no consistent performance gains"; vocab
  scaling lowers loss monotonically (1.585→1.526 at 200×) while downstream metrics
  saturate/fluctuate; under a fixed parameter budget, a 25% n-gram allocation lowered
  loss (1.202→1.197) with "no clear improvement over the MoE-only baseline".

**vs DeepSeek Engram.** Same mechanism family — Qwen's tech report cites Engram
(Cheng et al., 2026, arXiv 2601.07372) directly in its §2.3 motivation. DeepSeek's
paper primitive: tokenizer-compressed (NFKC/lowercase canonical IDs, 23% vocab
reduction on a 128k tokenizer) suffix n-grams, K hash heads per order into
prime-sized tables (Eq. 1), concatenated into d_mem, per-branch RMSNorm-dot gates
(Eq. 4), kernel-4 dilation-N conv with SiLU and residual add (Eq. 5), shared W_V with
M distinct W_K for multi-branch. Production DeepSeek-V4.1-Flash scales this to 196B
Engram params at zero-indexed layers [1,14], orders {2,3,4}, 8 heads, FP8 tables with
RDMA host prefetch, **omits the conv**, and trains tables with a momentum/Sinkhorn
update at 5× LR instead of Adam. Differences from Qwen: DeepSeek compresses token IDs
before hashing (Qwen hashes raw IDs); the paper injects at layers [2,15] (Qwen: layer
2 only); V4.1 drops the conv and uses Sinkhorn updates; Qwen injects into
hyper-connection streams with a signed-sqrt gate (the paper's Eq. 4 is a plain
sigmoid — V4.1's reference `inference/model.py` uses the signed-sqrt form, as does the
official demo).

**vs Gemma PLE.** A false friend. Gemma 3n introduced Per-Layer Embeddings as a
**single-token-ID, direct-index** table of shape [vocab, layers, per_layer_dim]
(262,144 × L × 256; OOB ids → row 0), combined with a projected input embedding and
scaled by 1/sqrt(2) (`google-deepmind/gemma` gemma3n `_modules.py`), then gated into
**every** block via GELU(linear(hidden)) × slice, projected, RMSNormed, added to the
block output. Purpose: parameter efficiency / keeping PLE data off the accelerator
("The PLE data can be generated separately, outside the operating memory of the
model, cached to fast storage", gemma.ai/models/gemma-3n). Gemma 4 E2B/E4B reuse it
("E2B and E4B use per-layer embeddings as in Gemma 3n … making them 2.3B and 4.5B
effective out of 5B and 8B total parameters", arXiv 2607.02770); Gemma 4 31B and
26B-A4B set `per_layer_input_dim=0` (gemma4 `_gemma4.py`). No hashing, no multi-token
keys, no collisions, no single injection point. So: Qwen "PLE" ≈ DeepSeek Engram
(hashed n-gram conditional memory); Gemma "PLE" is a different object entirely.

## Part 2 — Ledger check (every row, with the quote I found)

Legend: C = confirmed, W = wrong, N = not in source, U = unreachable. Quotes are the
exact text I located at the cited source on 2026-12-17.

### DeepSeek Engram paper (arXiv 2601.07372v2; abs page + HTML v2)

| id | verdict | evidence found |
|---|---|---|
| D1 | C | abs page: "Conditional Memory via Scalable Lookup: A New Axis of Sparsity for Large Language Models"; history "v2 Sun, 12 Jul 2026". |
| D2 | C | Engram README: "This repository contains the official implementation for the paper"; "The provided code is a demonstration version intended to illustrate the data flow. It mocks standard components (like Attention/MoE/mHC)". |
| D3 | C | §2.1: "collapses raw token IDs into canonical identifiers based on normalized textual equivalence (using NFKC …, lowercasing, etc.)"; "achieves a 23% reduction in the effective vocabulary size for a 128k tokenizer". |
| D4 | C | §2.2: "we employ K distinct hash heads for each N-gram order n. Each head k maps the compressed context to an index within an embedding table E_{n,k} (of prime size M_{n,k})"; "We construct the final memory vector e_t … by concatenating all retrieved embeddings". |
| D5 | C | Eq. (4): "α_t = σ( RMSNorm(h_t)^T RMSNorm(k_t) / sqrt(d) )". |
| D6 | C | §2.3: "they inherently lack contextual adaptability and may suffer from noise due to hash collisions or polysemy"; "if the retrieved memory e_t contradicts the current context h_t, the gate α_t tends toward zero, effectively suppressing the noise". |
| D7 | C | §2.3: "Using a kernel size w (set to 4), dilation δ (set to the max N-gram order) and SiLU activation"; "H^{(l)} ← H^{(l)} + Y". |
| D8 | C | §2.4: "a single sparse embedding table and a Value projection matrix W_V are shared across all M branches, whereas M distinct Key projection matrices {W_K^{(m)}}". |
| D9 | C | §4.1: "All models are pre-trained on a corpus of 262 billion tokens and we utilize the tokenizer from DeepSeek-v3"; "We utilize a 30-block Transformer with a hidden size of 2560". |
| D10 | C | §4.2/Table 1 caption: "reallocating parameters from routed experts (72 → 55) to a 5.7B-parameter Engram memory"; "instantiate the module at layers 2 and 15 and set the maximum N-gram size to 3, the number of heads to 8, and the dimension to 1280". |
| D11 | C | Table 1 / Appendix A: "Total Params 4.1B 26.7B 26.7B 39.5B"; "# Engram Params - - 5.7B 18.5B"; activated "3.8B" for all three sparse models. |
| D12 | C | Appendix A table: "Engram Vocab Size - - 2262400 7239680"; "Engram Num Head - - 8 8"; "Engram Layer - - [2,15] [2,15]"; "Engram N-gram - - [2,3] [2,3]". |
| D13 | C | §4.2: "the embedding parameters are updated using Adam … with a learning rate scaled by 5× and no weight decay, while the convolution parameters are initialized to zero"; Appendix A: "Engram Lr Multipler … x5", "Engram Weight Decay … 0.0", "Engram Conv Zero Init … True". |
| D14 | C | Table 1: "MMLU (Acc.) 5-shot 48.6 57.4 60.4 60.6"; "BBH (EM) 3-shot 42.8 50.9 55.9 57.5". 57.4→60.4 = +3.0. |
| D15 | C | Table 1: "HumanEval (Pass@1) 0-shot 26.8 37.8 40.8 38.4"; "MATH (EM) 4-shot 15.2 28.3 30.7 30.6". |
| D16 | C | Abstract: "MMLU +3.4; CMMLU +4.0" vs Table 1 MMLU 57.4→60.4 (+3.0). Inconsistency is real. My addition: MMLU-Redux 60.6→64.0 = +3.4 exactly, so the abstract likely mislabeled MMLU-Redux. |
| D17 | C | §4.3: "Although it does not yet strictly dominate Engram-27B on every task, this is likely an artifact of under-training."; Table 1 HumanEval 40.8→38.4. |
| D18 | C | Abstract: "Multi-Query NIAH: 84.2 to 97.0"; Table 2: MoE-27B (50k) MQ 84.2 vs Engram-27B (46k) 97.0. |
| D19 | C | §5.1: "Engram-27B (46k) is selected because it exhibits the same pre-training loss as the fully trained MoE-27B (50k). This creates a controlled 'Iso-Loss' setting". |
| D20 | C | §6.3: "Factual knowledge benchmarks suffer a catastrophic collapse, retaining only 29–44% of the original performance (e.g., TriviaQA at 29%)"; "reading comprehension tasks … retaining 81–93% (e.g., C3 at 93%)". |
| D21 | C | §6.4 Table 4: "Hardware NVIDIA H800 Workload 512 Sequences Sequence Length Uniform(100,1024)"; "100B-parameter Engram layer entirely offloaded to host memory"; "peaking at only 2.8% on the 8B backbone" (6,315.52→6,140.02 tok/s = 2.78%). |
| D22 | C | §3.1: "reallocating roughly 20%–25% of the sparse parameter budget to Engram yields the best performance"; "the location of this optimum is stable across regimes (ρ≈75%–80%)". |
| D23 | C | engram_demo_v1.py: "gate = (normed_key * normed_query).sum(dim=-1) / math.sqrt(backbone_config.hidden_size)"; "gate = gate.abs().clamp_min(1e-6).sqrt() * gate.sign()"; "gate = gate.sigmoid()". Paper Eq. (4) has no signed sqrt. |
| D24 | C | Abstract: "Mechanistic analyses reveal that Engram relieves the backbone's early layers from static reconstruction, effectively deepening the network for complex reasoning"; "delegating local dependencies to lookups, it frees up attention capacity for global context". |
| D25 | C | Abstract: "we introduce conditional memory as a complementary sparsity axis". |

### DeepSeek-V4.1-Flash (HF repo, opened 2026-12-17)

| id | verdict | evidence found |
|---|---|---|
| V1 | C | README: "Engram conditional memory (196B parameters, sparsely accessed via token-based lookup)"; also "552B backbone parameters and 196B Engram parameters". |
| V2 | C | inference/config.json: "vocab_size": 129280, "dim": 5120, "hc_mult": 4, "engram_layer_ids": [1, 14], "engram_vocab_size": 16000000, "engram_num_embeddings": [384006168, 384016682], "engram_max_ngram_size": 4, "engram_compressed_vocab_size": 99092, "engram_n_heads": 8, "engram_head_dim": 256. |
| V3 | C | Tech report §2.4.2 (printed p.13): "We allocate 196B Engram parameters evenly across two modules. Each module uses N-gram orders {2, 3, 4}, with 8 hash heads and a total embedding dimension of 2048 per order. Each head indexes a table of approximately 16M entries, with table sizes chosen to be distinct primes."; "The modules are placed at layers 1 and 14 (zero-indexed)". |
| V4 | C | §2.4.2: "Both the embedding tables and the key/value projections use FP8 precision."; "deterministic addressing enables embeddings to be prefetched from host memory via background RDMA transfers, with prefetching for the first module overlapping computation in the first Transformer block". |
| V5 | C | §2.4.2: "we omit the short causal convolution because its performance gains do not justify the added complexity in our inference stack". |
| V6 | C | inference/engram.py: "Map every token id onto a smaller id space where tokens that normalize alike collapse together."; multipliers "Kept odd, and bounded so that token_id * multiplier cannot overflow int64"; "rolling = torch.bitwise_xor(rolling, products[..., i])"; "hashes.append(rolling.unsqueeze(-1) % self.primes[:, i - 1])"; "return torch.cat(hashes, dim=-1) + self.offsets". |
| V7 | C | inference/model.py: "fp8_block_size = 32"; table "dtype=torch.float8_e4m3fn" with "self.scale = nn.Parameter(torch.empty(self.part_num_embeddings, dim // self.block_size, dtype=scale_dtype))" (scale_dtype = float8_e8m0fnu, 1 byte → 8 scale bytes per 256-d row); comment "the table stays fp8 as stored: rows are dequantized with scale on lookup". |
| V8 | C | model.py: "self.wkv = Linear(n_hash_cols * layout.head_dim, args.dim * (args.hc_mult + 1))" with n_hash_cols = (4−1)×8 = 24; "gate = torch.sigmoid(torch.copysign(dot.abs().clamp_min(self.clamp_value).sqrt(), dot))" (comment: "signed sqrt before the sigmoid, matching the training kernel"); result "(h + gate.unsqueeze(-1) * value.float().unsqueeze(-2))". |
| V9 | C (locator off) | §4.2.2: "use Sinkhorn-balanced update for all embeddings and prediction head"; "Following (Cheng et al., 2026b), the learning rate of Engram is scaled by 5×." Section correct; printed page is 22, note says p.18. |

### Qwen (model cards, configs, transformers, tech report, QwenLM/Qwen4 README)

| id | verdict | evidence found |
|---|---|---|
| Q1 | C | Qwen4-35B-A3B README: "Number of Parameters: 35B with 3B activated, plus 20B n-gram embedding and 2B MTP"; "N-gram Embedding: 10,000,000 (bigrams/trigrams at layer 2)". |
| Q2 | C | Qwen3.8-Flash-Next README: "Number of Parameters: 125B with 6B activated, plus 51B n-gram embedding and 4B MTP"; "N-gram Embedding: 20,000,000 (bigrams/trigrams at layer 2)". |
| Q3 | C | Qwen4-35B-A3B config.json: "dtype": "bfloat16", "hc_count": 4, "heads_per_ngram": 8, "hidden_size": 2048, "ngram_size": 3, "ngram_vocab_size_base": 10000000, "make_ngram_vocab_size_divisible_by": 512, "ple_embed_dim": 2048, "ple_layer_ids": [2]. |
| Q4 | C | Qwen3.8-Flash-Next config.json: same fields with 2560 / 20000000 / 128 / ple_embed_dim 2560 / ple_layer_ids [2]. |
| Q5 | C | transformers configuration_qwen4_moe.py: "ple_layer_ids … One-indexed decoder layer ids that use Per-Layer Embedding (PLE)."; "ple_embed_dim … Total dimension of the embeddings concatenated from all n-gram heads in each PLE module."; "heads_per_ngram … Number of independently hashed embedding heads for every n-gram order." |
| Q6 | C | modeling_qwen4_moe.py: "self.ngram_heads = (self.ngram_size - 1) * self.heads_per_ngram"; "head_dim_per_ngram = embedding_dim // self.ngram_heads"; "padded_vocab_size = math.ceil(self.total_vocab_size / ngram_vocab_divisor) * ngram_vocab_divisor"; "self.ngram_embedding = nn.Embedding(padded_vocab_size, head_dim_per_ngram)". 2048/16 = 128; 2560/16 = 160. |
| Q7 | C | modeling: "multipliers.append(2 * (_splitmix64(value) % half_bound) + 1)"; "mixed_ids = shifted_tokens[0] * self.layer_multipliers[0]"; "mixed_ids = torch.bitwise_xor(mixed_ids, shifted_tokens[position] * self.layer_multipliers[position])"; "ngram_ids = torch.remainder(mixed_ids.unsqueeze(-1), head_vocab_sizes.view(1, 1, -1))"; primes via "_find_nth_prime_after(self.ngram_vocab_size_base - 1, global_head_idx + 1)"; offsets are cumulative sums computed in __init__ (fixed, not learned). |
| Q8 | C | modeling Qwen4MoeTextPLELayer docstring: "PLE projects each token's concatenated n-gram embedding to a shared value and one key per residual stream."; "gate = (key_normed * query_normed).sum(dim=-1, keepdim=True) / math.sqrt(self.hidden_size)"; "gate = gate.abs().clamp_min(1e-6).sqrt() * gate.sign()"; "gated_value = torch.sigmoid(gate) * value.unsqueeze(-2)". |
| Q9 | C | modeling: "conv_kernel_size = config.ple_conv_kernel_size"; "conv_dilation = config.ngram_size"; "output = gated_value + self._short_conv(gated_value_normed)"; decoder: "if self.ple is not None: hidden_states = hidden_states + self.ple(...)" immediately before "self.attn_hyper_connection(...)". |
| Q10 | C | Qwen tech report §3.1 (printed p.16): "the key/value projection in N-gram embedding layers" (Muon list); "the n-gram embedding table runs on Adam with weight decay disabled". |
| Q11 | C | §2.3.2 (p.15): "token normalization for vocabulary compression (Cheng et al., 2026) … Despite these efforts, we observed no consistent performance gains in our training recipe." |
| Q12 | C | Table 7 (pp.14–15): "w/o N-gram emb. 1.585 … 45.44"; "2nd 1.541 … 47.94"; "Distributing the same parameter budget across multiple layers yields no consistent benefit. A single N-gram embedding layer is sufficient."; "We place it at Layer 2, allowing host-memory prefetching to overlap with the computation of the first layer." |
| Q13 | C | Table 9 (p.15): None "1.585 62.78 33.43 … 32.52 … 53.40 … 54.06"; 20× "1.553 64.14 34.46 … 37.38 … 57.13 … 55.94". All five deltas match the note. |
| Q14 | C | Table 9: "50× 1.541 64.71 35.80"; "100× 1.534 64.70 35.87"; "200× 1.526 64.85 35.21". MMLU-Pro peaks 35.87 then falls to 35.21. |
| Q15 | C | §2.3.2: "Loss decreases mono- tonically as the N-gram vocabulary grows, while downstream performance does not follow the same trend." |
| Q16 | C | Table 8 (p.15): "None (0%) 1.202 5.55 68.25 … 74.79 …"; "10× (25%) 1.197 5.55 67.71 … 73.65 …"; "downstream benchmarks show no clear improvement over the MoE-only baseline". |
| Q17 | C | QwenLM/Qwen4 README: "the embedding table can be offloaded to host memory and overlapped with model computation through asynchronous prefetching". |
| Q18 | C | Tech report §2.3 (p.14): "We use 300 tokens per active parameter (TPP) throughout experiments." |
| Q19 | C | vllm/models/qwen4_exp/common/ngram_embedding.py: "PLE table loaded into pinned CPU memory and looked up through UVA."; "supports_prefetch: ClassVar[bool] = True" (pinned class); side-stream prefetch ("self._prefetch_stream = torch.cuda.Stream(...)"); "Bind the checkpoint files of a disk-offloaded table after loading." (bind_file_shards). |
| Q20 | C | llama.cpp conversion/qwen4exp.py: @ModelBase.register("Qwen4ExpForConditionalGeneration", "Qwen4ExpForCausalLM", "Qwen4MoeForConditionalGeneration", …); "ple_layers = [i - 1 for i in hp.get(\"ple_layer_ids\") or []]"; "if \".ngram_embedding.shard_\" in name: yield from self._place_ple_shard(...)" (shards concatenated by index, "the shards concatenate into a tensor of well over 100 GB"). |
| Q21 | C | QwenLM/Qwen4 README: "Qwen3.8-Flash-Next upgrades the model systematically along four aspects — attention, residual, embedding and optimization"; bullets "**Residual** **Gated Residual (GR)**…" and "**Optimization** The **Muon optimizer** is used". |

### Gemma (gemma.ai docs, Google developer blog, HF, google-deepmind/gemma, transformers, Gemma 4 report)

| id | verdict | evidence found |
|---|---|---|
| G1 | C | gemma.ai/models/gemma-3n: "The PLE data can be generated separately, outside the operating memory of the model, cached to fast storage, and then added to the model inference process as each layer runs." |
| G2 | C | same page: "over 5 billion parameters are loaded when executing the model. However, using parameter skipping and PLE caching techniques, this model can be operated with an effective memory load of just under 2 billion (1.91B) parameters". |
| G3 | C | developers.googleblog.com Gemma 3n guide: "total parameter count of 5B and 8B respectively … only the core transformer weights (approximately 2B for E2B and 4B for E4B) need to sit in the typically more constrained accelerator memory". |
| G4 | C | HF API for google/gemma-3n-E4B (backs the page's "Tensor type" sidebar): "safetensors": {"parameters": {"BF16": 7849978192}, "total": 7849978192} — all tensors BF16, ≈7.85B ("8B"). |
| G5 | C | gemma3n/_modules.py: table "(self.vocab_size, self.num_layers, self.per_layer_input_dim)"; "Replace tokens outside of the text vocab with zeros … jnp.zeros_like(t)"; "y = self.per_layer_input_embedding_table[(t,)]"; "y *= jnp.sqrt(self.per_layer_input_dim)…"; "return (x + y) * jax.lax.rsqrt(2.0)". |
| G6 | C | transformers configuration_gemma3n.py: "vocab_size_per_layer_input: int = 262_144"; "hidden_size_per_layer_input: int = 256"; "hidden_size: int = 2048" (text config defaults). |
| G7 | C | gemma3n/_gemma3n.py: "_NUM_LAYERS_GEMMA3N_MODEL_E4B = 35"; "_NUM_LAYERS_GEMMA3N_MODEL_E2B = 30"; shared config factory sets "per_layer_input_dim=256". |
| G8 | C | gemma3n/_modules.py: "x = nn.gelu(x) * per_layer_input" after per_layer_input_gate; "outputs[i] += per_layer_inputs_mapped" (AltUp case, outputs[1:] carry PLI) else "outputs += per_layer_inputs_mapped". |
| G9 | C | Gemma 4 report (arXiv 2607.02770, HTML): "E2B and E4B use per-layer embeddings as in Gemma 3n (Gemma Team, 2025b), making them 2.3B and 4.5B effective out of 5B and 8B total parameters respectively." |
| G10 | C | Report Table 1: "E2B 305M 150M 400M + 2,340M …"; "E4B 305M 150M 670M + 2,820M …" (Embedder column); "The vocabulary we use has 262k entries." See caveat 4: 2,340M ≠ derived 2,348.8M. |
| G11 | C | gemma4/_gemma4.py: "_NUM_LAYERS_GEMMA4_E2B = 35"; "_NUM_LAYERS_GEMMA4_E4B = 42"; both configs "per_layer_input_dim=256"; _gemma4_config default "num_embed=262144" (also explicit in the 26B config). |
| G12 | C | gemma4/_modules.py: table "(self.vocab_size, self.num_layers, self.per_layer_input_dim)"; block: "per_layer_inputs_mapped = nn.gelu(per_layer_inputs_mapped) * per_layer_input"; projection; "post_per_layer_input_norm"; "outputs += per_layer_inputs_mapped". |
| G13 | C | gemma4/_gemma4.py: 31B config "per_layer_input_dim=0"; 26B-A4B MoE config "per_layer_input_dim=0, # MoE configuration". |

### Arithmetic rows (all recomputed by me; full work in Part 3)

| id | verdict | result |
|---|---|---|
| A1 | C | 262,144×30×256 = 2,013,265,920; ×2 B = 4,026,531,840; row 30×512 = 15,360 B/token. Exact. |
| A2 | C | 262,144×35×256 = 2,348,810,240; ×2 = 4,697,620,480; row 17,920 B. Exact. |
| A3 | C | Same product as A2 (Gemma 4 E2B also 35 layers): 2,348,810,240; row 17,920 B. Exact. |
| A4 | C | 262,144×42×256 = 2,818,572,288; ×2 = 5,637,144,576; row 21,504 B. Exact. |
| A5 | C | 32×2,262,400×80 = 5,791,744,000 (≈5.7B ✓); ×2 = 11,583,488,000 B; read 16×80×2 = 2,560 B/layer, 5,120 B over 2 layers. Exact. |
| A6 | C | 32×7,239,680×80 = 18,533,580,800 (≈18.5B ✓); ×2 = 37,067,161,600 B; same per-token read. Exact. |
| A7 | C | 384,006,168+384,016,682 = 768,022,850; ×256 = 196,613,849,600 (≈196B ✓); ×264 (256 FP8 + 8 scale B) = 202,758,032,400; per token 24×264 = 6,336 B/layer, 12,672 B over 2 layers; 24×256 = 6,144 values/layer. Exact. |
| A8 | C | Replicated the code's prime search: 16 primes > 9,999,999 sum to 160,003,086; ceil(/512)×512 = 160,003,584; ×128 = 20,480,458,752; ×2 = 40,960,917,504 B; read 16×128×2 = 4,096 B/token. Exact, including the prime sum. |
| A9 | C | 16 primes > 19,999,999 sum to 320,001,446; padded /128 → 320,001,536; ×160 = 51,200,245,760; ×2 = 102,400,491,520 B; read 5,120 B/token. Exact, including the prime sum. |
| A10 | C | 2048×4 = 8,192 = key_proj output; value_proj 2,048; gated flatten 8,192; depthwise conv over 8,192 channels. Exact. |
| A11 | C | 24×256 = 6,144 gathered; wkv out = (4+1)×5,120 = 25,600; 4 stream gates + shared value add. Exact. |

### Earlier work (E1–E6)

| id | verdict | evidence found |
|---|---|---|
| E1 | C | arXiv 1709.03933 "Hash Embeddings for Efficient Word Representations" (2017): "Use k different functions H_1,…,H_k to choose k component vectors for the token w from a predefined pool of B shared component vectors"; "Combine the chosen component vectors … as a weighted sum" with importance parameters. Token/word-level, not n-gram tables. |
| E2 | C | arXiv 2207.06366 "N-Grammer: Augmenting Transformers with latent n-grams": "we map the latent bi-gram IDs to a smaller bi-gram vocabulary … by using separate hash functions for each head"; §3.4 "both independently layer normalized (LN), followed by simply concatenating the two along the embedding dimension". |
| E3 | C | arXiv 2501.16975 "Over-Tokenized Transformer": "a simple tiled matrix parameterization approach … an input token x^(n) is mapped by taking its modulus with respect to m"; "Over-Encoding (OE) … we compute the input embedding to the GPT model as the sum of 1-, 2-, …, n-gram embeddings". Input-level only; no gate/multi-layer injection described. |
| E4 | C | arXiv 2412.09871 Byte Latent Transformer §3.2: "hash n-gram embeddings … for each size n ∈ {3,4,5,6,7,8}"; "The resulting embedding is then added to the embedding of the byte before being normalized"; e_i = x_i + Σ E_n^hash(Hash(g_{i,n})). No separate gate. |
| E5 | C | arXiv 1907.05242 "Large Memory Layers with Product Keys": "The memory is composed of three components: a query network, a key selection module containing two sets of sub-keys, and a value lookup table"; "the keys and values do not correspond to input tokens but are free embedding vectors". Dynamic query-selected memory, not ID-hashed lookup. |
| E6 | C | arXiv 2502.01637 "Scaling Embedding Layers in Language Models" (Scone): contextualized n-gram ("f-gram") embeddings "learned with a separate model during training. After training, embeddings are precomputed and stored in off-accelerator memory". Not a jointly trained static table read at input IDs. |

## Part 3 — Arithmetic recomputation (shown work)

All values reproduced with an independent script on 2026-12-17; every figure matches
the note exactly.

- Gemma tables (values = vocab × layers × dim; bytes at 2 B/value; row read = layers
  × dim × 2):
  - 3n E2B: 262,144·30·256 = 2,013,265,920 → 4,026,531,840 B; row 30·512 = 15,360 B.
  - 3n E4B: 262,144·35·256 = 2,348,810,240 → 4,697,620,480 B; row 17,920 B.
  - G4 E2B: same as 3n E4B product (35 layers) = 2,348,810,240; row 17,920 B.
    Note: report Table 1 prints "2,340M" — 8.8M below the derived count (caveat 4).
  - G4 E4B: 262,144·42·256 = 2,818,572,288 → 5,637,144,576 B; row 21,504 B;
    report prints 2,820M ≈ derived (rounding to nearest 10M).
- Engram-27B: 2 layers × 2 orders × 8 heads = 32 head-tables; 32·2,262,400·80 =
  5,791,744,000 ≈ 5.7B ✓; 16-bit table = 11,583,488,000 B; per token per layer
  16 rows × 80 dims × 2 B = 2,560 B → 5,120 B across both layers. (Eq. (1) gives one
  table per (order, head), so 2,262,400 is per head and 1280/16 = 80 dims/head; the
  alternative per-order reading yields the same total and the same per-token bytes.)
- Engram-40B: 32·7,239,680·80 = 18,533,580,800 ≈ 18.5B ✓; 37,067,161,600 B; same
  5,120 B/token (more rows, same rows per token).
- V4.1: rows 384,006,168 + 384,016,682 = 768,022,850; ×256 = 196,613,849,600 ≈
  196B ✓ (matches README). Storage: 768,022,850 × (256 + 8) = 202,758,032,400 B
  (8 scale bytes = 256/32 E8M0 scales, 1 B each ✓). Per token: 24 rows × 264 B =
  6,336 B/layer → 12,672 B over layers [1,14]; values 24×256 = 6,144/layer.
- Qwen4-35B: replicated `_find_nth_prime_after(9,999,999, i+1)` for 16 heads:
  primes 10,000,019 … 10,000,339, sum = 160,003,086; padded to multiple of 512:
  ⌈160,003,086/512⌉·512 = 312,507·512 = 160,003,584; ×128 dims = 20,480,458,752
  values ≈ "20B n-gram embedding" on the model card ✓; BF16 = 40,960,917,504 B;
  per token 16×128×2 = 4,096 B.
- Qwen3.8-Flash-Next: same replication with base 20,000,000: sum = 320,001,446;
  padded /128 → 320,001,536; ×160 = 51,200,245,760 ≈ "51B" ✓; BF16 =
  102,400,491,520 B; per token 16×160×2 = 5,120 B.
- Shapes: Qwen key_proj 2048→4·2048 = 8,192 ✓; V4.1 wkv 6,144→5·5,120 = 25,600 ✓.
- Paper deltas: MMLU 60.4−57.4 = +3.0 (abstract says +3.4 ✗); MMLU-Redux 64.0−60.6
  = +3.4 ✓; CMMLU 61.9−57.9 = +4.0 ✓; BBH 55.9−50.9 = +5.0 ✓; ARC-C 73.8−70.1 =
  +3.7 ✓; HumanEval 40.8−37.8 = +3.0 ✓; MATH 30.7−28.3 = +2.4 ✓.
- D21 throughput: 8B: (6,315.52−6,140.02)/6,315.52 = 2.78% ≈ "2.8%" ✓; 4B:
  (9,031.62−8,858.28)/9,031.62 = 1.92%.
- Note's own simulation (labelled "ours, not from a paper"): under the described
  model — 5M random phrases, 8 independent ~10M-row heads — p(phrase shares ≥1 row
  with another in one head) ≈ 1−(1−1/10⁷)^(5×10⁶−1) ≈ 1−e^−0.5 = 39.3% ("about
  39%" ✓); at least one of 8 heads: 1−0.607⁸ ≈ 98.2% ("98%" ✓); all eight:
  0.393⁸ ≈ 0.058% ("0.06%" ✓). Internally consistent.

## Part 4 — Disagreements between my answer and the note

Substantively: none. My independent Part 1 answer and the note agree on every
architectural fact, number and comparison. Differences are refinements:

1. V9 locator (p.18 → printed p.22). Weaker: the note's locator. Stronger: the PDF
   itself (page marker verified).
2. D16: the note flags the +3.4/+3.0 inconsistency (correct); I add that +3.4 equals
   the MMLU-Redux delta, which is the likely origin. Both readings agree the abstract
   is wrong as written.
3. A5: the note hedges that Table 5 "does not define whether Engram Vocab Size is per
   head". Eq. (1) (one table per (order, head)) plus d_mem = 1280 over 16 slots does
   define it; the hedge is harmless and the per-token bytes are reading-invariant.
4. New: Gemma 4 report's own 2,340M vs derived 2,348.8M for E2B (source-side, see
   caveat 4). The note neither asserts nor denies equality; it should.
5. Framing nuance the note states correctly and I confirm: "Qwen4" today means
   Qwen4-35B-A3B (qwen4_moe) plus the Qwen3.8-Flash-Next preview (qwen4_exp); the
   QwenLM/Qwen4 README says the full Qwen4 family is yet to be built on these
   changes. A video should not imply a shipped "Qwen4" model family beyond these.

## Part 5 — Statements that must not appear in the video without a caveat

1. "The n-gram table gives the model better factual knowledge" — present as
   lab-dependent. DeepSeek shows gains at matched params (MMLU 57.4→60.4 etc.);
   Qwen's own fixed-budget test shows loss improvement but "no clear improvement
   over the MoE-only baseline" (MMLU 68.25→67.71, GSM8K 74.79→73.65). The two labs
   disagree; say so.
2. "Qwen3.8's whole-model gains come from the n-gram table" — the same release also
   changes attention (GDN+QSA), Gated Residual and the optimizer (Muon); the report
   itself frames four simultaneous aspects. No isolated whole-model attribution exists.
3. "MMLU +3.4" (Engram abstract) — internally inconsistent with Table 1 (+3.0); if
   quoted, note it matches MMLU-Redux.
4. "Qwen PLE is the same as Gemma PLE" — false friend; different keys (hashed
   multi-token suffix vs single token ID), different injection (one layer vs every
   block), different purpose (capacity vs parameter efficiency).
5. "The table is a dictionary of facts / lookup is exact" — rows are static
   context-independent priors; hash collisions make unrelated n-grams share rows;
   the gate can suppress but not edit a row.
6. "Host offloading is free / zero-cost" — the only measured number is DeepSeek's
   100B host-DRAM table on H800 with an 8B backbone at 2.8% peak penalty (4B: 1.9%);
   no measured Qwen or Gemma offload penalty exists in primary sources.
7. "Engram-40B dominates" — it trails on HumanEval (40.8→38.4); authors attribute
   this to under-training.
8. The 84.2→97.0 NIAH jump — it is an iso-loss comparison (46k vs 50k steps), not
   iso-steps; state the control.
9. Gemma 4 E2B PLE size — report says 2,340M, config-derived count is 2,348.8M;
   don't present either as exact without noting the gap. Gemma 3n E2B byte figures
   assume the BF16 layout verified only for E4B (the note already flags this).
10. Paper-model table precisions — the 27B/40B Engram experiments have no published
    storage precision; the note's byte figures assume 16-bit. V4.1 is explicitly
    FP8; Qwen configs are BF16.
11. "20B/51B n-gram embedding" model-card figures count the whole table; effective
    per-token traffic is kilobytes (4,096 / 5,120 B), not table-sized.
12. The 39%/98%/0.06% collision simulation is ours (uniform-random assumption), not
    from any paper; keep the label.
13. Qwen's PLE injection is at layer 2 of 40/48 (one-indexed); V4.1's modules are at
    zero-indexed 1 and 14; the Engram paper's at 2 and 15. Don't blur the indexing
    conventions when comparing placement.
