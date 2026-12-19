/**
 * Publish screen (handoff 06, canvas R2-publish.dc.html).
 *
 * Preview and checks on the left, editable fields in the middle, the
 * approval card on the right. Edits save after a 600 ms pause (PUT
 * /revisions/{id}/publish); Approve is disabled while saving, while there
 * are problems, or while the on-screen fields are ahead of the saved ones —
 * so a quick type-then-click can never approve old text. A save reply only
 * replaces the draft when nothing was typed after that save was sent;
 * otherwise the draft is kept, stays unsaved and saves next. Approve sends
 * the digest of the page the owner was looking at: it re-checks the digest
 * and the approval conditions at send time, a 409 intent_changed (or a
 * server-side page change) shows "Something changed. Check it again." and
 * requires a fresh click. Public needs a second confirmation, and that
 * question closes if the page changes while it is open. After approval the
 * card shows the working row per step.
 *
 * States: loading, no revision to publish, request error, endpoint down.
 */

import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useParams, useSearchParams } from 'react-router';
import { ApiError, isNotFound } from '../../api/client';
import { useProject } from '../../api/queries';
import { Button, ProjectNotFound } from '../../ui';
import { ApprovalCard, type SaveStatus } from './ApprovalCard';
import { type FieldProblems, FieldsForm } from './FieldsForm';
import { PreviewChecks } from './PreviewChecks';
import { PublishBanners } from './PublishBanners';
import {
  publishQueryKeys,
  useApprovePublish,
  usePublishEvents,
  usePublishPage,
  useResumePublish,
  useSavePublishFields,
} from './queries';
import { PublishEmpty, PublishError, PublishLoading } from './StateViews';
import type { PublishFields, PublishPage } from './types';
import { clientProblems } from './validate';
import './publish.css';

const SAVE_DEBOUNCE_MS = 600;

/**
 * Content signature of a page: digest, render, checks, problems, fields and
 * approval. Used to notice a server-side page change (an event refetch),
 * which must close an open public confirmation instead of approving blind.
 */
function pageSignature(page: PublishPage): string {
  return JSON.stringify([
    page.intent_digest,
    page.revision.id,
    page.revision.render_sha256,
    page.fields,
    page.checks,
    page.problems,
    page.approval,
  ]);
}

/** Marks the active screen so this stylesheet can adapt the shell panel. */
function useBodyScreen(name: string): void {
  useEffect(() => {
    document.body.dataset.screen = name;
    return () => {
      delete document.body.dataset.screen;
    };
  }, [name]);
}

export default function PublishScreen() {
  useBodyScreen('publish');
  const { projectId } = useParams<{ projectId: string }>();
  const [searchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const project = useProject(projectId ?? '');
  const revisionParam = searchParams.get('revision');
  const revisionId = revisionParam ?? project.data?.project.suggested_revision_id ?? null;

  usePublishEvents(projectId ?? null);
  const pageQuery = usePublishPage(revisionId);
  const page = pageQuery.data ?? null;

  const [fields, setFields] = useState<PublishFields | null>(null);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);
  const [confirmingPublic, setConfirmingPublic] = useState(false);
  const [hadApproval, setHadApproval] = useState(false);
  const [intentChanged, setIntentChanged] = useState(false);
  /** The server's plain-words refusal of the last Approve (422 etc). */
  const [approveError, setApproveError] = useState<string | null>(null);
  const approvingRef = useRef(false);
  const saveSeqRef = useRef(0);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;
  /** Bumped on every edit; tells a save reply whether the draft moved on. */
  const editSeqRef = useRef(0);
  /** The digest recorded when Approve was last requested. */
  const requestedDigestRef = useRef<string | null>(null);
  const pageSigRef = useRef<string | null>(null);
  const prevDigestRef = useRef<string | null>(null);
  /** The digest the owner's own last save produced. */
  const ownDigestRef = useRef<string | null>(null);
  /** Bumped when a stale save reply must trigger the next save. */
  const [resaveTick, setResaveTick] = useState(0);

  const saveMutation = useSavePublishFields(revisionId ?? '');
  const approveMutation = useApprovePublish(revisionId ?? '');
  const resumeMutation = useResumePublish(revisionId ?? '');

  // Sync the draft with the server page unless the owner has unsaved edits.
  useEffect(() => {
    if (page === null || dirtyRef.current) return;
    setFields(page.fields);
    setDirty(false);
    setSaving(false);
    setSaveFailed(false);
  }, [page]);

  useEffect(() => {
    if (page?.approval?.current === true) setHadApproval(true);
  }, [page]);

  // Debounced save: 600 ms after the last edit, then PUT the draft fields.
  const saveRef = useRef<(draft: PublishFields) => void>(() => {});
  saveRef.current = (draft: PublishFields) => {
    if (revisionId === null) return;
    const seq = ++saveSeqRef.current;
    const editsAtSend = editSeqRef.current;
    setSaving(true);
    saveMutation.mutate(draft, {
      onSuccess: (next) => {
        if (seq !== saveSeqRef.current) return;
        ownDigestRef.current = next.intent_digest;
        // Keep the cached page current so Approve sends the NEW digest.
        if (revisionId !== null) {
          queryClient.setQueryData(publishQueryKeys.page(revisionId), next);
        }
        if (editSeqRef.current !== editsAtSend) {
          // The owner typed after this save was sent. Replacing the fields
          // here would swallow that typing (and clear dirty), so keep the
          // draft, keep it unsaved, and let the debounce save it next.
          setSaving(false);
          setResaveTick((tick) => tick + 1);
          return;
        }
        setFields(next.fields);
        setDirty(false);
        setSaving(false);
        setSaveFailed(false);
      },
      onError: () => {
        if (seq !== saveSeqRef.current) return;
        setSaving(false);
        setSaveFailed(true);
      },
    });
  };
  // resaveTick is a deliberate trigger-only dependency: a stale save reply
  // bumps it so the kept draft saves again after the next pause.
  // biome-ignore lint/correctness/useExhaustiveDependencies: trigger-only dep
  useEffect(() => {
    if (fields === null || !dirty) return;
    const timer = setTimeout(() => saveRef.current(fields), SAVE_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [fields, dirty, resaveTick]);

  function onFieldsChange(patch: Partial<PublishFields>): void {
    editSeqRef.current += 1;
    setFields((prev) => (prev === null ? prev : { ...prev, ...patch }));
    setDirty(true);
    setConfirmingPublic(false);
    setIntentChanged(false);
    setApproveError(null);
  }

  /** "Try again" after a failed save: PUT the current draft right away. */
  function onRetrySave(): void {
    if (fields !== null) saveRef.current(fields);
  }

  // A page change from the server must not be approved blind: close an open
  // public question, and when what would be approved moved without the owner's
  // own edit, say so, for every visibility.
  useEffect(() => {
    if (page === null) return;
    const signature = pageSignature(page);
    const previous = pageSigRef.current;
    const previousDigest = prevDigestRef.current;
    pageSigRef.current = signature;
    prevDigestRef.current = page.intent_digest;
    if (previous === null || previous === signature) return;
    if (confirmingPublic) setConfirmingPublic(false);
    if (previousDigest !== page.intent_digest && page.intent_digest !== ownDigestRef.current) {
      setIntentChanged(true);
    }
  }, [page, confirmingPublic]);

  const localProblems = useMemo(() => (fields === null ? [] : clientProblems(fields)), [fields]);
  const fieldProblems: FieldProblems = {};
  for (const problem of page?.problems ?? []) fieldProblems[problem.field] = problem.text;
  for (const problem of localProblems) fieldProblems[problem.field] = problem.text;
  const problemTexts = [...(page?.problems ?? []), ...localProblems].map((problem) => problem.text);

  const connected = page?.channel?.connected === true;
  const approved = page?.approval?.current === true;
  const canApprove =
    page !== null &&
    fields !== null &&
    !dirty &&
    !saving &&
    !approved &&
    connected &&
    localProblems.length === 0 &&
    page.problems.length === 0;

  function requestApprove(): void {
    if (!canApprove || approvingRef.current || page === null) return;
    requestedDigestRef.current = page.intent_digest;
    if (fields !== null && fields.privacy === 'public' && !confirmingPublic) {
      setConfirmingPublic(true);
      /* The question lives in the approval card; on the phone the sticky
         bar hides while it is open, so bring the card into view (ui-walk
         item 13: the action must stay reachable). */
      if (window.matchMedia('(max-width: 699px)').matches) {
        document.querySelector('.publish__approval')?.scrollIntoView({ block: 'start' });
      }
      return;
    }
    sendApprove();
  }

  function sendApprove(): void {
    // Synchronous guard: a double-click can only ever send one request.
    if (page === null || revisionId === null || approvingRef.current) return;
    // Re-check at send time: the page may have changed while a question
    // was open. Never send a digest the owner is not looking at.
    if (!canApprove) return;
    if (requestedDigestRef.current !== null && page.intent_digest !== requestedDigestRef.current) {
      setIntentChanged(true);
      void queryClient.invalidateQueries({ queryKey: publishQueryKeys.page(revisionId) });
      return;
    }
    approvingRef.current = true;
    setConfirmingPublic(false);
    approveMutation.mutate(page.intent_digest, {
      onSuccess: (next) => {
        approvingRef.current = false;
        setIntentChanged(false);
        setApproveError(null);
        queryClient.setQueryData(publishQueryKeys.page(revisionId), next);
      },
      onError: (error: unknown) => {
        approvingRef.current = false;
        if (error instanceof ApiError && error.status === 409 && error.code === 'intent_changed') {
          setIntentChanged(true);
          void queryClient.invalidateQueries({ queryKey: publishQueryKeys.page(revisionId) });
          return;
        }
        // Any other refusal (uploads switched off, channel not configured,
        // files moved) shows the server's plain words instead of failing
        // silently; the download link stays offered.
        setApproveError(
          error instanceof ApiError && error.message !== ''
            ? error.message
            : 'The approval request failed. Nothing was uploaded.',
        );
      },
    });
  }

  function onResume(): void {
    if (revisionId === null) return;
    resumeMutation.mutate(undefined, {
      onSuccess: (next) => {
        queryClient.setQueryData(publishQueryKeys.page(revisionId), next);
      },
    });
  }

  if ((revisionId !== null && pageQuery.isPending) || (revisionId === null && project.isPending)) {
    return <PublishLoading />;
  }

  if (project.isError && isNotFound(project.error)) {
    // The server answered 404: the project does not exist (ui-screens-fit
    // item 5); only network failures say the server is unreachable.
    return (
      <div className="publish" data-testid="publish-not-found">
        <ProjectNotFound />
      </div>
    );
  }

  if (pageQuery.isError || (revisionId === null && project.isError)) {
    const failedQuery = pageQuery.isError ? pageQuery : project;
    return (
      <PublishError
        error={failedQuery.error}
        projectId={projectId}
        onRetry={() => void failedQuery.refetch()}
      />
    );
  }

  if (revisionId === null || page === null) {
    return <PublishEmpty projectId={projectId} />;
  }

  const saveStatus: SaveStatus = saving
    ? 'saving'
    : saveFailed
      ? 'error'
      : dirty
        ? 'unsaved'
        : 'idle';

  /* The headings name the video (its candidate), not the project: older
     revision rows carry the project title as their own (ui-screens-fit
     item 1). Same rule as the backend's publish page: a revision title
     that is just the project's title yields to the candidate's. */
  const candidate =
    project.data?.candidates.find((item) => item.id === page.revision.candidate_id) ?? null;
  const revisionTitle = page.revision.title;
  const projectTitle = project.data?.project.title ?? '';
  const videoTitle =
    revisionTitle !== '' && revisionTitle !== projectTitle
      ? revisionTitle
      : (candidate?.title ?? revisionTitle);

  return (
    <div className="publish" data-testid="publish">
      <PublishBanners page={page} intentChanged={intentChanged} approveError={approveError} />

      <div className="publish__grid">
        <PreviewChecks page={page} videoTitle={videoTitle} />
        {fields !== null ? (
          <FieldsForm
            page={page}
            fields={fields}
            onChange={onFieldsChange}
            problems={fieldProblems}
          />
        ) : null}
        <ApprovalCard
          page={page}
          videoTitle={videoTitle}
          privacy={fields?.privacy ?? page.fields.privacy}
          publishAt={fields?.publish_at ?? page.fields.publish_at}
          saveStatus={saveStatus}
          canApprove={canApprove}
          approvePending={approveMutation.isPending}
          confirmingPublic={confirmingPublic}
          approvalCleared={(hadApproval && !approved) || page.approval_cleared === true}
          problems={problemTexts}
          onApprove={requestApprove}
          onCancelConfirm={() => setConfirmingPublic(false)}
          onConfirmPublic={sendApprove}
          onRetrySave={onRetrySave}
          onResume={onResume}
          resumePending={resumeMutation.isPending}
        />
      </div>

      {/* Phone only (CSS): the primary action stays on screen however far
          the owner has scrolled (ui-walk item 13). After approval the card
          reports the operation, and the public question replaces the bar.
          The same handlers and guards as the card's buttons: one approval,
          one digest, nothing new. */}
      {!approved && !(connected && confirmingPublic) ? (
        <div className="publish__sticky" data-testid="publish-sticky">
          {connected ? (
            <Button
              variant="primary"
              size="lg"
              onClick={requestApprove}
              disabled={!canApprove || approveMutation.isPending}
              data-testid="publish-sticky-approve"
            >
              {approveMutation.isPending ? 'Approving…' : 'Approve and upload'}
            </Button>
          ) : (
            <Button
              variant="primary"
              size="lg"
              href={`/api/revisions/${page.revision.id}/export`}
              download
              data-testid="publish-sticky-download"
            >
              Download MP4 + SRT
            </Button>
          )}
        </div>
      ) : null}
    </div>
  );
}
