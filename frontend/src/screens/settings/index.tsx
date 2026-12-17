/**
 * Settings screen (task: menu per design; canvas R2-guidance.dc.html nav).
 *
 * Left menu (Voices, Models and endpoints, Guidance, Proactive work, Limits
 * and queues, YouTube channel) plus the section content, routed by
 * /settings/:section. Each section owns its loading/error states; the menu
 * stays put. Secrets are shown only as Configured / Not configured with the
 * environment variable to set (see sections.tsx).
 */

import type { ReactElement } from 'react';
import { useEffect } from 'react';
import { Link, useParams } from 'react-router';
import { ChannelSection } from './ChannelSection';
import { GuidanceSection } from './GuidanceSection';
import { LimitsSection, ModelsSection, ProactiveSection } from './SectionBodies';
import { SETTINGS_MENU } from './types';
import { VoicesSection } from './VoicesSection';
import './settings.css';

/** Marks the active screen so this stylesheet can adapt the shell panel. */
function useBodyScreen(name: string): void {
  useEffect(() => {
    document.body.dataset.screen = name;
    return () => {
      delete document.body.dataset.screen;
    };
  }, [name]);
}

const SECTION_COMPONENTS: Record<string, () => ReactElement | null> = {
  voices: VoicesSection,
  models: ModelsSection,
  proactive: ProactiveSection,
  limits: LimitsSection,
  channel: ChannelSection,
  guidance: GuidanceSection,
};

export default function SettingsScreen() {
  useBodyScreen('settings');
  const { section } = useParams<{ section?: string }>();
  const active = section ?? 'voices';
  const Section = SECTION_COMPONENTS[active];

  return (
    <div className="settings" data-testid="settings">
      <nav className="settings__menu" aria-label="Settings sections" data-testid="settings-menu">
        {SETTINGS_MENU.map((item) => (
          <Link
            key={item.slug}
            to={`/settings/${item.slug}`}
            className={`settings__menu-item${active === item.slug ? ' settings__menu-item--active' : ''}`}
            aria-current={active === item.slug ? 'page' : undefined}
            data-testid={`settings-menu-${item.slug}`}
          >
            {item.label}
          </Link>
        ))}
      </nav>
      <div className="settings__content">
        {Section !== undefined ? (
          <Section />
        ) : (
          <div data-testid="settings-unknown">
            <h2>Unknown section</h2>
            <p className="muted">That settings section doesn't exist. Pick one from the menu.</p>
          </div>
        )}
      </div>
    </div>
  );
}
