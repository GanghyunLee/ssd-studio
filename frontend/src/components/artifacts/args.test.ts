import { describe, expect, it } from "vitest";
import { joinArgs, splitArgs } from "./args";

describe("splitArgs", () => {
  it("splits on any whitespace and ignores repeated or surrounding spaces", () => {
    expect(splitArgs("  --list   -v\t--json\n x ")).toEqual(["--list", "-v", "--json", "x"]);
    expect(splitArgs("")).toEqual([]);
    expect(splitArgs("   ")).toEqual([]);
  });

  it("groups quoted text, including quotes glued to other text", () => {
    expect(splitArgs(`--name "my disk" 'a b'`)).toEqual(["--name", "my disk", "a b"]);
    expect(splitArgs(`--out="C:\\Program Files\\x"`)).toEqual(["--out=C:\\Program Files\\x"]);
  });

  it("keeps empty quoted arguments", () => {
    expect(splitArgs(`a "" ''`)).toEqual(["a", "", ""]);
  });

  it("treats backslash-quote and double backslash as escapes inside double quotes only", () => {
    expect(splitArgs(`"say \\"hi\\"" "end\\\\"`)).toEqual(['say "hi"', "end\\"]);
    expect(splitArgs(`'it\\'`)).toEqual(["it\\"]);
  });

  it("keeps Windows path backslashes outside quotes", () => {
    expect(splitArgs("C:\\tools\\nvme.exe \\\\server\\share")).toEqual([
      "C:\\tools\\nvme.exe",
      "\\\\server\\share",
    ]);
  });

  it("keeps the text of an unterminated quote", () => {
    expect(splitArgs(`--title "half open`)).toEqual(["--title", "half open"]);
  });
});

describe("joinArgs", () => {
  it("leaves plain arguments bare and quotes the rest", () => {
    expect(joinArgs(["--list", "-v"])).toBe("--list -v");
    expect(joinArgs(["my disk", "", `it's`])).toBe(`"my disk" "" "it's"`);
    expect(joinArgs(['say "hi"'])).toBe(`"say \\"hi\\""`);
  });

  it("round-trips through splitArgs", () => {
    const cases: string[][] = [
      ["C:\\Program Files\\tool.exe", "--path", "C:\\my dir\\"],
      ["a\\\\b c", 'q"uote', "single'quote", "", " lead", "tab\there"],
      ["\\\\server\\share\\x", "plain"],
    ];
    for (const args of cases) expect(splitArgs(joinArgs(args))).toEqual(args);
  });
});
