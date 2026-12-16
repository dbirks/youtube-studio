# Teaching philosophy — impart intuition

Living editorial direction. David's goal is to impart the mental object a person gains after working through a real explanation, with useful technical detail, in a short and original explainer. The viewer should leave able to reason about how things relate and predict how the system behaves.

## Before writing a script

Discover the mental object. What is actually happening? Which objects/state/actors/time scales matter? What is the transformation? Which relationships or constraints imply behavior? What details are essential and which can safely be omitted? What misconception might an attractive but inaccurate diagram create? What can the viewer now predict? Record this as a versioned project artifact with: target audience/prereqs, mechanism, proposed spatial/temporal representation, what it corresponds to in reality (and where it stops corresponding), key claims and evidence, alternative mental models, intended learning outcome, caveats. Let the owner inspect and critique it directly.

## Editorial guidance

- Assume an intelligent viewer with basic LLM familiarity initially, adapt for the concept rather than forcing a single grade level. Keep important technical names, terms and units; explain necessary terms rather than dumbing them down.
- Use real mechanism, state, topology, geometry, causality, direction, scale, timing and dependencies. Build diagrams around genuine relationships rather than stock illustrations. Examples only when useful; don't turn tensor operations into supermarket carts, soup, or other patronizing analogies. Avoid contrived hooks, hype, sales language and forced jokes. A good opening identifies the question.
- Show how a mechanism works and why it has its properties. Favor a concise useful insight over disconnected facts. Narration is plainspoken, calm, precise; short active sentences, one meaning where possible (inspired by Simplified Technical English noted in the source storyboard). Do not mistake brevity for depth.
- Compose pictures and narration together. Align labels with the actual object; reveal visually what narration is discussing; use motion to explain transformation, scale, timing or relationships. Keep meaningful accents, sparse legible typography and controlled motion. Captions are calm phrase chunks, helpful without overwhelming the evidence. Avoid forced slide counts, charts for decoration, filler badges or extraneous text.
- Direct measurements vs illustrative/simulated data must be clearly distinguished. If comparing performance, include units, relevant configuration/workload and source; avoid unsupported generalizations. Quote accurately with author, context, link and rights considerations; use primary evidence, not fabricated citations.
- If a fact cannot be verified, flag it and narrow the claim. A reviewer must be able to see the research and evidence. Do not confuse confidence with accuracy. Preserve genuine uncertainty and disagreements.
- Prefer multiple substantive creative treatments where useful; variants should explore different mental models, stories or spatial relationships, not cosmetic recoloring. Choose duration for the story (up to Shorts limits). Every video is original content.

## Review rubric (judgment, not a numerical pass score)

1. What intuitive prediction or explanation is now accessible to the viewer? Is it actually new and understandable for this audience?
2. Does every visual relationship or motion correspond to a real mechanism or clearly marked simplification? Where does the model break down?
3. Is the central claim supported by a primary source or measured experiment? Are caveats retained?
4. Does narration complement rather than duplicate or conflict with visuals? Is the pacing calm but not sluggish?
5. Are details/citations/charts necessary, readable on a phone, and accurately represented?
6. Is the specific candidate distinct and educationally useful, rather than merely aesthetically impressive?
7. What would you change, and why? Include actual evidence or timecodes. Give trade-offs; do not mechanically approve based on an aggregate score.

Use independent reviewers who inspect actual artifacts; the director resolves disagreements, makes targeted iterations, surfaces remaining limitations, and David decides what to publish. Ask a reviewer to express the mental model and plausible wrong interpretations from watching the video before comparing to the author brief. Objective file/timing/format/security checks remain code-enforced; editorial judgment stays with agents and owner.

## Evolving the guidance

This is not frozen. Keep project-specific voice feedback attached to revisions. Extract proposed editorial preference/skill changes as versioned drafts with supporting examples of accepted and rejected work. Owner can accept, reject or edit. Preserve the ability to revert and record guideline/skill/voice versions on each candidate. No silent universal preference inference from a one-off correction.

## References

- David's own [VictoriaMetrics storyboard](https://github.com/dbirks/techradar/blob/main/2026/victoriametrics/STORYBOARD.md) and [Talos visual handoff](https://github.com/dbirks/techradar/blob/main/2026/talos/VISUALS.md).
- Fiorella & Mayer, [Principles for reducing extraneous processing in multimedia learning](https://doi.org/10.1017/9781108894333.019): coherence, signaling, alignment of related information in space/time. Use as an influence, not a rigid recipe for short mobile video.
- [Judging the Judges](https://arxiv.org/abs/2406.07791) and [MT-Bench/LLM-as-Judge](https://arxiv.org/abs/2306.05685) document judge biases. Use multiple reviews and counterbalanced comparison order where useful, not an unquestioned scalar.
