/**
 * YouTube channel section: channel identity, default visibility, the
 * description footer (added to every video on the publish screen), default
 * playlists and the connection token status (never an input).
 */

import { useState } from 'react';
import { Button, Chip } from '../../ui';
import { SecretStatusRow, SectionShell, SectionState, TextField, useSectionForm } from './sections';
import type { ChannelData } from './types';

const CHANNEL_DEFAULTS: ChannelData = {
  channel_id: '',
  channel_title: '',
  default_visibility: 'private',
  description_footer: '',
  default_playlists: [],
};

export function ChannelSection() {
  const form = useSectionForm<ChannelData>('channel', CHANNEL_DEFAULTS);
  const [playlistInput, setPlaylistInput] = useState('');
  if (form.query.isPending) {
    return (
      <p className="muted" data-testid="settings-channel-loading">
        Loading…
      </p>
    );
  }
  if (form.query.isError) {
    return (
      <SectionState
        section="channel"
        error={form.query.error}
        onRetry={() => void form.query.refetch()}
      />
    );
  }
  if (form.draft === null) return null;

  const data = form.draft;
  const secretConfigured = form.query.data?.secrets?.youtube_oauth_token?.configured === true;
  const connected = data.channel_title !== '' || data.channel_id !== '';

  function addPlaylist(): void {
    const name = playlistInput.trim();
    if (name === '' || data.default_playlists.includes(name)) return;
    form.update({ default_playlists: [...data.default_playlists, name] });
    setPlaylistInput('');
  }

  return (
    <SectionShell
      title="YouTube channel"
      intro={
        connected
          ? 'The channel new videos go to, and the defaults every publish starts with.'
          : 'No channel is connected yet. Until then, publishing offers a download instead of an upload.'
      }
      changeCount={form.changeCount}
      status={form.status}
      errorMessage={form.errorMessage}
      updatedAt={form.query.data?.updated_at ?? null}
      onSave={form.onSave}
      onUndo={form.undo}
    >
      <TextField
        label="Channel title"
        value={data.channel_title}
        onChange={(value) => form.update({ channel_title: value })}
        testid="settings-channel-title"
      />
      <TextField
        label="Channel id"
        value={data.channel_id}
        onChange={(value) => form.update({ channel_id: value })}
        testid="settings-channel-id"
      />
      <label className="settings__field">
        <span className="settings__field-label">Default visibility</span>
        <select
          value={data.default_visibility}
          onChange={(event) =>
            form.update({
              default_visibility: event.target.value as ChannelData['default_visibility'],
            })
          }
          data-testid="settings-default-visibility"
        >
          <option value="private">Private</option>
          <option value="unlisted">Unlisted</option>
          <option value="public">Public</option>
        </select>
      </label>
      <label className="settings__field">
        <span className="settings__field-label">Description footer</span>
        <textarea
          value={data.description_footer}
          onChange={(event) => form.update({ description_footer: event.target.value })}
          data-testid="settings-description-footer"
        />
        <span className="settings__hint">
          Added to the end of every video description on the publish screen.
        </span>
      </label>
      <div className="settings__field">
        <span className="settings__field-label">Default playlists</span>
        <div className="settings__chips">
          {data.default_playlists.map((playlist) => (
            <Chip
              key={playlist}
              onClick={() =>
                form.update({
                  default_playlists: data.default_playlists.filter((name) => name !== playlist),
                })
              }
              data-testid={`settings-playlist-${playlist}`}
            >
              {playlist} ×
            </Chip>
          ))}
        </div>
        <div className="settings__playlist-add">
          <input
            value={playlistInput}
            placeholder="Playlist name"
            onChange={(event) => setPlaylistInput(event.target.value)}
            data-testid="settings-playlist-input"
          />
          <Button variant="secondary" size="md" onClick={addPlaylist}>
            Add
          </Button>
        </div>
      </div>
      <SecretStatusRow
        name="YouTube connection token"
        secretKey="youtube_oauth_token"
        configured={secretConfigured}
      />
    </SectionShell>
  );
}
