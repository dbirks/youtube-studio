import { Card, SectionLabel } from '../ui';

export interface ScreenPlaceholderProps {
  /** Screen title shown as the page heading. */
  title: string;
}

/**
 * Plain "Not built yet" state shared by every screen until its feature
 * slice is implemented. Deliberately minimal: no mock data.
 */
export function ScreenPlaceholder({ title }: ScreenPlaceholderProps) {
  return (
    <div className="screen-placeholder">
      <SectionLabel>{title}</SectionLabel>
      <h1>{title}</h1>
      <p className="muted">Not built yet.</p>
    </div>
  );
}

export function PlaceholderCard({ title }: ScreenPlaceholderProps) {
  return (
    <Card>
      <ScreenPlaceholder title={title} />
    </Card>
  );
}
