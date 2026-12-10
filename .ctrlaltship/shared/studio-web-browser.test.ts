import { expect, test } from "bun:test";
// @ts-expect-error plain JavaScript module
import { parseAccountEnv } from "./studio-web-browser.mjs";

test("the account file parses into names and values, keeping any equals sign in a value", () => {
  expect(parseAccountEnv("A=1\nB=x=y\r\nC=\n\nnoequals\n")).toEqual({ A: "1", B: "x=y", C: "" });
});
