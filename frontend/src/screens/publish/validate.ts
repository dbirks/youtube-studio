/**
 * Client-side validation of the publish draft, mirroring the backend
 * validator (backend/src/studio/core/validate.py): title length, description
 * length and the "scheduled time in the past" rule. Server problems arrive
 * with the page; these run on every keystroke so Approve stays disabled.
 */

import {
  DESCRIPTION_MAX_CHARS,
  type PublishFields,
  type PublishProblem,
  TITLE_MAX_CHARS,
} from './types';

export function clientProblems(fields: PublishFields): PublishProblem[] {
  const problems: PublishProblem[] = [];
  const title = fields.title.trim();
  if (title.length === 0) {
    problems.push({ field: 'title', text: 'The title is empty. Add a title before approving.' });
  } else if (title.length > TITLE_MAX_CHARS) {
    problems.push({
      field: 'title',
      text: `The title is ${String(title.length)} characters. YouTube allows ${String(TITLE_MAX_CHARS)}. Shorten it.`,
    });
  }
  if (fields.description.length > DESCRIPTION_MAX_CHARS) {
    problems.push({
      field: 'description',
      text: `The description is ${String(fields.description.length)} characters. YouTube allows ${String(DESCRIPTION_MAX_CHARS)}. Shorten it.`,
    });
  }
  if (
    fields.privacy === 'private' &&
    fields.publish_at !== null &&
    new Date(fields.publish_at).getTime() <= Date.now()
  ) {
    problems.push({
      field: 'publish_at',
      text: 'The scheduled time is in the past. Choose a future time, or clear the schedule to publish right away.',
    });
  }
  return problems;
}
