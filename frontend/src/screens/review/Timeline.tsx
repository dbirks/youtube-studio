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
import type { Revision } from '../../api/types';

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

  const openRemark = useMemo(
    () => revision.remarks.find((remark) => remark.id === openRemarkId) ?? null,
    [revision.remarks, openRemarkId],
  );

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
                {line.spoken}
              </span>
            );
          })}
        </div>

        <span className="timeline__label">YOU</span>
        <div className="timeline__track timeline__track--you">
          {revision.remarks.map((remark) => (
            <button
              key={remark.id}
              type="button"
              className="tl-pin"
              style={{ left: `${toPct(remark.at_ms)}%` }}
              data-testid="remark-pin"
              data-remark-id={remark.id}
              data-at-ms={remark.at_ms}
              title={remark.text}
              onClick={() => {
                onSeek(remark.at_ms);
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
