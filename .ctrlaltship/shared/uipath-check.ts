/** What one UiPath login check found: go on, check again later, or stop for a reason. */
export type UipathCheck =
  | { readonly kind: "ready" }
  | { readonly kind: "not-allowed" }
  | { readonly kind: "stop"; readonly reason: string }
  | { readonly kind: "other"; readonly reason: string };

const STATUS_MARK = "uipath-check status=";
const LOGIN_FAILED = "did not give a value";
const REFUSED = "Ctrl Alt Ship refused this request";
const MOST_WORDS = 600;

export const SIGN_IN = "Sign the runner in to UiPath: run <runner home>/logins/uipath/uipath-token --login.";

/** A command that calls UiPath once with the stand-in login and prints the status, and the answer when it is not 200. */
export function uipathCheckArgv(url: string): string[] {
  const script = [
    'body=$(mktemp)',
    'code=$(curl -sS --max-time 30 -o "$body" -w "%{http_code}" -H "Authorization: Bearer ${UIPATH_ACCESS_TOKEN:-}" "$1")',
    `echo "${STATUS_MARK}$code"`,
    '[ "$code" = 200 ] || head -c 2000 "$body"',
    "exit 0",
  ].join("; ");
  return ["sh", "-c", script, "uipath-check", url];
}

/** Reads the output of `uipathCheckArgv`. */
export function readUipathCheck(output: string): UipathCheck {
  const status = output.match(/uipath-check status=(\d{3})/)?.[1];
  const said = output.replace(/uipath-check status=\d{3}/, "").trim().slice(0, MOST_WORDS);
  if (output.includes(LOGIN_FAILED)) return { kind: "stop", reason: `${SIGN_IN} The runner said: ${said}` };
  if (output.includes(REFUSED)) return { kind: "stop", reason: `Fix the uipath service rule in .ctrlaltship/services/uipath.json. The runner said: ${said}` };
  if (status === "200") return { kind: "ready" };
  if (status === "401") return { kind: "not-allowed" };
  return { kind: "other", reason: `UiPath did not accept the check (status ${status ?? "none"}): ${said || "no output"}` };
}

/** Why the check stops when UiPath still refused the login at the deadline. */
export function notAllowedReason(minutes: number): string {
  return `UiPath refused the login for ${minutes} minutes. Allow uipath in the Inbox. If it is allowed already: ${SIGN_IN}`;
}
