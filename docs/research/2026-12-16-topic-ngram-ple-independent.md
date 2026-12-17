# Independent Research: N-gram / Per-Layer Embedding Weights (Engram, Gemma PLE, Qwen4)

Date: 2026-12-16  
Status legend: `sourced` (directly observed in primary paper, official model card, config, or modeling code), `inferred` (arithmetic or synthesis derived from sourced inputs), `disputed` (primary evidence contradicts a published/popular claim), `unknown` (no primary source found).

## Mental Object Summary

Standard Transformers look up each token **once** at layer 0 and force early attention and FFN layers to reconstruct multi-token entities, idioms, and token-specific nuances through sequential compute `[C-01]`, `[C-08]`. Both families studied here attach large, low-FLOPs **learned lookup tables** whose indices depend only on input token IDs—allowing O(1) retrieval and deterministic prefetching from off-accelerator memory—and fuse the retrieved vectors into the residual stream via data-dependent gates `[C-01]`, `[C-09]`, `[C-15]`.

Beneath that shared goal, they split into **two distinct mechanisms** that happen to collide on the acronym **PLE** `[C-11]`, `[C-15]`:
1. **Unigram Per-Layer Embeddings (Google Gemma 3n / Gemma 4 E-models):** Looks up a **single token ID** (`input_ids`) in a packed `[V, L * d_ple]` table, blends it with a projection of the input embedding, and injects a layer-specific gated residual into **every** decoder layer `[C-09]`, `[C-10]`.
2. **Hashed N-gram Conditional Memory (DeepSeek Engram; Qwen3.8-Flash-Next / Qwen4 `PLELayer`):** Hashes **local token n-grams** (`n in {2..N}`) across multiple prime-sized hash heads, looks up vectors in a small number of **targeted layers** (e.g., layer 2 only, or layers 1 & 14), gates them with an attention-like normalized dot product against the residual stream(s), and adds them residually `[C-02]`, `[C-06]`, `[C-12]`, `[C-14]`.

---

## 1. DeepSeek Engram (`arXiv:2601.07372` and `DeepSeek-V4.1-Flash`)

### 1.1 Where Engram Ships in DeepSeek Models
- **Paper & Demo (`arXiv:2601.07372`, Jan 2026):** Trains research models `Engram-27B` (5.7B Engram params, `d=2560`, 30 layers, Engram at layers `[2, 15]`, `{2,3}`-grams) and `Engram-40B` (18.5B Engram params) `[C-01]`, `[C-17]`.
- **DeepSeek-V4 vs. DeepSeek-V4.1-Flash:** `DeepSeek-V4-Pro-0813`, `DeepSeek-V4-Flash-0731`, `DeepSeek-V4-Flash-DSpark`, and `DeepSeek-V4-Flash-Vision-Exp` configs contain **no** `engram_*` parameters `[C-04]`. Engram ships in **`DeepSeek-V4.1-Flash`** (`2026-10-16`), `DeepSeek-V4.1-Flash-1017`, and **`DeepSeek-V4.1-Flash-1214`** (`arXiv:2609.19969`) with ~196.61B Engram parameters across layers `[1, 14]` (0-indexed) `[C-05]`, `[C-06]`.

### 1.2 Step-by-Step Mechanism and Tensor Shapes

Below, `B` = batch size, `L` = sequence length, `M` = hyper-connection stream count (`hc_mult = 4`), `d` = model hidden size (`2560` in Engram-27B; `5120` in DS-V4.1-Flash).

1. **Key (Suffix N-grams over Compressed Token IDs):**
   - Raw `input_ids` `[B, L]` are mapped via a precomputed surjective table `P: V -> V'` that collapses Unicode/NFKC/accent/case/whitespace variants (e.g., `" Apple"`, `"apple"`, `"APPLE"` -> canonical ID). On DeepSeek-V3's 129,280-token vocabulary (`128k`), compression reduces `V` by **23.43%** in the paper (`engram_compressed_vocab_size = 99092` in DS-V4.1-Flash-1214 config) `[C-02]`, `[C-05]`.
   - From compressed IDs `x'_t` (`[B, L]`), causal right-shifts form suffix n-grams `g_{t,n} = (x'_{t-n+1}, ..., x'_t)` for `n = 2 .. N` (`N=3` in paper/demo; `N=4` in DS-V4.1-Flash) `[C-02]`, `[C-06]`. In DS-V4.1-Flash, image token spans are marked `DEAD` (`-1`) via `token_mask`, blocking n-grams from crossing image boundaries or sequence starts (padded with compressed `pad_id=2`) `[C-06]`.

2. **Hash (Deterministic Multiplicative-XOR + Prime Modulo):**
   - Each Engram layer `l` draws `N` deterministic odd `int64` multipliers `m_{l,0..N-1}` seeded by layer ID (`10007 * layer_id`) `[C-03]`, `[C-06]`.
   - Rolling XOR mix at order `n`: `mix_{t,n} = XOR_{k=0}^{n-1} (x'_{t-k} * m_{l,k})` -> `[B, L]` `[C-03]`, `[C-06]`.
   - Each order `n in {2..N}` uses `K` hash heads (`K=8`). Head `(n, k)` reduces `mix_{t,n} % M_{l,n,k}`, where `M_{l,n,k}` are distinct primes chosen sequentially above a base size (`engram_vocab_size`), and adds a cumulative head offset `[C-02]`, `[C-03]`, `[C-06]`.
   - Output `hash_ids` shape: `[B, L, (N-1)*K]` (`[B, L, 16]` for `N=3, K=8`; `[B, L, 24]` for `N=4, K=8` in DS-V4.1-Flash) `[C-03]`, `[C-06]`.

3. **Table (Packed Multi-Head Embedding):**
   - One packed `nn.Embedding(sum_{n,k} M_{l,n,k}, d_head)` per Engram layer `[C-03]`, `[C-06]`.
   - Lookup `table(hash_ids)` returns `[B, L, (N-1)*K, d_head]`, flattened over the last two dims to `e_t` of shape `[B, L, d_mem]` (`d_mem = (N-1)*K*d_head`, e.g., `1280` in Engram-27B, `24 * 256 = 6144` in DS-V4.1-Flash) `[C-02]`, `[C-03]`, `[C-06]`.
   - In DS-V4.1-Flash (`ParallelEngramEmbedding`), the table is sharded by row across ranks and stored in **FP8 (`float8_e4m3fn`)** with blockwise `ue8m0` scales (`block_size = 32`), dequantized on lookup to BF16 and all-reduced across ranks `[C-06]`.

4. **Projection & Context-Aware Gate:**
   - **Paper / `engram_demo_v1.py`:** Shared value projection `v_t = W_V e_t` (`[B, L, d]`) and `M` branch-specific key projections `k_t^{(m)} = W_K^{(m)} e_t` (`[B, L, d]` per branch `m in 0..M-1`). Each branch `m` RMS-normalizes query `h_t^{(m)}` (`[B, L, d]`) and key `k_t^{(m)}`, computes `dot = (RMSNorm(h_t^{(m)}) . RMSNorm(k_t^{(m)})) / sqrt(d)` (`[B, L]`), applies **signed square root** `copysign(sqrt(clamp(|dot|, 1e-6)), dot)` in code (`engram_demo_v1.py` L372; omitted in paper Eq. 4), then `alpha_t^{(m)} = sigmoid(...)` (`[B, L, 1]`) `[C-02]`, `[C-03]`. Gated values across branches form `V_tilde` of shape `[B, L, M, d]` `[C-03]`.
   - **Paper / Demo `ShortConv`:** Applies per-branch `RMSNorm`, a causal depthwise `Conv1d` (`groups = M*d`, `kernel_size = 4`, `dilation = N`), `SiLU`, and residual `+ V_tilde` -> `Y` (`[B, L, M, d]`) `[C-02]`, `[C-03]`.
   - **Important delta in `DeepSeek-V4.1-Flash`:** DS-V4.1-Flash **omits `ShortConv`** ("its performance gains do not justify the added complexity in our inference stack") `[C-07]`. Instead, a single fused FP8 linear `wkv` maps `e_t` (`[B, L, 6144]`) to `[B, L, (hc_mult + 1) * d]` (`[B, L, 25600]`), splits into `key` (`[B, L, 4, 5120]`) and shared `value` (`[B, L, 5120]`), applies per-branch learned `q_weight * k_weight` inside the RMS-normalized dot product + signed-sqrt + `sigmoid` (zeroing gate where `~token_mask`), and returns `h + gate * value` directly `[C-06]`.

5. **Network Entry Point:**
   - Added residually to the multi-branch hidden state `H^{(l)} <- H^{(l)} + Y` **at the start of** the selected Transformer blocks, **before** Attention and MoE `[C-02]`, `[C-03]`, `[C-06]`. (Paper/demo: layers `[2, 15]` or `[1, 15]`; DS-V4.1-Flash: 0-indexed layers `[1, 14]`, so layer 1's lookup overlaps with layer 0's compute) `[C-05]`, `[C-06]`, `[C-07]`.

---

## 2. Google Gemma Per-Layer Embeddings (PLE)

PLE shipped in **Gemma 3n** (`E2B`, `E4B`) and **Gemma 4** (`E2B`, `E4B`; disabled via `hidden_size_per_layer_input = 0` in Gemma 4 `12B`, `26B-A4B`, and `31B`) `[C-09]`, `[C-11]`.

### Step-by-Step Mechanism and Shapes (`modeling_gemma4.py`)
Let `V = vocab_size_per_layer_input = 262144`, `L = num_hidden_layers` (`35` in E2B; `42` in E4B), `d = hidden_size` (`1536` in E2B; `2560` in E4B), and `d_ple = hidden_size_per_layer_input = 256` `[C-10]`.

1. **Key & Table Lookup (`get_per_layer_inputs`):**
   - Key is **one token ID** (`input_ids`, `[B, S]`) `[C-09]`. (If only `inputs_embeds` are passed, `modeling_gemma4.py` reverses `embed_tokens` by exact equality search; for multimodal placeholder slots in `Gemma4Model`, `pad_token_id` is substituted before lookup) `[C-09]`.
   - `embed_tokens_per_layer` (`Gemma4TextScaledWordEmbedding`) is a single packed table of shape **`[V, L * d_ple]`** (`[262144, 8960]` for E2B; `[262144, 10752]` for E4B) `[C-09]`, `[C-10]`.
   - Lookup multiplies output by `sqrt(d_ple) = 16.0` and reshapes to **`[B, S, L, d_ple]`** (`[B, S, 35, 256]` or `[B, S, 42, 256]`) `[C-09]`.

2. **Model-Projection Blend (`project_per_layer_inputs`):**
   - Base input embeddings `inputs_embeds` (`[B, S, d]`) pass through `per_layer_model_projection` (`Linear(d -> L * d_ple, bias=False)`), scaled by `d**-0.5`, reshaped to `[B, S, L, d_ple]`, and normalized by `Gemma4RMSNorm(d_ple)` `[C-09]`.
   - Combined with the token-identity lookup: `per_layer_inputs = (per_layer_projection + per_layer_inputs) * 2**-0.5` -> `[B, S, L, d_ple]` `[C-09]`.

3. **Per-Layer Gate and Residual Entry (`Gemma4TextDecoderLayer`):**
   - **Every** decoder layer `i in 0..L-1` receives slice `per_layer_input = per_layer_inputs[:, :, i, :]` (`[B, S, d_ple]`) `[C-09]`.
   - **After** self-attention (+ residual) and **after** the MLP/MoE block (+ residual), and before `layer_scalar`:
     - `gate = gelu_pytorch_tanh(per_layer_input_gate(hidden_states))` where `per_layer_input_gate: Linear(d -> d_ple, bias=False)` -> `[B, S, d_ple]` `[C-09]`.
     - `gated = gate * per_layer_input` (elementwise product, `[B, S, d_ple]`) `[C-09]`.
     - `proj = post_per_layer_input_norm(per_layer_projection(gated))` where `per_layer_projection: Linear(d_ple -> d, bias=False)` + `RMSNorm(d)` -> `[B, S, d]` `[C-09]`.
     - `hidden_states = residual + proj` (`[B, S, d]`) `[C-09]`.
   - *(Note: Gemma 3n used the same PLE formulas inside an `AltUp` 4-stream wrapper, adding `proj` to `corrected_predictions[1:]`; Gemma 4 removed `AltUp` and `LAuReL` and uses single-stream `hidden_states`)* `[C-11]`.

---

## 3. Qwen Models (`Qwen3.8-Flash-Next`, `Qwen4-35B-A3B`, `Qwen4-Max`)

- **Which Qwen models use it:**
  - **`Qwen/Qwen3.8-Flash-Next`** (`arXiv:2608.30320`, `qwen4_exp` in `transformers`) and **`Qwen/Qwen4-35B-A3B`** (`qwen4_moe` in `transformers`) ship a `PLELayer` (`Qwen4ExpTextPLELayer` / `Qwen4MoeTextPLELayer`) at 1-indexed Layer 2 (`"ple_layer_ids": [2]`) `[C-12]`, `[C-13]`, `[C-14]`.
  - `Qwen4-Max` shares the Qwen4 architecture ("Building on the same architecture and training techniques..."), though its internal config is proprietary (`unknown` exact table size) `[C-13]`.
  - Dense `Qwen4` (`transformers/models/qwen4/`), `Qwen/Qwen3.8-27B`, and `Qwen/Qwen3.8-2.4T-A95B` configs/code have **no** `PLELayer` or n-gram embeddings `[C-13]`.
- **What is the key — one token ID or an n-gram?**
  - **An n-gram, NOT a single token ID**, despite `configuration_qwen4_moe.py` expanding `PLE` as `"Per-Layer Embedding (PLE)"` `[C-12]`, `[C-14]`.
  - Specifically, `Qwen4MoeTextNGramEmbedding` / `Qwen4ExpTextNGramEmbedding` hashes **{2, 3}-grams** (`ngram_size = 3`, `heads_per_ngram = 8`, 16 hash heads total) over **raw token IDs** (`input_ids`, no NFKC/lowercase tokenizer compression—Qwen's ablations in `arXiv:2608.30320` §2.3.2 found token normalization gave no consistent gains) `[C-12]`, `[C-14]`, `[C-15]`.
  - Look-back stops at `eos_token_id` and packed-sequence boundaries (`_shift_right_ignore_eos`), and cross-step decoding caches the last `ngram_size - 1 = 2` token IDs in `cache` `state_idx=2` `[C-14]`.
  - Hashing uses SplitMix64-derived odd `int64` multipliers, XOR mixing, and 16 distinct prime moduli above `ngram_vocab_size_base` (`10,000,000` in Qwen4-35B-A3B; `20,000,000` in Qwen3.8-Flash-Next) `[C-12]`, `[C-14]`.
  - `Qwen4MoeTextPLELayer` matches DeepSeek's original Engram design closely: `key_proj` (`ple_embed_dim -> hc_count * d`), shared `value_proj` (`ple_embed_dim -> d`), grouped RMSNorm on keys & queries (`hc_count = 4`), dot product `/ sqrt(d)` + signed-sqrt + `sigmoid` gating, `norm_conv`, and dilated depthwise `Conv1d` (`kernel_size=4`, `dilation=3`, `SiLU`) added **before** `attn_hyper_connection` in Layer 2 (`layer_idx == 1`) `[C-14]`.

---

## 4. One Idea or Several? (Plain Comparison)

They are **two distinct mechanisms** sharing one overarching principle (decoupling static lookup capacity from per-token FLOPs):

| Axis | Google Gemma PLE (3n, 4 E2B/E4B) | DeepSeek Engram & Qwen4 `PLELayer` |
| :--- | :--- | :--- |
| **Lookup key** | **Single token ID** (unigram) `[C-09]` | **Hashed token n-grams** (2/3-grams or 2/3/4-grams) `[C-02]`, `[C-14]` |
| **Addressing** | Direct index `0 .. V-1` (exact, collision-free) `[C-09]` | Multi-head multiplicative-XOR hash mod primes (lossy) `[C-02]`, `[C-14]` |
| **Tokenizer norm** | Raw token ID `[C-09]` | DS: NFKC/lowercase compression (`-23.4%`); Qwen4: raw ID `[C-02]`, `[C-15]` |
| **Where injected** | **Every** decoder layer (`0 .. L-1`), **after** Attn + MLP `[C-09]` | **1–2 layers** (e.g. `[2]` or `[1, 14]`), **before** Attn + MoE `[C-02]`, `[C-06]`, `[C-14]` |
| **Gate & fusion** | Hidden state linearly projected to `d_ple`, GELU-activated, **elementwise** product with PLE vector, projected back to `d` `[C-09]` | Retrieved vector projected to branch-specific keys & shared value; **scalar** RMSNorm dot-product (+ signed-sqrt + sigmoid) gates value; optional `ShortConv` `[C-02]`, `[C-06]`, `[C-14]` |
| **Input mixing** | Blends token lookup with linear projection of `inputs_embeds` `[C-09]` | Pure n-gram table lookup (no `inputs_embeds` blend) `[C-02]`, `[C-14]` |

**Why the confusion:** Qwen4 named its single-layer n-gram module `PLELayer` ("Per-Layer Embedding"), reusing Google's acronym for a DeepSeek Engram architecture `[C-12]`, `[C-14]`.

---

## 5. Published Sizes, Arithmetic, Per-Token Reads, and Inference Placement

| Model | Table Rows × Width | Params | Stored Table Bytes | Read per Token | Where Table Lives at Inference |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Gemma 4 E2B** `[C-09]`, `[C-10]`, `[C-11]` | `262,144 × (35 × 256)` = `262,144 × 8,960` | `2,348,810,240` (`~2.35B`) | `4.698 GB` (`4.375 GiB`) in BF16 | `1` row = `8,960` elems = **`17,920 B`** (BF16) | Server GPU/TPU: in VRAM (`11.4 GB` total BF16) `[C-11]`; Mobile (`LiteRT-LM`) / Gemma 3n: PLE caching to fast local storage (`0.84–1.1 GB` mobile footprint) `[C-11]` |
| **Gemma 4 E4B** `[C-09]`, `[C-10]`, `[C-11]` | `262,144 × (42 × 256)` = `262,144 × 10,752` | `2,818,572,288` (`~2.82B`) | `5.637 GB` (`5.250 GiB`) in BF16 | `1` row = `10,752` elems = **`21,504 B`** (BF16) | Server GPU/TPU: in VRAM (`17.9 GB` total BF16) `[C-11]`; Mobile (`LiteRT-LM`): `2.2–2.5 GB` `[C-11]` |
| **Engram-27B** (`arXiv:2601.07372`) `[C-17]` | 2 layers × 16 heads; `ev=2,262,400`, `d_mem=1,280` (`80`/head) | `~5.7B` (`5.79B` unpadded) | `~11.58 GB` (BF16, inferred) | `32` rows (`16`/layer) × `80` = `2,560` elems = **`5,120 B`** (BF16, inferred) | Research paper: HBM/DRAM/NVMe hierarchy; 100B-table benchmark lived in **Host DRAM** with async PCIe prefetch `[C-01]`, `[C-18]` |
| **Engram-40B** (`arXiv:2601.07372`) `[C-17]` | 2 layers × 16 heads; `ev=7,239,680`, `d_mem=1,280` (`80`/head) | `~18.5B` (`18.53B` unpadded) | `~37.07 GB` (BF16, inferred) | `32` rows (`16`/layer) × `80` = `2,560` elems = **`5,120 B`** (BF16, inferred) | Same Host DRAM / cache hierarchy `[C-01]` |
| **DeepSeek-V4.1-Flash-1214** `[C-05]`, `[C-06]`, `[C-07]` | Layer 1: `384,006,168 × 256`; Layer 14: `384,016,682 × 256` (sum `768,022,850` rows) | `196,613,849,600` (`196.61B`) | FP8 weights `196.61 GB` + `ue8m0` scales (`8 B`/row) `6.14 GB` = **`202.76 GB`** (`188.83 GiB`) | `48` rows (`24`/layer) × `256` = `12,288` elems = **`12,288 B`** FP8 (+`384 B` scales = `12,672 B`) | Inference: **Host memory**, prefetched via background RDMA overlapping layer 0 `[C-07]`; RL rollouts: **GPU HBM** `[C-08]`; ref `model.py`: TP-sharded GPU `[C-06]` |
| **Qwen4-35B-A3B** `[C-12]`, `[C-14]` | Layer 2 (`layer_idx=1`): `160,003,584` padded rows (prime sum `160,003,086`, div 512) × `128` | `20,480,458,752` (`20.48B`) | `40.961 GB` (`38.148 GiB`) in BF16 | `16` rows × `128` = `2,048` elems = **`4,096 B`** (BF16) | Offloaded to **Host RAM / SSD** and prefetched during Layer 1; `transformers` marks `_no_placement_params` to skip GPU placement `[C-13]`, `[C-14]` |
| **Qwen3.8-Flash-Next** `[C-12]`, `[C-14]`, `[C-15]` | Layer 2 (`layer_idx=1`): `320,001,536` padded rows (prime sum `320,001,446`, div 128) × `160` | `51,200,245,760` (`51.20B`) | `102.400 GB` (`95.368 GiB`) in BF16 | `16` rows × `160` = `2,560` elems = **`5,120 B`** (BF16) | Held off accelerator in **Host memory**, asynchronously prefetched during Layer 1 (`_no_placement_params` in `transformers`) `[C-14]`, `[C-15]` |

---

## 6. Measured Benefits, Conditions, and What Lookups Cannot Do

- **DeepSeek Engram (`arXiv:2601.07372`, strictly iso-parameter 26.7B & iso-FLOPs 3.8B active, 262B tokens):**
  - Reallocating 17 of 72 routed MoE experts to a 5.7B Engram table (`rho = 74.3%`) improves over `MoE-27B` on knowledge (`MMLU +3.0` [60.4 vs 57.4], `CMMLU +4.0`, `C-Eval +4.7`), reasoning (`BBH +5.0`, `ARC-Challenge +3.7`, `DROP +3.3`), code/math (`HumanEval +3.0`, `MATH +2.4`, `GSM8K +2.2`), and long-context RULER (`MQ-NIAH 97.0 vs 84.2`, `VT 89.0 vs 77.0` at iso-loss 46k steps) `[C-01]`, `[C-17]`.
  - Offloading a 100B Engram table to host DRAM incurs `<2.8%` throughput loss (`8,858.28` vs `9,031.62 tok/s` on 4B-Dense; `6,140.02` vs `6,315.52` on 8B-Dense) `[C-18]`.
  - **What it cannot do:** (1) Under fixed parameter budgets, over-allocating to Engram (`rho -> 0`) **degrades** dynamic reasoning—an MoE-only or balanced allocation is required (`U-shaped scaling law`, optimum `rho ≈ 75–80%`) `[C-01]`. (2) Post-hoc suppression of Engram collapses factual QA (retaining only `29–44%`, TriviaQA `29%`) while reading comprehension remains at `81–93%`, showing lookups hold static parametric facts rather than contextual reasoning `[C-19]`. (3) Scaling Engram to 18.5B (`Engram-40B`) within 262B tokens shows under-training saturation on some downstream tasks (e.g., HumanEval `38.4` vs `40.8`) `[C-17]`.
- **Qwen3.8-Flash-Next (`arXiv:2608.30320`, 300 TPP ablations & 276B-token production check):**
  - Adding the N-gram embedding + refined GR lowers 276B-token production loss by a further `0.032` beyond GR alone (`-0.058` total over Muon baseline) `[C-16]`. Holding MoE fixed and scaling N-gram tables (`20V -> 200V`) lowers loss monotonically (`1.553 -> 1.526`) and steadily improves Chinese benchmarks (`C-Eval 71.75 -> 74.94`, `CMMLU 72.29 -> 73.24`) `[C-15]`.
  - **What it cannot do:** (1) Under a **fixed** total parameter budget (Table 8, trading MoE experts for N-gram slots), loss dips at `10x (25%)` (`1.197` vs `1.202`), **but** out-of-domain uncheatable PPL barely moves (`5.55` vs `5.55`) and downstream benchmarks show **no clear improvement** over MoE-only `[C-15]`. (2) Even with added parameters (`20V -> 200V`, Table 9), English/STEM/reasoning benchmarks saturate or fluctuate past `50V` (`MMLU-Pro 35.80 -> 35.21`, `MATH 37.32 -> 35.34`, `BBH 57.56 -> 56.23`) `[C-15]`.
- **Gemma PLE (Gemma 3n / Gemma 4):**
  - **No primary source found** for a controlled PLE-on vs. PLE-off benchmark ablation in either the Gemma 4 Technical Report (`arXiv:2607.02770`) or Gemma 3n docs `[C-11]`. Google reports system-level parameter/memory wins: Gemma 3n E2B operates at `1.91B` effective memory load out of `>5B` parameters via PLE caching + parameter skipping, and Gemma 4 E2B/E4B keep active compute at `2.3B/4.5B` effective out of `5.1B/8.0B` total parameters `[C-11]`.

---

## 7. Wrong or Misleading Popular Explanations

1. **"Gemma PLE and Qwen4 PLE / DeepSeek Engram are the same mechanism (or both are n-gram tables)."** -> **Disputed / False.** Gemma PLE looks up a **single token ID** at **every layer** (`0..L-1`) after Attention+MLP and gates elementwise with GELU `[C-09]`. DeepSeek Engram and Qwen4 `PLELayer` hash **multi-token n-grams** at **1–2 layers** before Attention+MoE and gate with RMSNorm dot-product attention `[C-02]`, `[C-14]`.
2. **"DeepSeek's Engram paper did not cite or mention Google's Per-Layer Embeddings."** -> **Disputed / False.** Claimed in blog commentary (e.g., Joe Halliwell, Apr 2026) `[C-20]`, but `arXiv:2601.07372v1` (Jan 12, 2026) explicitly cites `Per-Layer Embeddings (Team, 2025)` / `Gemma 3n` in §7 Related Work `[C-21]`.
3. **"Engram / PLE is a form of MoE, KV cache, or RAG."** -> **Disputed / Misleading.** Unlike MoE (dynamic hidden-state routing over compute-heavy FFNs), lookup indices depend solely on input token IDs and execute O(1) static memory fetches `[C-01]`, `[C-09]`. Unlike a KV cache (ephemeral per-sequence attention states) or RAG (external documents), these are static weights learned during training `[C-01]`, `[C-09]`.
4. **"Gemma 4 PLE weights never take RAM/VRAM (or only count as '2B')."** -> **Misleading.** Gemma 4's `embed_tokens_per_layer` (`2.35B` params in E2B, `2.82B` in E4B) only saves FLOPs automatically; Google's own GPU/TPU table notes full static weights must load into VRAM (`11.4 GB` BF16 for E2B) unless an edge runtime (like LiteRT-LM / Gemma 3n PLE caching) explicitly streams/caches them from local storage `[C-11]`.
5. **"All DeepSeek-V4 models or all Qwen4 models ship Engram/PLE."** -> **Disputed / False.** `DeepSeek-V4-Pro`, `DeepSeek-V4-Flash-0731`, dense `Qwen4`, `Qwen3.8-27B`, and `Qwen3.8-2.4T-A95B` do **not** include Engram/PLE in their configs or modeling code `[C-04]`, `[C-13]`.

---

## Evidence & Claims Registry

| ID | Source URL | Locator | Short Exact Quote | Status |
| :--- | :--- | :--- | :--- | :--- |
| `C-01` | https://arxiv.org/html/2601.07372v1 | Abstract; §1; §3.1 | `"To address this, we introduce conditional memory as a complementary sparsity axis, instantiated via Engram, a module that modernizes classic N-gram embedding for O(1) lookup."` | `sourced` |
| `C-02` | https://arxiv.org/html/2601.07372v1 | §2.2–2.4, Eqs. (1)–(6) | `"we implement a vocabulary projection layer. Specifically, we pre-compute a surjective function P: V -> V' ... In practice, this process achieves a 23% reduction in the effective vocabulary size for a 128k tokenizer"` | `sourced` |
| `C-03` | https://github.com/deepseek-ai/Engram/blob/main/engram_demo_v1.py | L188–394 (`NgramHashMapping`, `Engram`, `TransformerBlock`) | `"gate = gate.abs().clamp_min(1e-6).sqrt() * gate.sign(); gate = gate.sigmoid().unsqueeze(-1)"` | `sourced` |
| `C-04` | https://huggingface.co/deepseek-ai/DeepSeek-V4-Pro-0813/blob/main/config.json | Full file (and `DeepSeek-V4-Flash-0731/config.json`, `DeepSeek-V4-Flash-DSpark/config.json`, `DeepSeek-V4-Flash-Vision-Exp/config.json`) | `"no matches"` (grep for `engram` across V4-Pro/V4-Flash configs and `inference/model.py`) | `sourced` |
| `C-05` | https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/blob/main/config.json | `text_config` L131–144 | `"\"engram_layer_ids\": [1, 14], \"engram_num_embeddings\": [384006168, 384016682], \"engram_max_ngram_size\": 4, \"engram_vocab_size\": 16000000, \"engram_n_heads\": 8, \"engram_head_dim\": 256, \"engram_compressed_vocab_size\": 99092"` | `sourced` |
| `C-06` | https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/blob/main/inference/model.py | L296–365, L1264–1266 (`ParallelEngramEmbedding`, `Engram`, `Transformer.forward`) | `"# the table stays fp8 as stored: rows are dequantized with scale on lookup"` / `"gate = torch.sigmoid(torch.copysign(dot.abs().clamp_min(self.clamp_value).sqrt(), dot))"` | `sourced` |
| `C-07` | https://arxiv.org/html/2609.19969v1 | §2.4.2 (`Engram`) | `"First, we omit the short causal convolution because its performance gains do not justify the added complexity in our inference stack."` / `"prefetched from host memory via background RDMA transfers"` | `sourced` |
| `C-08` | https://arxiv.org/html/2609.19969v1 | §3.1.3 (`Engram`) | `"During RL rollouts, Engram embedding tables remain resident in GPU memory."` | `sourced` |
| `C-09` | https://github.com/huggingface/transformers/blob/main/src/transformers/models/gemma4/modeling_gemma4.py | L1336–1423, L1553–1571, L1696–1776 | `"The embedding is packed: total dim = num_layers * per_layer_dim."` / `"return (per_layer_projection + per_layer_inputs) * self.per_layer_input_scale"` | `sourced` |
| `C-10` | https://huggingface.co/google/gemma-4-E2B/blob/main/config.json | `text_config` (also `gemma-4-E4B/config.json`, `gemma-4-12B/config.json`, `gemma-4-26B-A4B/config.json`, `gemma-4-31B/config.json`) | `"\"hidden_size_per_layer_input\": 256"` (E2B `num_hidden_layers: 35`, E4B `42`, 12B/26B/31B `"hidden_size_per_layer_input": 0`) | `sourced` |
| `C-11` | https://arxiv.org/html/2607.02770v1 ; https://ai.google.dev/gemma/docs/core ; https://ai.google.dev/gemma/docs/gemma-3n | `arXiv:2607.02770` §2 & Table 1; `gemma/docs/core` Table 1; `gemma/docs/gemma-3n` `PLE caching`; `modeling_gemma3n.py` L1262–1323 | `"E2B and E4B use per-layer embeddings as in Gemma 3n (Gemma Team, 2025b), making them 2.3B and 4.5B effective out of 5B and 8B total parameters respectively."` (No standalone PLE ablation found) | `sourced` / `unknown` (ablation) |
| `C-12` | https://github.com/huggingface/transformers/blob/main/src/transformers/models/qwen4_moe/configuration_qwen4_moe.py | L46–65, L98–100, L149–157 | `"ple_layer_ids (list[int], *optional*): One-indexed decoder layer ids that use Per-Layer Embedding (PLE)."` / `"\"layers.*.ple.ple_embedding.ngram_embedding\": \"embedding_colwise\""` | `sourced` |
| `C-13` | https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/main/config.json ; https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/main/README.md ; https://huggingface.co/Qwen/Qwen3.8-Flash-Next/blob/main/config.json | `config.json` `text_config`; `README.md` (`Model Overview`); `Qwen3.8-27B/config.json`; `transformers/models/qwen4/modeling_qwen4.py` | `"Number of Parameters: 35B with 3B activated, plus 20B n-gram embedding and 2B MTP"` / `"\"ple_layer_ids\": [2]"` (no PLE in dense `qwen4`, `Qwen3.8-27B`, `Qwen3.8-2.4T-A95B`) | `sourced` |
| `C-14` | https://github.com/huggingface/transformers/blob/main/src/transformers/models/qwen4_moe/modeling_qwen4_moe.py | L788–1002, L1550–1570 (`Qwen4MoeTextNGramEmbedding`, `Qwen4MoeTextPLELayer`) — identical structure in `modeling_qwen4_exp.py` L1307–1574 | `"PLE projects each token's concatenated n-gram embedding to a shared value and one key per residual stream."` / `"_no_placement_params = [\"ple.ple_embedding.ngram_embedding.weight\"]"` | `sourced` |
| `C-15` | https://arxiv.org/html/2608.30320v1 | Abstract; §2.3.1 (Table 7); §2.3.2 (Tables 8–9) | `"Loss decreases monotonically as the N-gram vocabulary grows, while downstream performance does not follow the same trend."` / `"token normalization for vocabulary compression ... observed no consistent performance gains"` | `sourced` |
| `C-16` | https://arxiv.org/html/2608.30320v1 | §3.3 (Fig. 13a) | `"adding GR lowers the loss at 276B tokens by 0.026, and the full Flash-Next recipe lowers it by a further 0.032, for a total gain of 0.058 over the Muon baseline."` | `sourced` |
| `C-17` | https://arxiv.org/html/2601.07372v1 | §4.1–4.2 (Table 1); §5.2 (Table 2); Appendix A (Table 5) | `"Engram-27B consistently improves over the iso-parameter and iso-FLOPs MoE-27B baseline."` / `"Multi-Query NIAH: 97.0 vs. 84.2"` | `sourced` |
| `C-18` | https://arxiv.org/html/2601.07372v1 | §6.4 (Table 4) | `"offloading a 100B-parameter embedding table incurs a negligible throughput penalty, peaking at only 2.8% on the 8B backbone."` | `sourced` |
| `C-19` | https://arxiv.org/html/2601.07372v1 | §6.3 (Fig. 6) | `"Factual knowledge benchmarks suffer a catastrophic collapse, retaining only 29–44% of the original performance (e.g., TriviaQA at 29%)"` / `"reading comprehension tasks are remarkably resilient, retaining 81–93%"` | `sourced` |
| `C-20` | https://joehalliwell.com/posts/engram-vs-ple.html | Body (`Published April 4, 2026`) | `"The Engram paper cites classical N-gram models, word2vec, Bojanowski, Borgeaud, and DeepSeek's own MoE work. It does not cite or mention PLE."` | `disputed` |
| `C-21` | https://arxiv.org/html/2601.07372v1 | §7 (`Related Work`), References | `"While architectures such as Per-Layer Embeddings (Team, 2025) and DeepEmbed (RWKV Team, 2025) expand capacity via massive tables..."` (`Team (2025) G. Team Gemma 3n.`) | `sourced` |
