import { expect, test } from "bun:test";
import { notAllowedReason, readUipathCheck, SIGN_IN, uipathCheckArgv } from "./uipath-check.js";

test("a 200 is ready", () => {
  expect(readUipathCheck("uipath-check status=200\n")).toEqual({ kind: "ready" });
});

test("a 401 from UiPath means the service is not allowed yet", () => {
  expect(readUipathCheck('uipath-check status=401\n{"error":"unauthorized"}')).toEqual({ kind: "not-allowed" });
});

test("a failed login command stops with the sign-in fix", () => {
  const output =
    "uipath-check status=502\n{\"message\":\"The connection uipath's command for Authorization did not give a value: it exited with code 1.\"}";
  const check = readUipathCheck(output);
  expect(check.kind).toBe("stop");
  if (check.kind !== "stop") return;
  expect(check.reason.startsWith(SIGN_IN)).toBe(true);
  expect(check.reason).toContain("it exited with code 1");
});

test("a path the service rule refuses stops with the rule to fix", () => {
  const output = 'uipath-check status=403\n{"message":"Ctrl Alt Ship refused this request to \\"UiPath tenant\\": it allows no GET /other/path."}';
  const check = readUipathCheck(output);
  expect(check.kind).toBe("stop");
  if (check.kind !== "stop") return;
  expect(check.reason).toContain(".ctrlaltship/services/uipath.json");
});

test("anything else is reported with its status", () => {
  expect(readUipathCheck("uipath-check status=503\nbusy")).toEqual({ kind: "other", reason: "UiPath did not accept the check (status 503): busy" });
  expect(readUipathCheck("curl: (7) Failed to connect")).toEqual({
    kind: "other",
    reason: "UiPath did not accept the check (status none): curl: (7) Failed to connect",
  });
});

test("the deadline reason asks for the Inbox answer and names the sign-in fix", () => {
  expect(notAllowedReason(30)).toContain("Allow uipath in the Inbox");
  expect(notAllowedReason(30)).toContain(SIGN_IN);
});

test("the check passes the address as an argument and never prints the token", () => {
  const argv = uipathCheckArgv("https://example.test/a");
  expect(argv.at(-1)).toBe("https://example.test/a");
  expect(argv[2]).not.toContain("echo \"$UIPATH_ACCESS_TOKEN");
  expect(argv[2]).toContain('[ "$code" = 200 ] || head -c 2000');
});
