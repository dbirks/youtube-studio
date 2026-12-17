import { Button } from '../../ui';
import { ScreenPlaceholder } from '../Placeholder';

export default function NotFoundScreen() {
  return (
    <div className="screen-placeholder">
      <ScreenPlaceholder title="Not found" />
      <p className="muted">That page does not exist.</p>
      <Button href="/" variant="secondary" size="md">
        Back to Home
      </Button>
    </div>
  );
}
