/**
 * Home screen (handoff 01, canvas R2-home.dc.html).
 *
 * Desktop: "Ready for you" card, question and idea cards in the main column,
 * and the right column (New note mic, director conversation, Working now)
 * rendered through a portal into the shell's panel slot. Phone (<700px):
 * Home is the hub — ready card, questions, idea, last message, big mic.
 *
 * States: first-run empty, partial (rendering candidates, pending
 * transcription), failed work rows, banners, and endpoint-down.
 */

import { createPortal } from 'react-dom';
import { useHome } from '../../api/queries';
import { CardView } from '../../cards';
import { Banner } from '../../ui';
import { HomeAside } from './HomeAside';
import { HomeEmpty } from './HomeEmpty';
import { HomeReadyCard } from './HomeReadyCard';
import { PhoneHome } from './PhoneHome';
import { useBodyScreen, useIsPhone, useShellPanelSlot } from './screenHooks';
import './home.css';

export default function HomeScreen() {
  const home = useHome();
  const isPhone = useIsPhone();
  const panelSlot = useShellPanelSlot();
  useBodyScreen('home');

  if (home.isPending) {
    return (
      <div className="home" data-testid="home-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }

  if (home.isError) {
    return (
      <div className="home" data-testid="home-error">
        <h1>Home</h1>
        <p className="muted home__error-text">
          Can't reach the studio server. Nothing is lost; this page loads again when the server is
          back.
        </p>
        <button
          type="button"
          className="btn btn--md btn--secondary"
          onClick={() => void home.refetch()}
        >
          Retry
        </button>
      </div>
    );
  }

  const data = home.data;
  const firstRun =
    data.ready === null &&
    data.messages.length === 0 &&
    data.questions.length === 0 &&
    data.ideas.length === 0 &&
    data.tasks.length === 0;

  /* Cards shown in the main column appear in the conversation as a one-line
     reference instead of a second copy (visual review 12). */
  const columnCardIds = new Set<string>([
    ...data.questions.map((card) => card.id),
    ...data.ideas.map((card) => card.id),
  ]);

  if (isPhone) {
    return <PhoneHome data={data} />;
  }

  return (
    <div className="home" data-testid="home">
      <div className="home__column">
        {/* Banners sit once, above the content (visual review: the sample
            projects note must not appear twice on desktop Home). */}
        {data.banners
          .filter((banner) => banner.code !== 'model_endpoint_down')
          .map((banner) => (
            <Banner key={banner.code} title={banner.text} />
          ))}
        {data.ready === null ? (
          <HomeEmpty
            firstRun={firstRun}
            tasks={data.tasks}
            activity={data.activity}
            expectation={data.expectation}
          />
        ) : (
          <HomeReadyCard ready={data.ready} />
        )}
        {data.questions.length > 0 ? (
          <div className="home__questions" data-testid="home-questions">
            {data.questions.map((card) => (
              <CardView key={card.id} card={card} />
            ))}
          </div>
        ) : null}
        {data.ideas.map((card) => (
          <CardView key={card.id} card={card} />
        ))}
      </div>
      {panelSlot
        ? createPortal(
            <HomeAside
              messages={data.messages}
              tasks={data.tasks}
              banners={data.banners}
              columnCardIds={columnCardIds}
              activity={data.activity}
              hideMic={firstRun}
            />,
            panelSlot,
          )
        : null}
    </div>
  );
}
