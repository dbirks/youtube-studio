/**
 * Settings on the phone is an index, not a menu of pills (handoff screen 24,
 * phone rule 2): three groups — Making videos, Machines, Publishing — as
 * 56px rows, label left, the section's current value right in muted text,
 * chevron. "Not connected" is the one value in needs-you colour (rule 8):
 * it is the only thing here that needs the owner. Tapping a row opens the
 * section's own phone page (/settings/:section), whose back goes here.
 *
 * The current values come from the same GET endpoints the section pages use
 * (GET /api/settings/{section}, GET /api/guidance); a value that has not
 * loaded or failed stays empty rather than pretending.
 */

import { Link } from 'react-router';
import { Icon, SectionLabel } from '../../ui';
import { useGuidance, useSetting } from './queries';

interface IndexRow {
  slug: string;
  label: string;
}

/** Group order and row labels from the design (canvas R3-settings.dc.html). */
const INDEX_GROUPS: { label: string; rows: IndexRow[] }[] = [
  {
    label: 'Making videos',
    rows: [
      { slug: 'voices', label: 'Voice' },
      { slug: 'guidance', label: 'Guidance' },
      { slug: 'proactive', label: 'Proactive work' },
    ],
  },
  {
    label: 'Machines',
    rows: [
      { slug: 'models', label: 'Models and endpoints' },
      { slug: 'limits', label: 'Limits and queues' },
    ],
  },
  {
    label: 'Publishing',
    rows: [{ slug: 'channel', label: 'YouTube channel' }],
  },
];

function text(data: Record<string, unknown> | undefined, key: string): string {
  const value = data?.[key];
  return typeof value === 'string' ? value : '';
}

function num(data: Record<string, unknown> | undefined, key: string): number | null {
  const value = data?.[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** The endpoint's host in plain words: local addresses read "local". */
function endpointValue(url: string): string {
  if (url === '') return 'not set';
  try {
    const host = new URL(url).hostname;
    if (host === 'localhost' || host === '127.0.0.1' || host === '0.0.0.0' || host === '::1') {
      return 'local';
    }
    return host;
  } catch {
    return 'custom';
  }
}

interface RowValue {
  /** undefined while the query has not answered (loading or failed). */
  value: string | undefined;
  needsYou: boolean;
}

function useIndexValues(): Record<string, RowValue> {
  const voices = useSetting('voices');
  const guidance = useGuidance();
  const proactive = useSetting('proactive');
  const models = useSetting('models');
  const limits = useSetting('limits');
  const channel = useSetting('channel');

  const voice: RowValue =
    voices.data === undefined
      ? { value: undefined, needsYou: false }
      : {
          value: text(voices.data.data, 'default_voice') || 'not set',
          needsYou: false,
        };
  const guidanceValue: RowValue =
    guidance.data === undefined
      ? { value: undefined, needsYou: false }
      : {
          value:
            guidance.data.current === null
              ? 'no version yet'
              : `v${String(guidance.data.current.version)}`,
          needsYou: false,
        };
  const proactiveValue: RowValue =
    proactive.data === undefined
      ? { value: undefined, needsYou: false }
      : proactive.data.data.enabled === true
        ? {
            value: `every ${String(num(proactive.data.data, 'cadence_minutes') ?? 60)} min`,
            needsYou: false,
          }
        : { value: 'ask first', needsYou: false };
  const modelsValue: RowValue =
    models.data === undefined
      ? { value: undefined, needsYou: false }
      : { value: endpointValue(text(models.data.data, 'inference_base_url')), needsYou: false };
  const limitsValue: RowValue =
    limits.data === undefined
      ? { value: undefined, needsYou: false }
      : {
          value: `${String(num(limits.data.data, 'max_concurrent_tasks') ?? 3)} at once`,
          needsYou: false,
        };
  const connected =
    channel.data !== undefined &&
    (text(channel.data.data, 'channel_title') !== '' ||
      text(channel.data.data, 'channel_id') !== '');
  const channelValue: RowValue =
    channel.data === undefined
      ? { value: undefined, needsYou: false }
      : {
          value: connected ? text(channel.data.data, 'channel_title') : 'not connected',
          needsYou: !connected,
        };

  return {
    voices: voice,
    guidance: guidanceValue,
    proactive: proactiveValue,
    models: modelsValue,
    limits: limitsValue,
    channel: channelValue,
  };
}

function IndexRowLink({ row, value }: { row: IndexRow; value: RowValue }) {
  const valueClass = value.needsYou
    ? 'settings-index__value settings-index__value--needs-you'
    : 'settings-index__value';
  return (
    <Link
      to={`/settings/${row.slug}`}
      className="settings-index__row"
      data-testid={`settings-index-row-${row.slug}`}
    >
      <span className="settings-index__label">{row.label}</span>
      <span className={valueClass} data-testid={`settings-index-value-${row.slug}`}>
        {value.value ?? ''}
      </span>
      <Icon name="chevron-right" size={18} className="settings-index__chevron" />
    </Link>
  );
}

export function PhoneSettingsIndex() {
  const values = useIndexValues();
  return (
    <div className="settings-index" data-testid="settings-index">
      {INDEX_GROUPS.map((group) => (
        <div className="settings-index__group" key={group.label}>
          <SectionLabel className="settings-index__group-label">{group.label}</SectionLabel>
          <div className="settings-index__card">
            {group.rows.map((row) => (
              <IndexRowLink
                key={row.slug}
                row={row}
                value={values[row.slug] ?? { value: undefined, needsYou: false }}
              />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
