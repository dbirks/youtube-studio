/**
 * The unknown-route page (walk-fixes1). The phone header names it "Not
 * found" instead of the raw path segment, and the body carries no heading
 * on the phone (phone rule 1 — the header already shows the title). The
 * old "Not built yet." line belonged to the unbuilt-screen placeholder;
 * this page is built and says plainly that the page does not exist.
 */

import { usePhoneHeaderOverride } from '../../shell/HeaderOverride';
import { Button } from '../../ui';
import { useIsPhone } from '../home/screenHooks';

export default function NotFoundScreen() {
  const isPhone = useIsPhone();
  usePhoneHeaderOverride('Not found');
  return (
    <div className="screen-placeholder">
      {isPhone ? null : <h1>Not found</h1>}
      <p className="muted">That page does not exist.</p>
      <Button href="/" variant="secondary" size="md">
        Back to Home
      </Button>
    </div>
  );
}
