import type { DbEngine, DbParametersMap } from "../../api/studio";

// Only scoped table names contain a separate owner. A dot inside a column is literal.
export function quoteIdentifier(engine: DbEngine, name: string, qualified = false) {
  const quote = engine === "mysql" ? "`" : '"';
  const escape = (part: string) => quote + part.replaceAll(quote, quote + quote) + quote;
  return qualified ? name.split(".").map(escape).join(".") : escape(name);
}

export function parameterNames(sql: string): string[] {
  // Both dialects use doubled delimiters. The server rejects comments and backslashes.
  const names = new Set<string>();
  let quote = "";
  for (let i = 0; i < sql.length; i++) {
    const char = sql[i]!;
    if (quote) {
      if (char === quote) {
        if (sql[i + 1] === quote) i++;
        else quote = "";
      }
    } else if (char === "'" || char === '"' || char === "`") {
      quote = char;
    } else if (char === ":") {
      const name = /^[A-Za-z_][A-Za-z_0-9]*/.exec(sql.slice(i + 1))?.[0];
      if (name) names.add(name);
    }
  }
  return [...names];
}

export function parameterError(names: string[]) {
  if (names.length > 32) return "파라미터 이름은 최대 32개까지 사용할 수 있습니다.";
  if (names.some((name) => name.length > 64)) return "파라미터 이름을 64자 이내로 입력하세요.";
  return undefined;
}

export function getParameter(values: DbParametersMap, name: string): DbParametersMap[string] {
  return Object.hasOwn(values, name) ? values[name]! : { type: "text", value: "" };
}

export function queryParameters(sql: string, values: DbParametersMap): DbParametersMap | undefined {
  const names = parameterNames(sql);
  if (!names.length) return undefined;
  const error = parameterError(names);
  if (error) throw new Error(error);
  return Object.fromEntries(names.map((name) => {
    const parameter = getParameter(values, name);
    const { value, type } = parameter;
    if (!value || value.length > 2000) throw new Error(`:${name} 값을 1~2,000자로 입력하세요.`);
    if (type === "number" && (value.length > 64 || !/^-?\d+(?:\.\d+)?$/.test(value))) {
      throw new Error(`:${name}에 정수 또는 소수를 64자 이내로 입력하세요.`);
    }
    if (type === "date" && (!/^(?!0000)\d{4}-\d{2}-\d{2}$/.test(value) || !Number.isFinite(Date.parse(value))
      || new Date(value).toISOString().slice(0, 10) !== value)) {
      throw new Error(`:${name}에 유효한 날짜를 입력하세요.`);
    }
    if (type === "text" && /;|\/\*|--|#|\\|\x00/.test(value)) {
      throw new Error(`:${name}에 SQL에서 제한하는 구분자나 주석 문자를 사용할 수 없습니다.`);
    }
    return [name, parameter];
  }));
}
