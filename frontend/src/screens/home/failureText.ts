/**
 * Plain words for the raw failure text a task can carry (ui-walk item 2:
 * Home showed `status_code: 429, model_name: qwen4-35b-a3b, body: {'message':
 * 'backend at capacity', …}` verbatim).
 *
 * Most task errors are already plain sentences (the backend stores
 * plain-styled reasons). What leaks are raw server/exception dumps. This
 * module maps those to the same one-line sentences the backend's
 * `failure_summary` uses (studio/director/db_ops.py), so Home and the API
 * say the same thing; the raw text stays behind "Show details".
 */

/**
 * Markers that the text is a raw technical dump rather than a sentence the
 * backend already wrote for the owner. Without this gate, a plain reason
 * like "Model endpoint timed out twice; partial notes kept." would be
 * replaced by a generic line and lose its useful detail.
 */
const TECHNICAL_MARKER =
  /status_code|model_name|traceback|model\w*error|modelhttperror|body\s*[:=]\s*[{[]|\b(?:429|503)\b|backend at capacity|too many requests|rate.?limit|overloaded|output ?token ?limit/i;

/** The backend's known-technical patterns, same wording (db_ops.failure_summary). */
const BUSY =
  /backend at capacity|too many requests|rate.?limit|overloaded|modelratelimiterror|modelquotaexceedederror|modeloverloadederror|modelunavailableerror|\b(?:error|status|code|response|http)\D{0,10}(?:429|503)\b|\b(?:429|503)\s*(?:too many|service|unavailable|error|status|rate)/i;
const TOKEN_LIMIT = /outputtokenlimitexceeded|output ?token ?limit|token limit/i;
const CONNECTION =
  /modelconnectionerror|modelconnectionstalled|connectionerror|connection\s+(?:refused|reset|closed|aborted|failed|error)|(?:failed|could ?not|couldn't|unable to)\s+(?:connect|establish)|network\s+(?:error|is\s+(?:unreachable|down))|no route to host|name or service not known/i;
const TIMEOUT = /timed?\s*out|timeout|modeltimeouterror|modelrequesttimeout|deadline exceeded/i;

/**
 * The one plain sentence for a raw technical failure, or null when the text
 * is not a technical dump (the caller keeps its own plainer fallback).
 */
export function plainTechnicalFailure(error: string): string | null {
  const text = error.trim();
  if (text === '' || !TECHNICAL_MARKER.test(text)) return null;
  if (BUSY.test(text)) return 'The model server was busy; try again in a few minutes.';
  if (TOKEN_LIMIT.test(text)) return 'The model ran out of room to answer; try again.';
  if (CONNECTION.test(text)) return "Couldn't reach the model server.";
  if (TIMEOUT.test(text)) return 'The model took too long to answer.';
  return 'The model server had a problem; try again in a few minutes.';
}
