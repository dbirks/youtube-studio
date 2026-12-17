/**
 * Local copy of the ResearchPage contract (docs/contracts/app.md, "Research
 * page"). The screen reads GET /api/projects/{id}/research; every part the
 * director has not written is null, and the screen renders what exists.
 */

export type ResearchClaimStatus = 'sourced' | 'assumed' | 'disputed' | 'measured' | 'derived';

export interface ResearchSource {
  id: string;
  title: string;
  url: string;
  retrieved_at?: string | null;
}

export interface ResearchCalculation {
  unit: string | null;
  claim: string | null;
  inputs: Record<string, unknown> | null;
  result: number | string | null;
  expression: string | null;
}

/** One quote that shows (a part of) a claim, from the claim ledger's evidence. */
export interface ResearchClaimEvidence {
  quote: string;
  source_id: string | null;
  source_title: string | null;
  url: string | null;
}

export interface ResearchClaim {
  id: string;
  text: string;
  status: ResearchClaimStatus;
  quote: string | null;
  quote_verified: boolean;
  locator: string | null;
  source: ResearchSource | null;
  calculation: ResearchCalculation | null;
  /** The ledger's other quotes for this claim (the claim's own quote is not
   * repeated here), each with its source; empty when there is only one. */
  evidence: ResearchClaimEvidence[];
  /** Why the support check demoted the claim to `assumed`, when it did. */
  support_note: string | null;
}

export interface ResearchTreatment {
  title: string;
  mental_model: string;
  what_moves_and_why: string;
  spatial_representation: string;
  where_it_breaks: string;
  viewer_can_predict: string;
}

export type ResearchTaskResult = 'done' | 'partial' | 'failed' | 'cancelled' | 'queued' | 'running';

export interface ResearchTask {
  id: string;
  title: string;
  goal: string;
  state: string;
  progress: number | null;
  result: ResearchTaskResult;
  reason: string | null;
  summary: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface ResearchOpenPoint {
  prompt: string | null;
  choices: { id: string; label: string }[];
  assumption: string | null;
}

export interface ResearchMentalObject {
  summary: string;
  picture: string;
  mechanism: string;
  maps_to: string[];
  breaks_at: string[];
  viewer_can_predict: string[];
}

export interface ResearchPage {
  note: { text: string; at: string | null } | null;
  answer: string | null;
  mental_object: ResearchMentalObject | null;
  claims: ResearchClaim[];
  sources: ResearchSource[];
  treatments: ResearchTreatment[] | null;
  tasks: ResearchTask[];
  open_points: ResearchOpenPoint[] | null;
  /** The "for now" assumptions, under "WHAT I ASSUME FOR NOW". */
  assumptions?: string[] | null;
}

/** A page with nothing the director wrote yet (the empty state). */
export function isEmptyResearch(page: ResearchPage): boolean {
  return (
    page.note === null &&
    page.answer === null &&
    page.mental_object === null &&
    page.treatments === null &&
    page.open_points === null &&
    (page.assumptions ?? []).length === 0 &&
    page.claims.length === 0 &&
    page.sources.length === 0 &&
    page.tasks.length === 0
  );
}

/** True while any task is still queued or running (the page is filling in). */
export function isResearchActive(page: ResearchPage): boolean {
  return page.tasks.some((task) => task.state === 'queued' || task.state === 'running');
}
