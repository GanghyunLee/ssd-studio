import type { DbGrid } from "../../api/studio";

export interface Sort { column: number; direction: 1 | -1 }

// Preserve large identifiers and decimals without converting the mantissa to Number.
function decimalParts(value: string) {
  const [mantissa = "", exponent = "0"] = value.replace(/^[+-]/, "").split(/e/i);
  const [whole = "", fraction = ""] = mantissa.split(".");
  const digits = (whole + fraction).replace(/^0+/, "");
  const sign = !digits ? 0 : value.startsWith("-") ? -1 : 1;
  return { sign, digits, scale: digits.length - fraction.length + Number(exponent) };
}

type Decimal = ReturnType<typeof decimalParts>;

function compareNumbers(x: Decimal, y: Decimal) {
  const width = Math.max(x.digits.length, y.digits.length);
  return x.sign - y.sign || x.sign * (x.scale - y.scale ||
    x.digits.padEnd(width, "0").localeCompare(y.digits.padEnd(width, "0")));
}

function sortedRows(rows: DbGrid["rows"], { column, direction }: Sort) {
  const numeric = rows.every(row => row[column] == null || /^[+-]?\d+(\.\d+)?(e[+-]?\d{1,9})?$/i.test(row[column]));
  const numbers = new Map<string, Decimal>();
  if (numeric) {
    for (const row of rows) {
      const value = row[column];
      if (value != null && !numbers.has(value)) numbers.set(value, decimalParts(value));
    }
  }
  return rows.slice().sort((a, b) => {
    const x = a[column], y = b[column];
    if (x == null || y == null) return x === y ? 0 : x == null ? 1 : -1;
    return direction * (numeric ? compareNumbers(numbers.get(x)!, numbers.get(y)!) : x.localeCompare(y, "ko"));
  });
}

export function resultView(result: DbGrid, filters: Record<number, string>, pinned: number | null, sort: Sort | null) {
  const checks = Object.entries(filters).filter(([, value]) => value).map(([key, value]) =>
    ({ column: Number(key), term: value.toLowerCase() }));
  const filtered = checks.length > 0;
  let rows = filtered ? result.rows.filter(row => checks.every(({ column, term }) =>
    (row[column] ?? "NULL").toLowerCase().includes(term))) : result.rows;
  if (sort) rows = sortedRows(rows, sort);

  const indices = result.columns.map((_, i) => i);
  const reorder = pinned !== null && pinned !== 0;
  if (reorder) indices.unshift(...indices.splice(pinned, 1));
  return {
    indices, filtered, truncated: result.truncated,
    columns: reorder ? indices.map(i => result.columns[i]!) : result.columns,
    rows: reorder ? rows.map(row => indices.map(i => row[i] ?? null)) : rows,
  };
}
