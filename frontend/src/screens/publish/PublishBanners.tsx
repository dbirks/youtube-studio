/**
 * Publish screen banners: the test-mode strip, the 409 "something changed"
 * notice and the earlier-uploads warning (same render already on YouTube).
 */

import { Banner } from '../../ui';
import { formatAgo } from './format';
import type { PublishPage } from './types';

interface PublishBannersProps {
  page: PublishPage;
  intentChanged: boolean;
}

export function PublishBanners({ page, intentChanged }: PublishBannersProps) {
  return (
    <>
      {page.channel?.test_mode === true ? (
        <div className="publish__test-mode" data-testid="publish-test-mode" role="status">
          Test mode: nothing is sent to YouTube.
        </div>
      ) : null}
      {intentChanged ? (
        <Banner title="Something changed. Check it again.">
          The fields or the approval changed since this page loaded, so the upload was not started.
          The page has been reloaded — review it and approve again.
        </Banner>
      ) : null}
      {page.earlier_uploads.length > 0 ? (
        <Banner title="This render is already on YouTube">
          <span>Uploading it again would create a second video. Earlier uploads:</span>
          <ul className="publish__earlier">
            {page.earlier_uploads.map((upload) => (
              <li key={upload.youtube_url}>
                <a href={upload.youtube_url} target="_blank" rel="noreferrer">
                  {upload.title}
                </a>{' '}
                · {formatAgo(upload.at)}
              </li>
            ))}
          </ul>
        </Banner>
      ) : null}
    </>
  );
}
