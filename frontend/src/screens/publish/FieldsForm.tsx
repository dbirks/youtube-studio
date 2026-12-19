/**
 * Publish middle column: the editable fields (canvas R2-publish.dc.html).
 * Every edit is sent after a 600 ms pause (index.tsx); the approval card
 * stays disabled until the save lands. The description block shows
 * final_description verbatim — exactly what YouTube will receive.
 *
 * Visibility follows the design: Private, Unlisted, Public and Scheduled.
 * Scheduled is a fourth choice that reveals the date/time; it still sends
 * privacy=private plus publish_at (the contract allows publish_at only with
 * private). Picking any other choice clears the schedule.
 */

import { useState } from 'react';
import { Chip, SectionLabel } from '../../ui';
import './publish-fields.css';
import { CAPTION_CHECK_CODES, fromDateTimeLocal, languageLabel, toDateTimeLocal } from './format';
import {
  PRIVACY_LABELS,
  type PublishFields,
  type PublishPage,
  type PublishPrivacy,
  TITLE_MAX_CHARS,
} from './types';

export interface FieldProblems {
  [field: string]: string;
}

interface FieldsFormProps {
  page: PublishPage;
  fields: PublishFields;
  onChange: (patch: Partial<PublishFields>) => void;
  problems: FieldProblems;
}

function FieldError({ text }: { text: string }) {
  return (
    <span className="publish__field-error" role="alert">
      {text}
    </span>
  );
}

/**
 * "English · verified" for the Caption track row (handoff 06): the field's
 * language plus what the caption checks say. Older renders without caption
 * checks show the language alone.
 */
function captionTrackLabel(page: PublishPage, fields: PublishFields): string {
  const language = languageLabel(fields.language);
  const captionChecks = page.checks.filter((check) => CAPTION_CHECK_CODES.includes(check.code));
  if (captionChecks.length === 0) return language;
  const verified = captionChecks.every((check) => check.status === 'pass');
  return verified ? `${language} · verified` : `${language} · needs attention`;
}

export function FieldsForm({ page, fields, onChange, problems }: FieldsFormProps) {
  const titleLength = fields.title.trim().length;
  // "Scheduled" is a UI-only fourth choice: private + a publish time. It
  // stays armed until a date is picked or another visibility is chosen.
  const [scheduleArmed, setScheduleArmed] = useState(false);
  const scheduled = scheduleArmed || (fields.privacy === 'private' && fields.publish_at !== null);

  function pickPrivacy(privacy: PublishPrivacy): void {
    setScheduleArmed(false);
    // The contract allows publish_at only with private; leaving Scheduled
    // (or picking unlisted/public) drops any schedule.
    onChange({ privacy, publish_at: null });
  }

  function pickScheduled(): void {
    setScheduleArmed(true);
    // Scheduled is still privacy=private; the date rides along as
    // publish_at and is sent with it.
    onChange({ privacy: 'private' });
  }
  return (
    <div className="publish__fields-col" data-testid="publish-fields">
      <span className="publish__heading">Publish to YouTube</span>

      <label className="publish__field">
        <span className="publish__field-label">
          Title
          <span className="publish__counter" data-testid="publish-title-count">
            {titleLength}/{TITLE_MAX_CHARS}
          </span>
        </span>
        <input
          value={fields.title}
          onChange={(event) => onChange({ title: event.target.value })}
          maxLength={TITLE_MAX_CHARS + 40}
          data-testid="publish-title"
        />
        {problems.title !== undefined ? <FieldError text={problems.title} /> : null}
      </label>

      <label className="publish__field">
        <span className="publish__field-label">Description</span>
        <textarea
          value={fields.description}
          onChange={(event) => onChange({ description: event.target.value })}
          data-testid="publish-description"
        />
        <span className="publish__hint">
          The channel footer is added from Settings; edit it there to change every video.
        </span>
        {problems.description !== undefined ? <FieldError text={problems.description} /> : null}
      </label>

      {/* The full sent description is one collapsed disclosure: the tall
          box pushed Playlists, Visibility, Channel and the Caption track
          past the 900px fold (ui-screens-fit item 1). */}
      <details className="publish__final" data-testid="publish-final-description">
        <summary>
          <SectionLabel>Exactly what is sent</SectionLabel>
        </summary>
        <pre>{page.final_description}</pre>
      </details>

      <label className="publish__field">
        <span className="publish__field-label">Tags (comma separated)</span>
        <input
          value={fields.tags.join(', ')}
          onChange={(event) =>
            onChange({
              tags: event.target.value
                .split(',')
                .map((tag) => tag.trim())
                .filter((tag) => tag.length > 0),
            })
          }
          data-testid="publish-tags"
        />
      </label>

      <div className="publish__field">
        <span className="publish__field-label">Playlists</span>
        {page.playlists.length === 0 ? (
          /* The publish contract carries the channel's playlists read-only
             (docs/contracts/app.md PublishPage.playlists); creating one is
             not part of it, so there is no "+ New playlist" action here
             (ui-compare-publish2 item 3). */
          <span className="publish__hint" data-testid="publish-playlists-empty">
            No playlists on this channel yet.
          </span>
        ) : (
          <div className="publish__chips">
            {page.playlists.map((playlist) => {
              const selected = fields.playlist_ids.includes(playlist.id);
              return (
                <Chip
                  key={playlist.id}
                  className={`publish__playlist-chip${selected ? ' publish__playlist-chip--selected' : ''}`}
                  aria-pressed={selected}
                  onClick={() =>
                    onChange({
                      playlist_ids: selected
                        ? fields.playlist_ids.filter((id) => id !== playlist.id)
                        : [...fields.playlist_ids, playlist.id],
                    })
                  }
                  data-testid={`publish-playlist-${playlist.id}`}
                >
                  {playlist.title}
                </Chip>
              );
            })}
          </div>
        )}
      </div>

      <fieldset className="publish__field publish__visibility">
        <legend className="publish__field-label">Visibility</legend>
        <div className="publish__visibility-options">
          {(Object.keys(PRIVACY_LABELS) as PublishPrivacy[]).map((privacy) => (
            <label
              key={privacy}
              className={`publish__visibility-option${
                fields.privacy === privacy && !scheduled
                  ? ' publish__visibility-option--selected'
                  : ''
              }`}
            >
              <input
                type="radio"
                name="publish-privacy"
                value={privacy}
                checked={fields.privacy === privacy && !scheduled}
                onChange={() => pickPrivacy(privacy)}
                data-testid={`publish-privacy-${privacy}`}
              />
              {PRIVACY_LABELS[privacy]}
            </label>
          ))}
          <label
            className={`publish__visibility-option${scheduled ? ' publish__visibility-option--selected' : ''}`}
          >
            <input
              type="radio"
              name="publish-privacy"
              value="scheduled"
              checked={scheduled}
              onChange={pickScheduled}
              data-testid="publish-privacy-scheduled"
            />
            Scheduled
          </label>
        </div>
        {scheduled ? (
          <label className="publish__field publish__schedule">
            <span className="publish__field-label">Publish at (your time zone)</span>
            <input
              type="datetime-local"
              value={toDateTimeLocal(fields.publish_at)}
              onChange={(event) => onChange({ publish_at: fromDateTimeLocal(event.target.value) })}
              data-testid="publish-schedule"
            />
            {fields.publish_at === null ? (
              <span className="publish__hint">
                Pick the publish time. Until a time is picked this stays a plain private upload.
              </span>
            ) : null}
            {problems.publish_at !== undefined ? <FieldError text={problems.publish_at} /> : null}
          </label>
        ) : null}
      </fieldset>

      <label className="publish__field publish__synthetic">
        <input
          type="checkbox"
          checked={fields.contains_synthetic_media}
          onChange={(event) => onChange({ contains_synthetic_media: event.target.checked })}
          data-testid="publish-synthetic"
        />
        Contains synthetic media (narration or visuals made by a model)
      </label>

      <label className="publish__field">
        <span className="publish__field-label">Channel</span>
        <select disabled data-testid="publish-channel-select">
          <option>{page.channel?.title ?? 'No channel connected'}</option>
        </select>
      </label>

      <div className="publish__field">
        <span className="publish__field-label">Caption track</span>
        <span className="publish__caption" data-testid="publish-caption-track">
          {captionTrackLabel(page, fields)}
        </span>
      </div>
    </div>
  );
}
