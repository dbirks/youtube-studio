/**
 * Timeline strip under the stage (handoff 02, canvas R2-panel-timeline):
 * Scenes, Script and You rows on ONE time scale shared with the scrubber,
 * derived only from the revision's aligned timing data — never from an
 * estimated speech rate. A white playhead runs through all three rows.
 *
 * Geometry contract (tested in e2e): every element's left edge and width are
 * exactly time / duration * track width, so scene edges and remark pins sit
 * within a pixel of their time.
 */

import { useMemo } from 'react';
import type { RemarkTarget, Revision } from '../../api/types';

export interface TimelineProps {
  revision: Revision;
  durationMs: number;
  timeMs: number;
  activeSceneId: string | null;
  activeLineId: string | null;
  openRemarkId: string | null;
  onSeek: (ms: number) => void;
  onOpenRemark: (id: string | null) => void;
}

/** One remark as the timeline shows it: where it pins and what it is about. */
interface RemarkPlacement {
  id: string;
  atMs: number;
  /** "about: <sentence start…>" or "whole video"; null when the remark pins
   * to a real time and nothing re-anchors it. */
  about: string | null;
  text: string;
  short: string;
  panel: string | null;
}

/** The start of a sentence, truncated for the "about:" line. */
function sentenceStart(text: string): string {
  const trimmed = text.trim();
  const end = trimmed.search(/[.!?](\s|$)/);
  const sentence = end >= 0 ? trimmed.slice(0, end + 1) : trimmed;
  return sentence.length > 64 ? `${sentence.slice(0, 61).trimEnd()}…` : sentence;
}

/** Where a remark pins: the sentence its target names, its own time, or the
 * whole video (a remark recorded before pressing play is not about 0:00). */
function placementFor(
  atMs: number,
  target: RemarkTarget | undefined,
  scriptByLine: Map<string, { start_ms: number; written: string }>,
): { atMs: number; about: string | null } {
  if (target !== undefined && target.line_ids.length > 0) {
    const firstLineId = target.line_ids[0];
    if (firstLineId !== undefined) {
      const line = scriptByLine.get(firstLineId);
      if (line !== undefined) {
        return { atMs: line.start_ms, about: `about: ${sentenceStart(line.written)}` };
      }
    }
  }
  if (atMs > 0) return { atMs, about: null };
  return { atMs: 0, about: 'whole video' };
}

export function Timeline({
  revision,
  durationMs,
  timeMs,
  activeSceneId,
  activeLineId,
  openRemarkId,
  onSeek,
  onOpenRemark,
}: TimelineProps) {
  const safeDuration = Math.max(1, durationMs);
  const toPct = (ms: number): number => Math.min(100, Math.max(0, (ms / safeDuration) * 100));
  const widthPct = (startMs: number, endMs: number): number =>
    Math.max(0, toPct(endMs) - toPct(startMs));

  /* The remark pins, truthfully placed: a remark row pinned where it was
     recorded, re-anchored when the revision's remark_targets artifact names a
     sentence for it; plus the remarks of the revision this one was made from
     (the revise flow keeps a remark on the old revision, so a new revision
     shows it through its remark_targets artifact). */
  const placements = useMemo<RemarkPlacement[]>(() => {
    const scriptByLine = new Map(
      revision.script.map((line) => [line.id, { start_ms: line.start_ms, written: line.written }]),
    );
    const targetsById = new Map(
      (revision.remark_targets ?? []).map((target) => [target.id, target]),
    );
    const items: RemarkPlacement[] = revision.remarks.map((remark) => {
      const position = placementFor(remark.at_ms, targetsById.get(remark.id), scriptByLine);
      return {
        id: remark.id,
        atMs: position.atMs,
        about: position.about,
        text: remark.text,
        short: remark.short,
        panel: remark.panel,
      };
    });
    const rowIds = new Set(revision.remarks.map((remark) => remark.id));
    for (const target of revision.remark_targets ?? []) {
      if (rowIds.has(target.id)) continue;
      const position = placementFor(target.at_ms, target, scriptByLine);
      items.push({
        id: target.id,
        atMs: position.atMs,
        about: position.about,
        text: target.quote,
        short: target.short,
        panel: target.panel,
      });
    }
    return items;
  }, [revision]);

  const openRemark = placements.find((remark) => remark.id === openRemarkId) ?? null;

  return (
    <div className="timeline" data-testid="timeline">
      <div className="timeline__grid">
        <span className="timeline__label">SCENES</span>
        <div className="timeline__track timeline__track--scenes" data-testid="timeline-track">
          {revision.scenes.map((scene) => {
            const active = scene.id === activeSceneId;
            return (
              <button
                key={scene.id}
                type="button"
                className={`tl-scene${active ? ' tl-scene--active' : ''}`}
                style={{
                  left: `${toPct(scene.start_ms)}%`,
                  width: `${widthPct(scene.start_ms, scene.end_ms)}%`,
                }}
                data-testid="tl-scene"
                data-scene-id={scene.id}
                data-start-ms={scene.start_ms}
                data-end-ms={scene.end_ms}
                aria-label={`Seek to ${scene.title}`}
                onClick={() => onSeek(scene.start_ms)}
              >
                {scene.title}
              </button>
            );
          })}
        </div>

        <span className="timeline__label">SCRIPT</span>
        <div className="timeline__track timeline__track--script">
          {revision.script.map((line) => {
            const active = line.id === activeLineId;
            return (
              <span
                key={line.id}
                className={`tl-line${active ? ' tl-line--active' : ''}`}
                style={{
                  left: `${toPct(line.start_ms)}%`,
                  width: `calc(${widthPct(line.start_ms, line.end_ms)}% - 8px)`,
                }}
                data-testid="tl-line"
                data-line-id={line.id}
              >
                {line.written || line.spoken}
              </span>
            );
          })}
        </div>

        <span className="timeline__label">YOU</span>
        <div className="timeline__track timeline__track--you">
          {placements.map((remark) => (
            <button
              key={remark.id}
              type="button"
              className="tl-pin"
              style={{ left: `${toPct(remark.atMs)}%` }}
              data-testid="remark-pin"
              data-remark-id={remark.id}
              data-at-ms={remark.atMs}
              title={remark.about !== null ? `${remark.about} · ${remark.text}` : remark.text}
              onClick={() => {
                onSeek(remark.atMs);
                onOpenRemark(remark.id);
              }}
            >
              <span className="tl-pin__dot" aria-hidden="true" />
              <span className="tl-pin__label">{remark.short}</span>
            </button>
          ))}
        </div>

        <div className="timeline__playhead-cell" aria-hidden="true">
          <div
            className="timeline__playhead"
            style={{ left: `${toPct(timeMs)}%` }}
            data-testid="playhead"
          />
        </div>
      </div>

      {openRemark !== null ? (
        <div className="timeline__remark" data-testid="open-remark">
          <span className="tl-pin__dot" aria-hidden="true" />
          <span className="timeline__remark-text">
            <strong>{openRemark.short}</strong> — {openRemark.text}
            {openRemark.about !== null ? ` · ${openRemark.about}` : ''}
            {openRemark.panel !== null ? ` · pinned to the ${openRemark.panel} panel` : ''}
          </span>
          <button
            type="button"
            className="timeline__remark-close"
            aria-label="Close remark"
            onClick={() => onOpenRemark(null)}
          >
            ✕
          </button>
        </div>
      ) : null}
    </div>
  );
}
