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

import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { RemarkTarget, Revision } from '../../api/types';
import { formatTimecode } from '../home/format';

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
export interface RemarkPlacement {
  id: string;
  atMs: number;
  /** "about: <sentence start…>" or "whole video"; null when the remark pins
   * to a real time and nothing re-anchors it. */
  about: string | null;
  text: string;
  short: string;
  panel: string | null;
}

export interface RemarkCluster {
  atMs: number;
  items: RemarkPlacement[];
}

const DEFAULT_TRACK_WIDTH_PX = 680;
const PIN_CHROME_PX = 28; // 10px dot + 6px gap + 12px horizontal clearance

/* A script cue narrower than ~4 characters rendered 12 px used to show a
   stray fragment ("I", "!", "E") between truncated phrases; such a cue
   keeps its box and tooltip and hides the label instead, so the SCRIPT row
   stays legible and labels never collide (ui-review-fit2 item 2). */
export const MIN_SCRIPT_LABEL_PX = 28;

let measureCtx: CanvasRenderingContext2D | null | undefined;

function estimatePinWidthPx(label: string): number {
  if (measureCtx === undefined) {
    if (typeof document !== 'undefined') {
      try {
        measureCtx = document.createElement('canvas').getContext('2d');
      } catch {
        measureCtx = null;
      }
    } else {
      measureCtx = null;
    }
  }
  let textPx = label.length * 7.2;
  if (measureCtx !== null && measureCtx !== undefined) {
    measureCtx.font = '12px "IBM Plex Sans", system-ui, sans-serif';
    textPx = Math.max(measureCtx.measureText(label).width, label.length * 6.5);
  }
  return Math.ceil(textPx) + PIN_CHROME_PX;
}

/**
 * Group remarks closer than a rendered pin width into a single cluster pin so
 * adjacent labels on the YOU row never overlap.
 */
export function clusterRemarks(
  placements: RemarkPlacement[],
  durationMs: number,
  trackWidthPx: number,
): RemarkCluster[] {
  if (placements.length === 0) return [];
  const safeDuration = Math.max(1, durationMs);
  const safeWidth = Math.max(1, trackWidthPx);
  const sorted = [...placements].sort((a, b) => a.atMs - b.atMs);
  const clusters: { atMs: number; xPx: number; items: RemarkPlacement[] }[] = [];

  for (const remark of sorted) {
    const xPx = (Math.min(safeDuration, Math.max(0, remark.atMs)) / safeDuration) * safeWidth;
    const prev = clusters[clusters.length - 1];
    if (prev === undefined) {
      clusters.push({ atMs: remark.atMs, xPx, items: [remark] });
      continue;
    }
    const prevLabel =
      prev.items.length === 1 ? (prev.items[0]?.short ?? '') : `${prev.items.length} remarks`;
    const prevWidth = estimatePinWidthPx(prevLabel);
    if (xPx - prev.xPx < prevWidth) {
      prev.items.push(remark);
    } else {
      clusters.push({ atMs: remark.atMs, xPx, items: [remark] });
    }
  }

  return clusters.map(({ atMs, items }) => ({ atMs, items }));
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

  const youTrackRef = useRef<HTMLDivElement>(null);
  const [trackWidthPx, setTrackWidthPx] = useState(DEFAULT_TRACK_WIDTH_PX);

  useLayoutEffect(() => {
    const el = youTrackRef.current;
    if (el === null) return;
    if (el.clientWidth > 0) setTrackWidthPx(el.clientWidth);
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? el.clientWidth;
      if (width > 0) setTrackWidthPx(width);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const clusters = useMemo(
    () => clusterRemarks(placements, safeDuration, trackWidthPx),
    [placements, safeDuration, trackWidthPx],
  );

  const openCluster =
    openRemarkId === null
      ? null
      : (clusters.find((cluster) => cluster.items.some((item) => item.id === openRemarkId)) ??
        null);
  const openSingleRemark =
    openCluster !== null && openCluster.items.length === 1 ? (openCluster.items[0] ?? null) : null;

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
            const text = line.written || line.spoken;
            /* The track is the grid's 1fr column, the same width the YOU
               track measures; the -8 px is the box's own right gap. */
            const boxPx = (widthPct(line.start_ms, line.end_ms) / 100) * trackWidthPx - 8;
            const showLabel = boxPx >= MIN_SCRIPT_LABEL_PX;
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
                data-label-hidden={showLabel ? 'false' : 'true'}
                title={text}
              >
                {showLabel ? text : null}
              </span>
            );
          })}
        </div>

        <span className="timeline__label">YOU</span>
        <div className="timeline__track timeline__track--you" ref={youTrackRef}>
          {clusters.map((cluster) => {
            if (cluster.items.length === 1) {
              const remark = cluster.items[0];
              if (remark === undefined) return null;
              return (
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
              );
            }
            const first = cluster.items[0];
            if (first === undefined) return null;
            const isOpen = cluster.items.some((item) => item.id === openRemarkId);
            const label = `${cluster.items.length} remarks`;
            return (
              <button
                key={cluster.items.map((item) => item.id).join('-')}
                type="button"
                className={`tl-pin tl-pin--cluster${isOpen ? ' tl-pin--open' : ''}`}
                style={{ left: `${toPct(cluster.atMs)}%` }}
                data-testid="remark-pin"
                data-remark-cluster="true"
                data-count={cluster.items.length}
                data-at-ms={cluster.atMs}
                aria-expanded={isOpen}
                title={cluster.items.map((item) => item.short).join(' · ')}
                onClick={() => {
                  onSeek(cluster.atMs);
                  onOpenRemark(isOpen ? null : first.id);
                }}
              >
                <span className="tl-pin__dot" aria-hidden="true" />
                <span className="tl-pin__label">{label}</span>
              </button>
            );
          })}
        </div>

        <div className="timeline__playhead-cell" aria-hidden="true">
          <div
            className="timeline__playhead"
            style={{ left: `${toPct(timeMs)}%` }}
            data-testid="playhead"
          />
        </div>
      </div>

      {openSingleRemark !== null ? (
        <div className="timeline__remark" data-testid="open-remark">
          <span className="tl-pin__dot" aria-hidden="true" />
          <span className="timeline__remark-text">
            <strong>{openSingleRemark.short}</strong> — {openSingleRemark.text}
            {openSingleRemark.about !== null ? ` · ${openSingleRemark.about}` : ''}
            {openSingleRemark.panel !== null
              ? ` · pinned to the ${openSingleRemark.panel} panel`
              : ''}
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
      ) : openCluster !== null ? (
        <div className="timeline__remark timeline__remark--list" data-testid="open-remark">
          <ul className="timeline__remark-list" data-testid="remark-cluster-list">
            {openCluster.items.map((item) => (
              <li key={item.id} className="timeline__remark-item">
                <span className="tl-pin__dot" aria-hidden="true" />
                <span className="timeline__remark-time mono">{formatTimecode(item.atMs)}</span>
                <span className="timeline__remark-text">
                  <strong>{item.short}</strong> — {item.text}
                  {item.about !== null ? ` · ${item.about}` : ''}
                  {item.panel !== null ? ` · pinned to the ${item.panel} panel` : ''}
                </span>
              </li>
            ))}
          </ul>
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
