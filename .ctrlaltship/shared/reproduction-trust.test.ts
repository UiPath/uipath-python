import { expect, test } from "bun:test";
import { mayUseUipath } from "./reproduction-trust.js";

const base = "UiPath/uipath-agents-python";

test("a fork never gets uipath, whatever its author is", () => {
  expect(mayUseUipath({ baseRepository: base, headRepository: "someone/uipath-agents-python", authorAssociation: "owner" })).toBe(false);
  expect(mayUseUipath({ baseRepository: base, headRepository: null, authorAssociation: "member" })).toBe(false);
});

test("an untrusted author never gets uipath", () => {
  for (const authorAssociation of ["contributor", "none"] as const) {
    expect(mayUseUipath({ baseRepository: base, headRepository: base, authorAssociation })).toBe(false);
  }
});

test("a trusted author of a same-repository pull request gets uipath", () => {
  for (const authorAssociation of ["owner", "member", "collaborator"] as const) {
    expect(mayUseUipath({ baseRepository: base, headRepository: base.toLowerCase(), authorAssociation })).toBe(true);
  }
});
