import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it } from "vitest";
import type { DbParametersMap } from "../../api/studio";
import { DbParameters } from "./DbParameters";
import { parameterNames, queryParameters, quoteIdentifier } from "./dbSql";

it("quotes scoped table names separately and preserves dots within column names", () => {
  expect(quoteIdentifier("oracle", 'OPS.T"A', true)).toBe('"OPS"."T""A"');
  expect(quoteIdentifier("oracle", "T.A")).toBe('"T.A"');
  expect(quoteIdentifier("mysql", "a`b.c")).toBe("`a``b.c`");
});

it("recognizes distinct parameters outside quoted strings and identifiers", () => {
  expect(parameterNames("SELECT 'A'':x', \":x\", `:x`, :p, :_2, :p, :P")).toEqual(["p", "_2", "P"]);
  expect(queryParameters("SELECT ':name'", {})).toBeUndefined();
  const parameter = { type: "number", value: "42" } as const;
  expect(queryParameters("SELECT :p, :p", { p: parameter, q: parameter })).toEqual({ p: parameter });
  expect(() => queryParameters("SELECT :constructor", {})).toThrow(":constructor");
  const proto = { ["__proto__"]: parameter };
  expect(queryParameters("SELECT :__proto__", proto)).toEqual(proto);
});

it("rejects missing, invalid or excessive inputs before draft creation", () => {
  for (const entry of [
    { type: "text", value: "" },
    { type: "number", value: "1 OR 1=1" },
    { type: "date", value: "2025-02-29" },
    { type: "text", value: "note; another" },
  ] as const) {
    expect(() => queryParameters("SELECT :value", { value: entry })).toThrow(":value");
  }
  const excessive = Array.from({ length: 33 }, (_, i) => ":a" + i).join(", ");
  expect(() => queryParameters("SELECT " + excessive, {})).toThrow("32");
});

it("shares repeated values and locks controls during review", async () => {
  const user = userEvent.setup();
  function Editor({ locked }: { locked: boolean }) {
    const [values, setValues] = useState<DbParametersMap>({});
    return <DbParameters sql="SELECT :n, :n" values={values} onChange={setValues} locked={locked} />;
  }
  const view = render(<Editor locked={false} />);
  const select = screen.getByLabelText(":n 형식");
  const input = screen.getByLabelText(":n 값");
  await user.selectOptions(select, "number");
  await user.type(input, "-2.5");
  view.rerender(<Editor locked />);
  expect(select).toBeDisabled();
  expect(input).toBeDisabled();
  expect(input).toHaveValue("-2.5");
});
